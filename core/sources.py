"""多源音乐元数据提供方：iTunes / MusicBrainz / NetEase。

统一输出候选结构：
{source, id, title, artist, album, albumartist, year, genre, track, disc,
 duration, cover_url, lyrics, score, raw_query}
"""
from __future__ import annotations

import ast
import asyncio
import difflib
import json
import re
import time
import unicodedata
from typing import Any

import httpx

try:  # 繁简统一，避免「陳奕迅」与「陈奕迅」匹配失败
    from opencc import OpenCC
    _T2S = OpenCC("t2s")
except Exception:
    _T2S = None

UA = "AriaTagger/1.0 (https://github.com/local/aria-tagger)"
TIMEOUT = httpx.Timeout(9.0, connect=5.0)

_NOISE = re.compile(r"[\(\[（【].*?[\)\]）】]|\b(feat|ft|featuring|remaster(ed)?|live|remix|version|explicit)\b\.?", re.I)
_PUNCT = re.compile(r"[^\w\u4e00-\u9fff]+")


def to_simplified(text: str) -> str:
    if not text or not _T2S:
        return text or ""
    try:
        return _T2S.convert(str(text))
    except Exception:
        return str(text)


def norm(text: str) -> str:
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", str(text)).lower()
    if _T2S and re.search(r"[\u4e00-\u9fff]", text):
        try:
            text = _T2S.convert(text)
        except Exception:
            pass
    text = _NOISE.sub(" ", text)
    text = _PUNCT.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def loads_loose(text: str):
    """酷我偶尔返回单引号的类 JSON，兼容一下。"""
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:
        pass
    try:
        return ast.literal_eval(text)
    except Exception:
        return None


def _ratio(a: str, b: str) -> float:
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        # 包含关系要按长度比例折算：「稻」包含于「稻香」不能算 0.92 的强匹配
        short, long_ = (a, b) if len(a) <= len(b) else (b, a)
        cover = len(short) / max(1, len(long_))
        if cover >= 0.6:
            return 0.92
        return round(0.5 + 0.4 * cover, 3)
    return difflib.SequenceMatcher(None, a, b).ratio()


_ARTIST_SPLIT = re.compile(r"\s*(?:[;；/、&,]|\bfeat\.?\b|\bft\.?\b)\s*", re.I)

# 同名但不是原曲的版本：写进去比不写更糟
_BAD_VARIANT = re.compile(r"伴奏|伴唱|卡拉|karaoke|off\s*vocal|instrumental|\binst\b|片段|试听|铃声|清唱", re.I)


def _artist_ratio(q: str, c: str) -> float:
    """多歌手文件（「邱有句;馒头ZouLiang」「A feat. B」）按其中任一位比对。

    只要候选的艺术家命中其中一位就算对上，避免因为「多写了一个合作者」
    把本来完全正确的候选打到阈值以下。
    """
    qn, cn = norm(q), norm(c)
    if not qn or not cn:
        return 0.0
    if qn == cn:
        return 1.0
    parts = [p for p in _ARTIST_SPLIT.split(q or "") if norm(p)]
    if len(parts) > 1:
        return max(_ratio(p, c) for p in parts)
    cparts = [p for p in _ARTIST_SPLIT.split(c or "") if norm(p)]
    if len(cparts) > 1:
        return max(_ratio(q, p) for p in cparts)
    return _ratio(q, c)


