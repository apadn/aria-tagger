"""Aria · 音乐刮削器 — FastAPI 服务入口。"""
from __future__ import annotations

import asyncio
import json
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core import ai, lyrics as lyriclib, scraper, sources
from core import tags as taglib

BASE = Path(__file__).parent
WEB = BASE / "web"
DATA = Path(os.environ.get("ARIA_DATA_DIR") or (BASE / "data"))
DATA.mkdir(parents=True, exist_ok=True)
SETTINGS_FILE = DATA / "settings.json"
REVIEWED_FILE = DATA / "reviewed.json"
DEMO_DIR = DATA / "demo"
MUSIC_DIR = Path(os.environ.get("ARIA_MUSIC_DIR", "/music"))
IN_DOCKER = os.environ.get("ARIA_IN_DOCKER") == "1"
VERSION = "1.2.10"

DEFAULT_SETTINGS: dict[str, Any] = {
    "roots": [],
    "last_dir": "",
    "threshold": 85,
    "write_cover": True,
    "write_lyrics": True,
    "skip_tagged": False,
    "t2s_output": False,
    "auto_limit": 400,
    "ai_assist": True,
    "ai_limit": 30,
    "sources": ["kuwo", "netease", "itunes", "musicbrainz"],
    "ai_provider": "openai",
    "ai_base_url": "https://api.openai.com/v1",
    "ai_api_key": "",
    "ai_model": "gpt-4o-mini",
}

ALLOWED_COVER_HOSTS = ("mzstatic.com", "coverartarchive.org", "music.126.net",
                       "126.net", "netease.com", "doubanio.com", "qpic.cn",
                       "kuwo.cn", "gtimg.cn", "y.qq.com")

_LOCAL_HOST = re.compile(r"//(localhost|127\.0\.0\.1|0\.0\.0\.0)(?=[:/]|$)")


def _bootstrap() -> None:
    """容器/首次启动的准备工作：演示曲库、音乐目录。"""
    first_run = not SETTINGS_FILE.exists()
    if os.environ.get("ARIA_SEED_DEMO", "1") != "0":
        try:
            has_audio = DEMO_DIR.exists() and any(DEMO_DIR.rglob("*.wav"))
            if not has_audio:
                from seed import main as seed_main
                seed_main(DEMO_DIR)
        except Exception as exc:  # 演示数据失败不应阻止服务启动
            print(f"[aria] 演示曲库生成失败：{exc}")

    s = load_settings()
    changed = False
    # 演示曲库只在首次启动时加入一次；用户删掉后不再强制插回
    if first_run and DEMO_DIR.exists() and not any(r.get("path") == str(DEMO_DIR) for r in s["roots"]):
        s["roots"].insert(0, {"name": "演示曲库", "path": str(DEMO_DIR)})
        changed = True
    if MUSIC_DIR.is_dir() and not any(r.get("path") == str(MUSIC_DIR) for r in s["roots"]):
        s["roots"].insert(0, {"name": "音乐库", "path": str(MUSIC_DIR)})
        changed = True
    if changed:
        _write_settings(s)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await asyncio.to_thread(_bootstrap)
    yield


app = FastAPI(title="Aria Music Tagger", version=VERSION, lifespan=lifespan)


def load_settings() -> dict:
    if SETTINGS_FILE.exists():
        try:
            data = json.loads(SETTINGS_FILE.read_text("utf-8"))
            return {**DEFAULT_SETTINGS, **data}
        except Exception:
            pass
    return dict(DEFAULT_SETTINGS)


def _write_settings(current: dict) -> dict:
    SETTINGS_FILE.write_text(json.dumps(current, ensure_ascii=False, indent=2), "utf-8")
    return current


def save_settings(patch: dict) -> dict:
    current = load_settings()
    for k, v in patch.items():
        if k in DEFAULT_SETTINGS:
            current[k] = v
    # 已删除的目录不能继续作为 last_dir，否则下次启动又把它加载出来
    roots = current.get("roots") or []
    if current.get("last_dir") and not any(r.get("path") == current["last_dir"] for r in roots):
        current["last_dir"] = ""
    return _write_settings(current)


