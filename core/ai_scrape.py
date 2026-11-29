"""AI 辅助刮削：对搜不到或分数不够的曲目做二次识别。

流程：文件名 + 现有标签 + 已有候选 交给模型 → 模型判断真实标题/艺术家/专辑
→ 用修正后的信息重新搜索 → 命中且分数达标则返回该候选。

三条兜底路径（按优先级）：
1. re搜索：模型给出修正信息后重搜，分数 ≥ accept 才采用；
2. pick：模型明确点名了已有候选，且置信度 ≥ 70；
3. direct：完全搜不到，但模型能确定信息（置信度 ≥ 75），直接按模型结果写标签。

任何一步都不确定时返回 None，调用方保持原有的 failed / review 语义。
"""
from __future__ import annotations

import json
from pathlib import Path

from . import ai, sources

FIX_SYSTEM = """你是音乐元数据识别专家。根据文件名、现有标签和搜索候选，判断这首本地音频的真实歌曲信息。

只输出严格 JSON，不要 markdown，不要解释：
{"title": "歌名", "artist": "艺术家", "album": "专辑名或空字符串", "pick": 候选序号或-1, "confidence": 0到100的整数}

判断规则：
- 文件名可能是「标题 - 艺术家」，也可能是「艺术家 - 标题」，需要自行判断方向
- 去掉 320k / FLAC / 无损 / Hi-Res / WEB / CD / [xx] / (xx) 等音质、编号、来源标记
- 候选里若有一项明显正确，pick 填它的序号（从 0 开始）；都不对填 -1
- title 与 artist 必须给出你判断的真实值，不要照抄明显错误的候选
- 无法可靠判断时 confidence 填 0，不要编造
"""


def _fmt_cands(cands: list[dict]) -> str:
    if not cands:
        return "（无候选）"
    lines = []
    for i, c in enumerate(cands[:6]):
        lines.append(
            f"{i}. {c.get('title') or ''} / {c.get('artist') or ''} / {c.get('album') or ''}"
            f" | 时长 {c.get('duration') or 0}s | 源 {c.get('source') or ''} | 分数 {c.get('score') or 0}"
        )
    return "\n".join(lines)


async def suggest(path: str, info: dict, cands: list[dict], cfg: dict) -> dict | None:
    """让模型判断这首歌的真实信息。"""
    p = Path(path)
    tag = {k: info.get(k) for k in ("title", "artist", "album", "year") if info.get(k)}
    user = (
        f"文件名：{p.name}\n"
        f"所在目录：{p.parent.name}\n"
        f"时长：{info.get('duration') or 0} 秒\n"
        f"现有标签：{json.dumps(tag, ensure_ascii=False) if tag else '（空）'}\n"
        f"搜索结果：\n{_fmt_cands(cands)}"
    )
    got = await ai.complete_json(FIX_SYSTEM, user, cfg)
    if not got:
        return None

    try:
        conf = int(float(got.get("confidence") or 0))
    except Exception:
        conf = 0
    try:
        pick = int(got.get("pick", -1))
    except Exception:
        pick = -1
    return {
        "title": str(got.get("title") or "").strip(),
        "artist": str(got.get("artist") or "").strip(),
        "album": str(got.get("album") or "").strip(),
        "pick": pick,
        "confidence": max(0, min(100, conf)),
        "reason": str(got.get("reason") or "").strip()[:120],
    }


async def repair(path: str, info: dict, cands: list[dict], cfg: dict,
                 source_list: list[str] | None = None, accept: int = 60,
                 min_conf: int = 55) -> dict | None:
    """返回可直接写入的候选；无法可靠修复时返回 None。"""
    sug = await suggest(path, info, cands, cfg)
    if not sug or sug["confidence"] < min_conf:
        return None

    title, artist, album = sug["title"], sug["artist"], sug["album"]
    conf = sug["confidence"]
    note = {"confidence": conf, "reason": sug["reason"]}

    # 1) 用模型修正后的信息重新搜索
    if title and artist:
        query = {
            "title": title,
            "artist": artist,
            "album": album,
            "album_soft": False,
            "duration": info.get("duration") or 0,
            "term": f"{artist} {title}".strip(),
        }
        try:
            fresh = await sources.search_all(query, source_list, limit=8)
        except Exception:
            fresh = []
        if fresh and fresh[0].get("score", 0) >= accept:
            out = dict(fresh[0])
            out["_ai"] = {**note, "mode": "search"}
            return out

    # 2) 模型只是点名了已有候选
    if 0 <= sug["pick"] < len(cands) and conf >= 70:
        out = dict(cands[sug["pick"]])
        out["_ai"] = {**note, "mode": "pick"}
        return out

    # 3) 搜不到候选，但模型能确定信息：直接按模型结果写
    if conf >= 75 and title and artist:
        return {
            "title": title,
            "artist": artist,
            "album": album,
            "albumartist": "",
            "year": "",
            "genre": "",
            "track": "",
            "disc": "",
            "duration": info.get("duration") or 0,
            "cover_url": "",
            "lyrics": "",
            "source": "ai",
            "score": conf,
            "_ai": {**note, "mode": "direct"},
        }

    return None