def score_candidate(query: dict, cand: dict) -> int:
    """根据标题/艺术家/专辑/时长给候选打分（0-100）。

    缺失字段不参与分母：文件没有艺术家标签时，只要标题对得上就该有机会达标，
    不能让「无 artist」把上限压到 60 分永远进「待确认」。
    """
    t_sim = _ratio(query.get("title", ""), cand.get("title", ""))
    has_artist = bool(norm(query.get("artist", "")))
    a_sim = _artist_ratio(query.get("artist", ""), cand.get("artist", "")) if has_artist else 0.0

    # 标题 6 / 艺术家 4 的加权相似度，撑起 78 分主体
    core = (t_sim * 0.6 + a_sim * 0.4) if has_artist else t_sim
    score = core * 78

    q_album = norm(query.get("album", ""))
    if q_album and not query.get("album_soft"):
        alb = _ratio(query["album"], cand.get("album", ""))
        score += alb * 18
        if alb < 0.35:  # 专辑明确不符（同名异专辑）要压一下
            score -= 6
    else:
        # 没有专辑信息或只有目录名弱线索：给中间分，不让专辑拖累
        score += 8
        if query.get("album_soft") and cand.get("album") \
                and _ratio(query["album"], cand["album"]) > 0.8:
            score += 6

    qd, cd = query.get("duration") or 0, cand.get("duration") or 0
    if qd > 30 and cd > 30:
        diff = abs(qd - cd)
        if has_artist:
            score += 10 if diff <= 3 else 6 if diff <= 10 else 2 if diff <= 20 \
                else -12 if diff > 45 else 0
        else:
            # 只靠标题时，时长是唯一独立证据，不符要重罚
            score += 10 if diff <= 3 else 2 if diff <= 10 else -8 if diff <= 20 else -18
    else:
        score += 5

    if has_artist and t_sim > 0.95 and a_sim > 0.95:
        score += 4
    # 伴奏 / 片段 / 试听这类同名版本不是原曲，宁可留给复核也不能直接写进去
    if _BAD_VARIANT.search(cand.get("title") or ""):
        score -= 30
    if not has_artist:
        # 只有标题时风险更高，封顶留出复核空间
        score = min(score, 88)
    return max(0, min(100, round(score)))


async def _get_json(client: httpx.AsyncClient, url: str, **kw) -> Any:
    resp = await client.get(url, **kw)
    resp.raise_for_status()
    return resp.json()


# ---------------------------------------------------------------- iTunes
async def search_itunes(client: httpx.AsyncClient, term: str, limit: int = 6) -> list[dict]:
    try:
        data = await _get_json(
            client, "https://itunes.apple.com/search",
            params={"term": term, "entity": "song", "limit": limit, "media": "music"},
        )
    except Exception:
        return []
    out = []
    for it in data.get("results", []):
        art = (it.get("artworkUrl100") or "").replace("100x100bb", "600x600bb")
        year = (it.get("releaseDate") or "")[:4]
        out.append({
            "source": "itunes",
            "id": str(it.get("trackId") or it.get("collectionId") or ""),
            "title": it.get("trackName") or "",
            "artist": it.get("artistName") or "",
            "album": it.get("collectionName") or "",
            "albumartist": it.get("artistName") or "",
            "year": year,
            "genre": it.get("primaryGenreName") or "",
            "track": str(it.get("trackNumber") or ""),
            "disc": str(it.get("discNumber") or ""),
            "duration": round((it.get("trackTimeMillis") or 0) / 1000),
            "cover_url": art,
            "lyrics": "",
        })
    return out


# ---------------------------------------------------------- MusicBrainz
_MB_LOCK = asyncio.Lock()
_MB_LAST = 0.0