def load_reviewed() -> dict:
    """哪些文件已经让模型补过字段、当时缺什么，避免每次刮削重复调用。"""
    if REVIEWED_FILE.exists():
        try:
            data = json.loads(REVIEWED_FILE.read_text("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            pass
    return {}


def save_reviewed(data: dict) -> None:
    try:
        REVIEWED_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    except Exception as exc:
        print(f"[aria] 写入补全记录失败：{exc}")


def public_settings(s: dict) -> dict:
    key = s.get("ai_api_key") or ""
    return {**s, "ai_api_key": "", "ai_key_set": bool(key),
            "ai_key_hint": (key[:4] + "••••" + key[-4:]) if len(key) >= 10 else "",
            "ai_ready": _ai_ready(s),
            "in_docker": IN_DOCKER, "version": VERSION}


def docker_base(url: str) -> str:
    """容器内的 localhost 指向容器自己，本地模型要访问宿主机。"""
    if not url or not IN_DOCKER:
        return url
    if _LOCAL_HOST.search(url):
        return _LOCAL_HOST.sub("//host.docker.internal", url)
    return url


# --------------------------------------------------------------- models
class FieldPatch(BaseModel):
    path: str
    fields: dict[str, str] = Field(default_factory=dict)
    lyrics: str | None = None
    remove_cover: bool = False


class MatchReq(BaseModel):
    path: str
    query: str | None = None
    artist: str | None = None
    album: str | None = None


class ApplyReq(BaseModel):
    path: str
    candidate: dict
    write_cover: bool = True
    write_lyrics: bool = False


class AutoReq(BaseModel):
    dir: str
    scope: str = "all"
    paths: list[str] = Field(default_factory=list)
    threshold: int | None = None
    write_cover: bool | None = None
    write_lyrics: bool | None = None
    skip_tagged: bool = True
    limit: int = 400
    ai_assist: bool = False
    ai_limit: int = 30


class AiReq(BaseModel):
    messages: list[dict]
    ctx: dict = Field(default_factory=dict)


class AiTestReq(BaseModel):
    ai_provider: str | None = None
    ai_base_url: str | None = None
    ai_api_key: str | None = None
    ai_model: str | None = None


class LyricsReq(BaseModel):
    path: str
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    candidate: dict | None = None
    save: bool = False


# --------------------------------------------------------------- routes
@app.get("/api/state")
async def get_state():
    return public_settings(load_settings())


@app.post("/api/settings")
async def post_settings(patch: dict):
    if patch.get("ai_api_key") == "":
        patch.pop("ai_api_key")
    merged = save_settings(patch)
    return public_settings(merged)


@app.get("/api/tree")
async def get_tree(path: str):
    try:
        return await asyncio.to_thread(scraper.list_tree, path)
    except FileNotFoundError:
        raise HTTPException(404, "目录不存在")


@app.get("/api/tracks")
async def get_tracks(path: str, recursive: bool = False):
    try:
        tracks = await asyncio.to_thread(scraper.scan_dir, path, recursive, 4000)
        return {"path": path, "tracks": tracks}
    except FileNotFoundError:
        raise HTTPException(404, "目录不存在")


@app.get("/api/track")
async def get_track(path: str):
    info = taglib.read_tags(path)
    if info.get("error") and not Path(path).exists():
        raise HTTPException(404, "文件不存在")
    return info


@app.post("/api/track")
async def save_track(patch: FieldPatch):
    if not Path(patch.path).exists():
        raise HTTPException(404, "文件不存在")
    try:
        info = await asyncio.to_thread(
            taglib.write_tags, patch.path, patch.fields, None, patch.lyrics, patch.remove_cover
        )
    except Exception as exc:
        raise HTTPException(400, f"写入失败：{exc}")
    return info


@app.get("/api/cover")
async def get_cover(path: str):
    cover = await asyncio.to_thread(taglib.read_cover, path)
    if not cover:
        raise HTTPException(404, "无内嵌封面")
    data, mime = cover
    return Response(content=data, media_type=mime, headers={"Cache-Control": "max-age=60"})


@app.get("/api/cover-proxy")
async def cover_proxy(url: str = Query(...)):
    host = urlparse(url).hostname or ""
    if not any(host.endswith(h) for h in ALLOWED_COVER_HOSTS):
        raise HTTPException(403, "域名不在白名单")
    cover = await sources.fetch_cover(url)
    if not cover:
        raise HTTPException(404, "封面获取失败")
    data, mime = cover
    return Response(content=data, media_type=mime, headers={"Cache-Control": "max-age=3600"})


# ---------------------------------------------------------------- lyrics
@app.get("/api/lyrics")
async def get_lyrics(path: str):
    """读取文件里已有的内嵌歌词。"""
    if not Path(path).exists():
        raise HTTPException(404, "文件不存在")
    text = await asyncio.to_thread(taglib.read_lyrics, path)
    return {"path": path, "lyrics": text, "length": len(text),
            "synced": lyriclib.is_synced(text), "source": "embedded" if text else ""}


@app.post("/api/lyrics")
async def post_lyrics(req: LyricsReq):
    """联网抓取歌词，save=true 时直接写入文件。"""
    if not Path(req.path).exists():
        raise HTTPException(404, "文件不存在")
    try:
        got = await scraper.fetch_lyrics(
            req.path, cand=req.candidate, query=req.title,
            artist=req.artist, album=req.album,
        )
    except Exception as exc:
        raise HTTPException(502, f"歌词抓取失败：{exc}")
    payload = {
        "path": req.path,
        "lyrics": got.get("lyrics") or "",
        "source": got.get("source") or "",
        "source_label": lyriclib.SRC_LABEL.get(got.get("source") or "", got.get("source") or ""),
        "synced": bool(got.get("synced")),
        "score": got.get("score") or 0,
        "query": got.get("query") or {},
    }
    if req.save and payload["lyrics"]:
        try:
            info = await asyncio.to_thread(taglib.write_lyrics_only, req.path, payload["lyrics"])
            payload["track"] = info
            payload["saved"] = True
        except Exception as exc:
            raise HTTPException(400, f"歌词写入失败：{exc}")
    else:
        payload["saved"] = False
    return payload


# ----------------------------------------------------------------- match
@app.post("/api/match")
async def post_match(req: MatchReq):
    if not Path(req.path).exists():
        raise HTTPException(404, "文件不存在")
    override = {}
    if req.query:
        override["title"] = req.query
        override["artist"] = req.artist or ""
        override["album"] = req.album or ""
    s = load_settings()
    try:
        cands = await scraper.match_track(req.path, override or None, s.get("sources"))
    except Exception as exc:
        raise HTTPException(502, f"匹配失败：{exc}")
    return {"path": req.path, "candidates": cands}


@app.post("/api/apply")
async def post_apply(req: ApplyReq):
    if not Path(req.path).exists():
        raise HTTPException(404, "文件不存在")
    s2 = load_settings()
    try:
        info = await scraper.apply_candidate(
            req.path, req.candidate, write_cover=req.write_cover,
            write_lyrics=req.write_lyrics, to_simplified=s2["t2s_output"],
        )
    except Exception as exc:
        raise HTTPException(400, f"写入失败：{exc}")
    return info


def _resolve_files(req: AutoReq) -> list[str]:
    limit = req.limit or None  # 0 / 缺省 → 不限
    if req.scope == "selected" or req.paths:
        paths = [p for p in req.paths if Path(p).exists()]
        return paths[:limit] if limit else paths
    tracks = scraper.scan_dir(req.dir, recursive=True, limit=100000)
    if req.scope == "untagged":
        # 标题 + 艺术家齐全即已标记；专辑缺失不再算未标记
        tracks = [t for t in tracks if not (t["title"] and t["artist"])]
    paths = [t["path"] for t in tracks]
    return paths[:limit] if limit else paths


@app.post("/api/auto")
async def post_auto(req: AutoReq):
    s = load_settings()
    files = await asyncio.to_thread(_resolve_files, req)
    if not files:
        raise HTTPException(400, "没有可刮削的文件")
    assist = bool(req.ai_assist) and _ai_ready(s)
    job = scraper.start_auto_scrape(
        files,
        threshold=req.threshold or s["threshold"],
        write_cover=s["write_cover"] if req.write_cover is None else req.write_cover,
        write_lyrics=s["write_lyrics"] if req.write_lyrics is None else req.write_lyrics,
        skip_tagged=req.skip_tagged,
        source_list=s.get("sources"),
        to_simplified=s.get("t2s_output", False),
        ai_cfg=_ai_cfg(s) if assist else None,
        ai_assist=assist,
        ai_limit=req.ai_limit,
        reviewed=load_reviewed(),
        reviewed_save=save_reviewed,
    )
    return job.snapshot()


@app.get("/api/job/{job_id}")
async def get_job(job_id: str):
    job = scraper.JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "任务不存在")
    return job.snapshot()


@app.get("/api/job/{job_id}/stream")
async def stream_job(job_id: str):
    job = scraper.JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "任务不存在")

    async def gen():
        last_done = -1
        while True:
            snap = job.snapshot()
            if snap["done"] != last_done or snap["status"] != "running":
                yield f"data: {json.dumps(snap, ensure_ascii=False)}\n\n"
                last_done = snap["done"]
            if snap["status"] != "running":
                break
            await asyncio.sleep(0.5)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# -------------------------------------------------------------------- ai
