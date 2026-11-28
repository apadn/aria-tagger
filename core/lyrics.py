"""歌词刮削：网易云 / 酷我 / lrclib。

策略是「先认 ID，再认关键词」：
1. 候选本身就来自网易云或酷我时，直接用它的歌曲 ID 取词，最准也最省请求；
2. 否则用「标题 + 艺术家」分别去两个中文源搜索，按与元数据同一套算法打分择优；
3. 最后才试 lrclib（海外曲库，网络不通时自动跳过）。

返回统一结构：{"lyrics": str, "source": str, "synced": bool, "score": int}
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any

import httpx

from . import sources

TIMEOUT = httpx.Timeout(6.5, connect=4.0)
LRCLIB_TIMEOUT = httpx.Timeout(5.0, connect=4.0)

_NE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
                  "(KHTML, like Gecko) Version/17.0 Safari/605.1.15",
    "Referer": "https://music.163.com/",
    "Cookie": "appver=2.9.7; os=osx",
}
_KW_HEADERS = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                  "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
}

# 搜索命中歌词源的最低分，低于此值宁可不写，也不写错
MIN_MATCH = 62
# 海外曲库属于最后兜底，用户上传的条目标题/艺术家常常不规范，阈值再收紧一点
MIN_LRCLIB = 75
# 明显不是歌词的内容
_JUNK = re.compile(r"(纯音乐|暂无歌词|没有找到歌词| instrumental|请欣赏)", re.I)
_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_TTL = 6 * 3600
_CACHE_MAX = 800

SRC_LABEL = {"netease": "网易云", "kuwo": "酷我", "lrclib": "LRCLIB", "embedded": "内嵌"}


def clean_lrc(text: str) -> str:
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    lines = [ln.rstrip() for ln in text.split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def is_usable(text: str) -> bool:
    t = clean_lrc(text)
    if len(t) < 16:
        return False
    body = re.sub(r"\[\d{1,2}:\d{2}(?:[.:]\d{1,3})?\]", "", t).strip()
    if len(body) < 12:
        return False
    return not _JUNK.search(body[:200])


def is_synced(text: str) -> bool:
    return bool(re.search(r"\[\d{1,2}:\d{2}(?:[.:]\d{1,3})?\]", text or ""))


def _kw_lrclist_to_lrc(items: list[dict]) -> str:
    out = []
    for it in items:
        line = (it.get("lineLyric") or "").strip()
        if not line:
            continue
        try:
            sec = float(it.get("time") or 0)
        except (TypeError, ValueError):
            sec = 0.0
        m, s = divmod(max(0.0, sec), 60)
        out.append(f"[{int(m):02d}:{s:06.3f}]{line}")
    return "\n".join(out)


# ------------------------------------------------------------------ 网易云
async def netease_by_id(client: httpx.AsyncClient, song_id: str) -> str:
    if not song_id:
        return ""
    try:
        resp = await client.get(
            "https://music.163.com/api/song/lyric",
            params={"id": song_id, "lv": 1, "kv": 1, "tv": -1},
            headers=_NE_HEADERS,
        )
        if resp.status_code != 200:
            return ""
        return clean_lrc(((resp.json().get("lrc") or {}).get("lyric") or ""))
    except Exception:
        return ""


async def netease_search(client: httpx.AsyncClient, title: str, artist: str,
                         duration: int = 0, limit: int = 5) -> tuple[int, str, dict]:
    term = " ".join(x for x in (artist, title) if x).strip() or title
    if not term:
        return 0, "", {}
    songs = await sources.netease_search_raw(client, term, limit)
    if not songs:
        return 0, "", {}
    query = {"title": title, "artist": artist, "duration": duration}
    best, best_score = None, 0
    for s in songs:
        cand = {
            "title": s.get("name") or "",
            "artist": " / ".join(s.get("artists") or []),
            "album": s.get("album") or "",
            "duration": s.get("duration") or 0,
        }
        score = sources.score_candidate(query, cand)
        if score > best_score:
            best, best_score = s, score
    if not best or best_score < MIN_MATCH:
        return best_score, "", {}
    text = await netease_by_id(client, str(best.get("id") or ""))
    return best_score, text, {
        "title": best.get("name") or "",
        "artist": " / ".join(best.get("artists") or []),
        "id": str(best.get("id") or ""),
    }


# -------------------------------------------------------------------- 酷我
async def kuwo_by_id(client: httpx.AsyncClient, rid: str) -> str:
    rid = re.sub(r"\D", "", str(rid or ""))
    if not rid:
        return ""
    try:
        resp = await client.get(
            "https://m.kuwo.cn/newh5/singles/songinfoandlrc",
            params={"musicId": rid, "httpsStatus": 1},
            headers=_KW_HEADERS,
        )
        if resp.status_code != 200:
            return ""
        items = ((resp.json().get("data") or {}).get("lrclist") or [])
        return clean_lrc(_kw_lrclist_to_lrc(items))
    except Exception:
        return ""


async def kuwo_search(client: httpx.AsyncClient, title: str, artist: str,
                      duration: int = 0, limit: int = 6) -> tuple[int, str, dict]:
    term = " ".join(x for x in (artist, title) if x).strip() or title
    if not term:
        return 0, "", {}
    try:
        resp = await client.get(
            "http://search.kuwo.cn/r.s",
            params={"all": term, "ft": "music", "itemset": "web_2013", "client": "kt",
                    "pn": 0, "rn": limit, "rformat": "json", "encoding": "utf8",
                    "vipver": 1, "show_copyright_off": 1, "newver": 1, "mobi": 1},
            headers=_KW_HEADERS,
        )
        items = (sources.loads_loose(resp.text) or {}).get("abslist", [])
    except Exception:
        return 0, "", {}
    query = {"title": title, "artist": artist, "duration": duration}
    best, best_score = None, 0
    for s in items:
        cand = {
            "title": (s.get("SONGNAME") or "").replace("&nbsp;", " "),
            "artist": (s.get("ARTIST") or "").replace("&", " / "),
            "album": (s.get("ALBUM") or ""),
            "duration": int(s.get("DURATION") or 0),
        }
        score = sources.score_candidate(query, cand)
        if score > best_score:
            best, best_score = s, score
    if not best or best_score < MIN_MATCH:
        return best_score, "", {}
    rid = str(best.get("DC_TARGETID") or (best.get("MUSICRID") or "").replace("MUSIC_", ""))
    text = await kuwo_by_id(client, rid)
    return best_score, text, {
        "title": (best.get("SONGNAME") or "").replace("&nbsp;", " "),
        "artist": (best.get("ARTIST") or "").replace("&", " / "),
        "id": rid,
    }


# ------------------------------------------------------------------ lrclib
async def lrclib(client: httpx.AsyncClient, title: str, artist: str,
                 album: str = "", duration: int = 0) -> tuple[int, str, dict]:
    if not title:
        return 0, "", {}
    try:
        resp = await client.get(
            "https://lrclib.net/api/search",
            params={"track_name": title, "artist_name": artist or "", "album_name": album or ""},
            headers={"User-Agent": sources.UA},
            timeout=LRCLIB_TIMEOUT,
        )
        if resp.status_code != 200:
            return 0, "", {}
        rows = resp.json() or []
    except Exception:
        return 0, "", {}
    query = {"title": title, "artist": artist, "duration": duration}
    best, best_score = None, 0
    for r in rows if isinstance(rows, list) else []:
        cand = {
            "title": r.get("trackName") or "",
            "artist": r.get("artistName") or "",
            "album": r.get("albumName") or "",
            "duration": int(r.get("duration") or 0),
        }
        score = sources.score_candidate(query, cand)
        if score > best_score:
            best, best_score = r, score
    if not best or best_score < MIN_LRCLIB:
        return best_score, "", {}
    text = clean_lrc(best.get("syncedLyrics") or best.get("plainLyrics") or "")
    return best_score, text, {"title": best.get("trackName") or "", "artist": best.get("artistName") or ""}


# ------------------------------------------------------------------ facade
def _cache_key(title: str, artist: str, source: str, sid: str) -> str:
    return f"{sources.norm(title)}|{sources.norm(artist)}|{source}|{sid}"


def _cache_get(key: str) -> dict | None:
    hit = _CACHE.get(key)
    if not hit:
        return None
    ts, value = hit
    if time.time() - ts > _CACHE_TTL:
        _CACHE.pop(key, None)
        return None
    return value


def _cache_put(key: str, value: dict) -> None:
    if len(_CACHE) >= _CACHE_MAX:
        for k in list(_CACHE)[: _CACHE_MAX // 4]:
            _CACHE.pop(k, None)
    _CACHE[key] = (time.time(), value)


async def find_lyrics(*, title: str, artist: str, album: str = "", duration: int = 0,
                      source: str = "", song_id: str = "") -> dict:
    """尽力抓取一份歌词，找不到时返回空 lyrics。"""
    title = (title or "").strip()
    artist = (artist or "").strip()
    if not title:
        return {"lyrics": "", "source": "", "synced": False, "score": 0}
    key = _cache_key(title, artist, source, song_id)
    cached = _cache_get(key)
    if cached:
        return cached

    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True,
                                 headers={"User-Agent": sources.UA}) as client:
        # 1) 候选自带 ID：直取
        if source == "netease" and song_id and song_id.isdigit():
            text = await netease_by_id(client, song_id)
            if is_usable(text):
                res = {"lyrics": text, "source": "netease", "synced": is_synced(text),
                       "score": 100}
                _cache_put(key, res)
                return res
        if source == "kuwo" and song_id:
            text = await kuwo_by_id(client, song_id)
            if is_usable(text):
                res = {"lyrics": text, "source": "kuwo", "synced": is_synced(text),
                       "score": 100}
                _cache_put(key, res)
                return res

        # 2) 关键词搜索：中英双源并发
        results = await asyncio.gather(
            netease_search(client, title, artist, duration),
            kuwo_search(client, title, artist, duration),
            return_exceptions=True,
        )
        ranked: list[tuple[int, str, str]] = []
        for name, item in zip(("netease", "kuwo"), results):
            if isinstance(item, Exception):
                continue
            score, text, _meta = item
            if text and is_usable(text):
                ranked.append((score, name, text))

        # 3) lrclib 兜底（海外曲库，超时即放弃）
        if not ranked or max(r[0] for r in ranked) < 80:
            try:
                score, text, _meta = await lrclib(client, title, artist, album, duration)
                if text and is_usable(text):
                    ranked.append((score, "lrclib", text))
            except Exception:
                pass

    if not ranked:
        res = {"lyrics": "", "source": "", "synced": False, "score": 0}
        _cache_put(key, res)
        return res

    ranked.sort(key=lambda r: (r[0], is_synced(r[2])), reverse=True)
    score, name, text = ranked[0]
    res = {"lyrics": text, "source": name, "synced": is_synced(text), "score": score}
    _cache_put(key, res)
    return res


async def fetch_for_candidate(cand: dict) -> dict:
    """按候选的元数据抓歌词。"""
    return await find_lyrics(
        title=cand.get("title") or "",
        artist=cand.get("artist") or "",
        album=cand.get("album") or "",
        duration=int(cand.get("duration") or 0),
        source=cand.get("source") or "",
        song_id=str(cand.get("id") or ""),
    )


def clear_cache() -> None:
    _CACHE.clear()