async def search_musicbrainz(client: httpx.AsyncClient, term: str, limit: int = 5) -> list[dict]:
    global _MB_LAST
    async with _MB_LOCK:  # MusicBrainz 要求 ≤1 req/s
        wait = 1.05 - (time.monotonic() - _MB_LAST)
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            data = await _get_json(
                client, "https://musicbrainz.org/ws/2/recording",
                params={"query": term, "fmt": "json", "limit": limit},
                headers={"User-Agent": UA},
            )
        except Exception:
            return []
        finally:
            _MB_LAST = time.monotonic()

    out = []
    for rec in data.get("recordings", []):
        releases = rec.get("releases") or []
        rel = releases[0] if releases else {}
        media = (rel.get("media") or [{}])[0]
        artist = " / ".join(a.get("name", "") for a in rec.get("artist-credit", []) if isinstance(a, dict))
        mbid = rel.get("id") or rec.get("id")
        out.append({
            "source": "musicbrainz",
            "id": str(rec.get("id") or ""),
            "title": rec.get("title") or "",
            "artist": artist.strip(" /"),
            "album": rel.get("title") or "",
            "albumartist": artist.strip(" /"),
            "year": (rel.get("date") or "")[:4],
            "genre": "",
            "track": str(media.get("position") or ""),
            "disc": "1" if rel else "",
            "duration": round((rec.get("length") or 0) / 1000),
            "cover_url": f"https://coverartarchive.org/release/{mbid}/front-500" if mbid else "",
            "lyrics": "",
        })
    return out


# ------------------------------------------------------------- NetEase
_NE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
                  "(KHTML, like Gecko) Version/17.0 Safari/605.1.15",
    "Referer": "https://music.163.com/",
    "Cookie": "appver=2.9.7; os=osx",
}


async def netease_search_raw(client: httpx.AsyncClient, term: str, limit: int = 6) -> list[dict]:
    """网易云搜索，三个接口依次兜底（web 版很容易被限流）。"""
    endpoints = (
        ("https://music.163.com/api/cloudsearch/pc", {"s": term, "type": 1, "limit": limit, "offset": 0}),
        ("https://music.163.com/api/search/get", {"s": term, "type": 1, "limit": limit, "offset": 0}),
        ("https://music.163.com/api/search/get/web", {"s": term, "type": 1, "limit": limit, "offset": 0}),
    )
    for url, data in endpoints:
        try:
            resp = await client.post(url, data=data, headers=_NE_HEADERS)
            songs = ((resp.json().get("result") or {}).get("songs") or [])
        except Exception:
            continue
        if not songs:
            continue
        out = []
        for s in songs:
            ar = s.get("ar") or s.get("artists") or []
            al = s.get("al") or s.get("album") or {}
            publish = al.get("publishTime") or 0
            year = ""
            if publish:
                try:
                    import datetime as _dt
                    year = str(_dt.datetime.fromtimestamp(publish / 1000).year)
                except Exception:
                    year = ""
            out.append({
                "id": str(s.get("id") or ""),
                "name": s.get("name") or "",
                "artists": [a.get("name", "") for a in ar if isinstance(a, dict)],
                "album": al.get("name") or "",
                "album_id": str(al.get("id") or ""),
                "cover": al.get("picUrl") or "",
                "year": year,
                "duration": round((s.get("dt") or s.get("duration") or 0) / 1000),
                "track": s.get("no") or "",
                "disc": s.get("cd") or "",
            })
        return out
    return []


async def search_netease(client: httpx.AsyncClient, term: str, limit: int = 6) -> list[dict]:
    songs = await netease_search_raw(client, term, limit)
    out = []
    for s in songs:
        artist = " / ".join(s["artists"])
        out.append({
            "source": "netease",
            "id": s["id"],
            "title": s["name"],
            "artist": artist,
            "album": s["album"],
            "albumartist": artist,
            "year": s["year"],
            "genre": "",
            "track": str(s["track"] or ""),
            "disc": str(s["disc"] or ""),
            "duration": s["duration"],
            "cover_url": s["cover"],
            "lyrics": "",
            "_album_id": s["album_id"],
        })
    if out and any(not it["cover_url"] or not it["year"] for it in out):
        await _fill_netease_album(client, out)
    return out


