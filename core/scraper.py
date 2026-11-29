"""刮削编排：目录扫描、候选匹配、写入、批量自动刮削任务。"""
from __future__ import annotations

import asyncio
import os
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from . import ai_scrape
from . import lyrics as lyriclib
from . import sources, tags as taglib

JOBS: dict[str, "Job"] = {}
DEFAULT_THRESHOLD = 85


def _mtime(path: str) -> float:
    """补全记录靠 mtime 绑定文件内容，文件被替换后才允许重新调用模型。"""
    try:
        return round(os.stat(path).st_mtime, 3)
    except OSError:
        return 0.0


def scan_dir(path: str | Path, recursive: bool = True, limit: int = 3000) -> list[dict]:
    root = Path(path)
    if not root.exists() or not root.is_dir():
        raise FileNotFoundError(str(root))
    files: list[Path] = []
    iterator = root.rglob("*") if recursive else root.glob("*")
    for entry in iterator:
        if len(files) >= limit:
            break
        if entry.is_file() and taglib.is_audio(entry):
            files.append(entry)
    files.sort(key=lambda p: str(p).lower())
    return [taglib.read_tags(p) for p in files]


def list_tree(path: str | Path, depth: int = 1) -> dict:
    root = Path(path)
    if not root.exists():
        raise FileNotFoundError(str(root))
    children = []
    try:
        entries = sorted(root.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
    except PermissionError:
        entries = []
    for e in entries:
        if e.name.startswith("."):
            continue
        if e.is_dir():
            try:
                count = sum(1 for c in e.rglob("*") if c.is_file() and taglib.is_audio(c))
            except Exception:
                count = 0
            children.append({"name": e.name, "path": str(e), "type": "dir", "count": count})
        elif taglib.is_audio(e):
            children.append({"name": e.name, "path": str(e), "type": "file"})
    audio_here = sum(1 for c in children if c["type"] == "file")
    return {"path": str(root), "name": root.name, "children": children, "audio": audio_here}


GENERIC_DIRS = {"music", "音乐", "musics", "audio", "音频", "media", "download",
                "downloads", "下载", "songs", "song", "无损", "hires", "demo", "新建文件夹"}


async def match_track(path: str, query_override: dict | None = None,
                      source_list: list[str] | None = None) -> list[dict]:
    info = await asyncio.to_thread(taglib.read_tags, path)
    guess = taglib.guess_from_filename(path)
    has_tag = bool(info.get("title") or info.get("artist"))
    merged = {
        "title": info.get("title") or guess["title"],
        "artist": info.get("artist") or guess["artist"],
        "album": info.get("album") or "",
        "duration": info.get("duration") or 0,
        "term": "",
        # 仅在文件无标签、靠文件名推断时才启用反序组合
        "_alt_title": "" if has_tag else (guess.get("alt_title") or ""),
        "_alt_artist": "" if has_tag else (guess.get("alt_artist") or ""),
    }
    # 没有专辑标签时，用父目录名作为弱线索（不拉低分数）
    folder = (guess.get("album") or "").strip()
    if not merged["album"] and folder and folder.lower() not in GENERIC_DIRS:
        merged["album"] = folder
        merged["album_soft"] = True
    if query_override:
        merged.update({k: v for k, v in query_override.items() if v})
        merged["album_soft"] = False
        merged["_alt_title"] = merged["_alt_artist"] = ""  # 用户明确指定时不做反序猜测
    query = sources.build_query(merged)
    candidates = await sources.search_all(query, source_list)
    return [{"query": query, **c} for c in candidates]


async def apply_candidate(path: str, cand: dict, *, write_cover: bool = True,
                          write_lyrics: bool = False, to_simplified: bool = False) -> dict:
    existing = await asyncio.to_thread(taglib.read_tags, path)
    guess = taglib.guess_from_filename(path)
    # 候选缺字段时保留原值，避免把已有年份等信息清空
    meta = {f: (cand.get(f) or existing.get(f) or "") for f in taglib.FIELDS}
    if not meta["track"] and guess.get("track"):
        meta["track"] = guess["track"]
    if to_simplified:
        for key in ("title", "artist", "album", "albumartist", "genre"):
            meta[key] = sources.to_simplified(meta[key])
    cover = None
    if write_cover and cand.get("cover_url"):
        cover = await sources.fetch_cover(cand["cover_url"])

    lyrics: str | None = None
    if write_lyrics:
        lyrics = cand.get("lyrics") or ""
        if not lyriclib.is_usable(lyrics):
            got = await lyriclib.fetch_for_candidate(cand)
            lyrics = got["lyrics"] if got.get("lyrics") else None
            if lyrics:
                cand["lyrics"] = lyrics
                cand["lyrics_source"] = got.get("source", "")

    return await asyncio.to_thread(
        taglib.write_tags, path, meta, cover, lyrics, False
    )


async def fetch_lyrics(path: str, cand: dict | None = None, query: str | None = None,
                       artist: str | None = None, album: str | None = None) -> dict:
    """为单个文件抓歌词：优先用候选的 ID，其次用标签 / 文件名当关键词。"""
    cand = dict(cand or {})
    if not cand.get("title"):
        info = await asyncio.to_thread(taglib.read_tags, path)
        guess = taglib.guess_from_filename(path)
        cand.update({
            "title": query or info.get("title") or guess.get("title") or "",
            "artist": artist or info.get("artist") or guess.get("artist") or "",
            "album": album or info.get("album") or "",
            "duration": info.get("duration") or 0,
            "source": "",
            "id": "",
        })
    else:
        for key, val in (("title", query), ("artist", artist), ("album", album)):
            if val:
                cand[key] = val
    got = await lyriclib.fetch_for_candidate(cand)
    got["query"] = {"title": cand.get("title"), "artist": cand.get("artist")}
    return got


class Job:
    def __init__(self, kind: str, total: int):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.total = total
        self.done = 0
        self.matched = 0
        self.failed = 0
        self.review = 0
        self.skipped = 0
        self.lyrics = 0
        self.ai_fixed = 0
        self.ai_calls = 0
        self.ai_ready = False
        self.status = "running"
        self.started = time.time()
        self.items: list[dict] = []
        self.message = ""

    def snapshot(self) -> dict:
        return {
            "id": self.id, "kind": self.kind, "total": self.total, "done": self.done,
            "matched": self.matched, "failed": self.failed, "review": self.review,
            "skipped": self.skipped, "lyrics": self.lyrics,
            "ai_fixed": self.ai_fixed, "ai_calls": self.ai_calls, "ai_ready": self.ai_ready,
            "status": self.status, "message": self.message,
            "elapsed": round(time.time() - self.started, 1),
            "items": self.items[-40:],
        }


def start_auto_scrape(files: list[str], **kw) -> Job:
    """创建任务并在后台执行，立即返回任务快照用的 Job。"""
    job = Job("auto", len(files))
    JOBS[job.id] = job
    asyncio.create_task(_auto_worker(job, files, **kw))
    return job


async def run_auto_scrape(files: list[str], **kw) -> Job:
    job = Job("auto", len(files))
    JOBS[job.id] = job
    await _auto_worker(job, files, **kw)
    return job


async def _auto_worker(job: Job, files: list[str], *, threshold: int = DEFAULT_THRESHOLD,
                       write_cover: bool = True, write_lyrics: bool = False,
                       skip_tagged: bool = True, source_list: list[str] | None = None,
                       apply: bool = True, to_simplified: bool = False,
                       ai_cfg: dict | None = None, ai_assist: bool = False,
                       ai_limit: int = 30, ai_accept: int = 60,
                       reviewed: dict | None = None,
                       reviewed_save: Callable[[dict], None] | None = None) -> Job:
    sem = asyncio.Semaphore(3)
    # AI 调用比搜索慢一个量级：单独限流并设名额，避免整库任务被拖死
    ai_sem = asyncio.Semaphore(2)
    quota = {"left": max(0, int(ai_limit)) if (ai_assist and ai_cfg) else 0}
    quota_lock = asyncio.Lock()
    store = reviewed if reviewed is not None else {}
    job.ai_ready = bool(ai_assist and ai_cfg)

    async def ai_repair(path: str, info: dict, cands: list[dict]) -> tuple[dict | None, dict]:
        """名额内调用模型复核：(可用候选, 复核报告)。"""
        async with quota_lock:
            if quota["left"] <= 0:
                return None, {"called": False, "reason": "AI 复核名额已用完"}
            quota["left"] -= 1
        async with ai_sem:
            job.ai_calls += 1
            try:
                return await ai_scrape.repair(path, info, cands, ai_cfg, source_list,
                                              accept=ai_accept)
            except Exception as exc:
                return None, {"called": True, "reason": f"模型调用失败: {exc}"[:80]}

    async def ai_fill(path: str, info: dict, cand: dict, cands: list[dict],
                      fields: list[str]) -> dict:
        async with quota_lock:
            if quota["left"] <= 0:
                return {}
            quota["left"] -= 1
        async with ai_sem:
            job.ai_calls += 1
            try:
                return await ai_scrape.fill_missing(path, info, cand, cands, ai_cfg,
                                                    fields=tuple(fields))
            except Exception:
                return {}

    def fill_tried(path: str, need: list[str]) -> bool:
        """同一文件（mtime 未变）已经为同样的缺字段调用过模型，就不再重复调。"""
        rec = store.get(path)
        if not rec:
            return False
        return rec.get("mtime") == _mtime(path) and set(rec.get("missing") or []) == set(need)

    async def one(path: str) -> None:
        async with sem:
            name = Path(path).name
            try:
                info = await asyncio.to_thread(taglib.read_tags, path)
                read_err = (info.get("error") or "").strip()
                # 连容器都解不开的文件（损坏 / 空文件 / 不支持的封装）写回必然失败，
                # 直接记失败并带上原因，省下几轮无意义的搜索
                if read_err and not read_err.startswith("读取标签失败"):
                    job.failed += 1
                    job.items.append({"path": path, "name": name, "state": "failed",
                                      "score": 0, "title": "", "reason": read_err})
                    return
                # 标题 + 艺术家齐全即视为已标记：专辑缺失（单曲）不再反复刮
                if skip_tagged and info.get("title") and info.get("artist"):
                    job.skipped += 1
                    job.items.append({"path": path, "name": name, "state": "skipped",
                                      "score": 100, "title": info.get("title")})
                    return
                cands = await match_track(path, None, source_list)
                best = cands[0] if cands else None
                ai_note = ""

                # 搜不到候选，或最佳候选低于阈值：交给模型从候选里自己挑 / 重新识别
                if (best is None or best["score"] < threshold) and ai_assist and ai_cfg:
                    fixed, rep = await ai_repair(path, info, cands)
                    if fixed:
                        if apply:
                            wrote = await apply_candidate(path, fixed, write_cover=write_cover,
                                                          write_lyrics=write_lyrics,
                                                          to_simplified=to_simplified)
                            if wrote.get("has_lyrics"):
                                job.lyrics += 1
                        job.ai_fixed += 1
                        job.matched += 1
                        job.items.append({
                            "path": path, "name": name, "state": "matched",
                            "score": fixed.get("score", 0),
                            "title": fixed.get("title"), "artist": fixed.get("artist"),
                            "album": fixed.get("album"), "source": fixed.get("source", "ai"),
                            "applied": apply, "ai": True,
                            "ai_mode": (fixed.get("_ai") or {}).get("mode", ""),
                            "ai_conf": rep.get("confidence", 0),
                            "lyrics": bool(fixed.get("lyrics")),
                        })
                        return
                    if rep.get("called"):
                        ai_note = (f" · AI 复核未通过"
                                   f"（置信度 {rep.get('confidence', 0)}"
                                   + (f"，{rep['reason']}" if rep.get("reason") else "") + "）")
                    elif rep.get("reason"):
                        ai_note = f" · {rep['reason']}"

                if best is None:
                    job.failed += 1
                    job.items.append({"path": path, "name": name, "state": "failed",
                                      "score": 0, "title": "",
                                      "reason": (read_err or "未找到候选") + ai_note})
                    return
                if best["score"] < threshold:
                    job.review += 1
                    job.items.append({
                        "path": path, "name": name, "state": "review", "score": best["score"],
                        "title": best["title"], "artist": best["artist"], "album": best["album"],
                        "reason": (f"置信度 {best['score']} 低于阈值 {threshold}"
                                   + (f"（{read_err}）" if read_err else "") + ai_note),
                    })
                    return
                # 达标但缺专辑 / 年份：交给模型补一次；补不到就记住，下次不再重复调用
                # 文件里已有值的字段不算缺（候选为空但标签有值时不要重复补）
                need: list[str] = []
                if ai_assist and ai_cfg:
                    need = [f for f in ("album", "year")
                            if not str(best.get(f) or info.get(f) or "").strip()]
                    if need and not fill_tried(path, need):
                        extra = await ai_fill(path, info, best, cands, need)
                        if extra:
                            before = len(need)
                            best.update(extra)
                            need = [f for f in need if not str(best.get(f) or "").strip()]
                            if len(need) < before:
                                job.ai_fixed += 1
                if apply:
                    info = await apply_candidate(path, best, write_cover=write_cover,
                                                 write_lyrics=write_lyrics,
                                                 to_simplified=to_simplified)
                    if info.get("has_lyrics"):
                        job.lyrics += 1
                # 写标签会刷新 mtime，补全记录要在写入之后再登记
                if need:
                    store[path] = {"mtime": _mtime(path), "missing": need}
                elif path in store:
                    store.pop(path, None)
                job.matched += 1
                job.items.append({
                    "path": path, "name": name, "state": "matched", "score": best["score"],
                    "title": best["title"], "artist": best["artist"], "album": best["album"],
                    "source": best["source"], "applied": apply,
                    "lyrics": bool(best.get("lyrics")), "missing": need,
                })
            except Exception as exc:
                job.failed += 1
                job.items.append({"path": path, "name": name, "state": "failed",
                                  "score": 0, "title": "", "reason": str(exc)})
            finally:
                job.done += 1

    try:
        await asyncio.gather(*(one(f) for f in files))
        job.status = "done"
    except Exception as exc:
        job.status = "error"
        job.message = str(exc)
    if reviewed is not None and reviewed_save:
        try:
            reviewed_save(store)
        except Exception:
            pass
    job.message = job.message or f"完成 {job.done}/{job.total}"
    return job