def _ai_cfg(s: dict) -> dict:
    return {
        "ai_provider": s.get("ai_provider") or "custom",
        "ai_base_url": docker_base(s.get("ai_base_url") or ""),
        "ai_api_key": s.get("ai_api_key") or "",
        "ai_model": s.get("ai_model") or "",
    }


def _ai_ready(s: dict) -> bool:
    """模型是否可用：本地部署免 Key，云端必须有 Key。不可用时不写补全记录。"""
    cfg = _ai_cfg(s)
    if not ai.endpoint(cfg):
        return False
    if ai.is_local(cfg.get("ai_provider") or ""):
        return True
    return bool((cfg.get("ai_api_key") or "").strip())


@app.post("/api/ai/test")
async def ai_test(req: AiTestReq):
    s = load_settings()
    cfg = {
        "ai_provider": req.ai_provider or s.get("ai_provider"),
        "ai_base_url": req.ai_base_url or s.get("ai_base_url"),
        "ai_api_key": s.get("ai_api_key") if req.ai_api_key is None else req.ai_api_key,
        "ai_model": req.ai_model or s.get("ai_model"),
    }
    cfg["ai_base_url"] = docker_base(cfg["ai_base_url"] or "")
    res = await ai.probe(cfg)
    return {**res, "base_url": ai.endpoint(cfg)}