async def _fill_netease_album(client: httpx.AsyncClient, items: list[dict]) -> None:
    ids = ",".join([it["id"] for it in items if it.get("id")])
    if not ids:
        return
    try:
        data = await _get_json(
            client, "https://music.163.com/api/song/detail",
            params={"ids": f"[{ids}]"}, headers=_NE_HEADERS,
        )
        detail = {str(s["id"]): s for s in data.get("songs", [])}
    except Exception:
        return
    for it in items:
        d = detail.get(it["id"])
        if not d:
            continue
        album = d.get("album") or {}
        it["cover_url"] = album.get("picUrl") or it["cover_url"]
        ts = album.get("publishTime") or 0
        if ts and not it.get("year"):
            try:
                import datetime as _dt
                it["year"] = str(_dt.datetime.fromtimestamp(ts / 1000).year)
            except Exception:
                pass
        if album.get("name") and not it.get("album"):
            it["album"] = album["name"]


async def netease_lyrics(client: httpx.AsyncClient, song_id: str) -> str:
    try:
        data = await _get_json(
            client, "https://music.163.com/api/song/lyric",
            params={"id": song_id, "lv": 1, "kv": 1, "tv": -1}, headers=_NE_HEADERS,
        )
    except Exception:
        return ""
    return ((data.get("lrc") or {}).get("lyric") or "").strip()


# --------------------------------------------------------------- Kuwo
_KW_HEADERS = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                  "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
}


async def search_kuwo(client: httpx.AsyncClient, term: str, limit: int = 8) -> list[dict]:
    try:
        resp = await client.get(
            "http://search.kuwo.cn/r.s",
            params={"all": term, "ft": "music", "itemset": "web_2013", "client": "kt",
                    "pn": 0, "rn": limit, "rformat": "json", "encoding": "utf8",
                    "vipver": 1, "show_copyright_off": 1, "newver": 1, "mobi": 1},
            headers=_KW_HEADERS,
        )
        data = loads_loose(resp.text) or {}
    except Exception:
        return []
    out = []
    for s in data.get("abslist", []):
        name = (s.get("SONGNAME") or "").replace("&nbsp;", " ").strip()
        if not name:
            continue
        pic = (s.get("web_albumpic_short") or "").strip()
        cover = ""
        if pic:
            cover = f"https://img4.kuwo.cn/star/albumcover/500/{pic.split('/', 1)[1]}" \
                if pic.startswith("120/") and "/" in pic else ""
        out.append({
            "source": "kuwo",
            "id": str(s.get("DC_TARGETID") or s.get("MUSICRID", "").replace("MUSIC_", "")),
            "title": name,
            "artist": (s.get("ARTIST") or "").replace("&", " / ").strip(),
            "album": (s.get("ALBUM") or "").strip(),
            "albumartist": (s.get("ARTIST") or "").split("&")[0].strip(),
            "year": "",
            "genre": "",
            "track": "",
            "disc": "",
            "duration": int(s.get("DURATION") or 0),
            "cover_url": cover,
            "lyrics": "",
        })
    return out


# --------------------------------------------------------------- facade
SOURCES = {
    "kuwo": ("酷我", search_kuwo),
    "netease": ("网易云", search_netease),
    "itunes": ("iTunes", search_itunes),
    "musicbrainz": ("MusicBrainz", search_musicbrainz),
}


def build_query(track: dict) -> dict:
    title = track.get("title") or track.get("_guess_title") or ""
    artist = track.get("artist") or track.get("_guess_artist") or ""
    q = {
        "title": title,
        "artist": artist,
        "album": track.get("album") or "",
        "album_soft": bool(track.get("album_soft")),
        "duration": track.get("duration") or 0,
        "term": " ".join(x for x in (artist, title) if x).strip() or title,
    }
    # 文件名「A - B」方向不确定，反序组合参与打分取高分
    alt_t = track.get("_alt_title") or ""
    alt_a = track.get("_alt_artist") or ""
    if alt_t and alt_a:
        q["alt"] = {"title": alt_t, "artist": alt_a}
    return q


def score_any(query: dict, cand: dict) -> int:
    """主组合与反序组合各打一次分，取较高者。"""
    best = score_candidate(query, cand)
    alt = query.get("alt")
    if alt:
        best = max(best, score_candidate({**query, **alt}, cand))
    return best