@app.post("/api/ai/chat")
async def ai_chat(req: AiReq):
    s = load_settings()
    cfg = _ai_cfg(s)
    ctx = req.ctx or {}
    messages = list(req.messages)
    last_text = str(messages[-1].get("content", "")) if messages else ""
    if messages:
        messages[-1] = {
            "role": messages[-1].get("role", "user"),
            "content": last_text + "\n\n[上下文]\n" + ai.summarise_ctx(ctx),
        }

    result = await ai.ask_llm(messages, cfg)
    action = (result or {}).get("action")
    reply = (result or {}).get("reply") or ""
    used_fallback = result is None or bool(result.get("fallback"))

    if used_fallback:
        # 只用用户原话做规则解析，避免把上下文里的「阈值 85」当成指令
        local = ai.local_parse(last_text, ctx)
        if reply and local.get("action"):
            reply = f"{reply}\n\n{local['reply']}"
        elif not reply:
            reply = local["reply"]
        action = action or local.get("action")

    plan = await _execute_action(action, ctx, s)
    return {"reply": reply, "action": action,
            "fallback": used_fallback, "result": plan}


async def _execute_action(action: dict | None, ctx: dict, settings: dict) -> dict:
    if not action:
        return {}
    kind = action.get("type")

    if kind == "auto_scrape":
        scope = action.get("scope", "untagged")
        # AI 助手发起的刮削默认开启兜底与补全；模型不可用时自动跳过
        assist = bool(action.get("ai_assist", True)) and _ai_ready(settings)
        req = AutoReq(
            dir=ctx.get("dir") or "", scope="all" if scope == "all" else scope,
            paths=[ctx["selected"]] if scope == "selected" and ctx.get("selected") else [],
            threshold=action.get("threshold") or settings["threshold"],
            write_lyrics=bool(action.get("write_lyrics", settings["write_lyrics"])),
            skip_tagged=(scope != "all"),
            ai_assist=assist,
            ai_limit=int(action.get("ai_limit") or 30),
        )
        files = await asyncio.to_thread(_resolve_files, req)
        if not files:
            return {"ok": False, "message": "没有可刮削的文件"}
        job = scraper.start_auto_scrape(
            files, threshold=req.threshold, write_cover=settings["write_cover"],
            write_lyrics=req.write_lyrics, skip_tagged=req.skip_tagged,
            source_list=settings.get("sources"),
            to_simplified=settings.get("t2s_output", False),
            ai_cfg=_ai_cfg(settings) if assist else None,
            ai_assist=assist,
            ai_limit=req.ai_limit,
            reviewed=load_reviewed(),
            reviewed_save=save_reviewed,
        )
        return {"ok": True, "job": job.snapshot()}

    if kind == "scrape_one":
        path = action.get("path") or ctx.get("selected")
        if not path or not Path(path).exists():
            return {"ok": False, "message": "请先选择文件"}
        cands = await scraper.match_track(path, None, settings.get("sources"))
        return {"ok": True, "path": path, "candidates": cands[:8]}

    if kind == "apply_best":
        path = action.get("path") or ctx.get("selected")
        idx = int(action.get("index") or 0)
        if not path:
            return {"ok": False, "message": "请先选择文件"}
        cands = await scraper.match_track(path, None, settings.get("sources"))
        if not cands or idx >= len(cands):
            return {"ok": False, "message": "没有可用候选"}
        info = await scraper.apply_candidate(
            path, cands[idx], write_cover=settings["write_cover"],
            write_lyrics=bool(action.get("write_lyrics", settings["write_lyrics"])),
            to_simplified=settings.get("t2s_output", False),
        )
        return {"ok": True, "track": info, "candidate": cands[idx]}

    if kind == "fetch_lyrics":
        path = action.get("path") or ctx.get("selected")
        if not path or not Path(path).exists():
            return {"ok": False, "message": "请先选择文件"}
        got = await scraper.fetch_lyrics(path)
        if not got.get("lyrics"):
            return {"ok": False, "message": "没有找到这首歌的歌词", "lyrics": ""}
        info = await asyncio.to_thread(taglib.write_lyrics_only, path, got["lyrics"])
        return {"ok": True, "track": info, "lyrics": got["lyrics"],
                "lyrics_source": lyriclib.SRC_LABEL.get(got.get("source") or "", "")}

    if kind == "edit_fields":
        path = action.get("path") or ctx.get("selected")
        fields = action.get("fields") or {}
        if not path or not isinstance(fields, dict):
            return {"ok": False, "message": "参数不足"}
        clean = {k: str(v) for k, v in fields.items() if k in taglib.FIELDS}
        info = await asyncio.to_thread(taglib.write_tags, path, clean)
        return {"ok": True, "track": info}

    return {}


@app.get("/")
async def index():
    return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=str(WEB)), name="static")


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("ARIA_PORT", 8008))
    host = os.environ.get("ARIA_HOST", "127.0.0.1")
    print(f"\n  Aria 音乐刮削器  →  http://127.0.0.1:{port}  (bind {host})\n")
    uvicorn.run(app, host=host, port=port, log_level="warning")