def apply_agreement_guard(query: dict, merged: list[dict]) -> None:
    """无艺术家标签时靠多源互相印证，防止同名异曲被直接写入（原地改 score）。

    允许放行：多个源给出同一「标题 + 艺术家」，或标题完全相同且时长差 ≤10 秒。
    其余情况压到阈值以下，留给人工 / 模型复核。
    """
    if norm(query.get("artist", "")):
        return
    agree: dict[str, set[str]] = {}
    for c in merged:
        key = f"{norm(c.get('title'))}|{norm(c.get('artist'))}"
        agree.setdefault(key, set()).add(c.get("source", ""))
    qd = query.get("duration") or 0
    for c in merged:
        key = f"{norm(c.get('title'))}|{norm(c.get('artist'))}"
        if len(agree.get(key, ())) >= 2:
            continue
        cd = c.get("duration") or 0
        strong = (_ratio(query.get("title", ""), c.get("title", "")) >= 0.98
                  and qd > 30 and cd > 30 and abs(qd - cd) <= 10)
        if not strong:
            c["score"] = min(c["score"], 84)


async def search_all(query: dict, sources: list[str] | None = None,
                     limit: int = 6) -> list[dict]:
    """并发查询所有源，去重后按分数排序。"""
    sources = sources or ["kuwo", "netease", "itunes", "musicbrainz"]
    term = query.get("term", "")
    if not term:
        return []
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True,
                                 headers={"User-Agent": UA}) as client:
        tasks = [SOURCES[s][1](client, term, limit) for s in sources if s in SOURCES]
        groups = await asyncio.gather(*tasks, return_exceptions=True)

    best: dict[str, dict] = {}
    for group in groups:
        if isinstance(group, Exception):
            continue
        for cand in group:
            if not norm(cand.get("title")):
                continue
            key = f"{norm(cand.get('title'))}|{norm(cand.get('artist'))}|{norm(cand.get('album'))}"
            cand["score"] = score_any(query, cand)
            if key not in best or cand["score"] > best[key]["score"]:
                best[key] = cand
    merged = sorted(best.values(), key=lambda c: c["score"], reverse=True)

    # 没有艺术家标签时靠多源互相印证：只有一个源给出该曲目、时长也对不上，
    # 就把分数压到阈值以下，交给人工 / 模型复核，避免同名异曲写错。
    apply_agreement_guard(query, merged)
    merged.sort(key=lambda c: c["score"], reverse=True)

    # 跨源互补：同一首歌在不同源各有长短，互相补齐年份与封面
    for c in merged:
        years, covers = [], []
        for o in merged:
            if o is c:
                continue
            same = (_ratio(c.get("title", ""), o.get("title", "")) > 0.95
                    and _ratio(c.get("artist", ""), o.get("artist", "")) > 0.9)
            if not same:
                continue
            if c.get("album") and o.get("album") and _ratio(c["album"], o["album"]) < 0.85:
                continue
            if o.get("year"):
                years.append(o["year"])
            if o.get("cover_url"):
                covers.append(o["cover_url"])
        if years:
            years = [y for y in years if str(y).isdigit()]
            if c.get("year", "").isdigit():
                years.append(c["year"])
            if years:
                c["year"] = min(years)  # 取最早发行年，避免再版/重制年份
        if not c.get("cover_url") and covers:
            c["cover_url"] = covers[0]
    return merged[:12]


async def fetch_cover(url: str) -> tuple[bytes, str] | None:
    if not url:
        return None
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True,
                                     headers={"User-Agent": UA}) as client:
            resp = await client.get(url)
            if resp.status_code != 200 or len(resp.content) < 1024:
                return None
            mime = resp.headers.get("content-type", "image/jpeg").split(";")[0]
            if not mime.startswith("image"):
                mime = "image/jpeg"
            return resp.content, mime
    except Exception:
        return None
