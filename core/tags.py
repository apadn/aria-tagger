"""多格式音频标签读写层（基于 mutagen）。

统一四种标签家族：
  id3    — mp3 / wav / aiff / wv / tta / dsf / mpc
  flac   — flac
  vorbis — ogg / opus
  mp4    — m4a / m4b / mp4
  ape    — ape
  asf    — wma
"""
from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import Any

from mutagen import File as MFile

AUDIO_EXTS = {
    ".mp3", ".flac", ".m4a", ".m4b", ".mp4", ".ogg", ".opus",
    ".wav", ".aiff", ".aif", ".wv", ".ape", ".wma", ".dsf", ".tta", ".mpc",
}

_ID3_FAMILY = {".mp3", ".wav", ".aiff", ".aif", ".wv", ".tta", ".dsf", ".mpc"}
_VORBIS_FAMILY = {".ogg", ".opus"}

FIELDS = ("title", "artist", "album", "albumartist", "year", "genre", "track", "disc")

# 统一的元数据别名 -> 内部字段
_ID3_MAP = {
    "title": "TIT2", "artist": "TPE1", "album": "TALB", "albumartist": "TPE2",
    "year": "TDRC", "genre": "TCON", "track": "TRCK", "disc": "TPOS",
}
_VORBIS_MAP = {
    "title": "TITLE", "artist": "ARTIST", "album": "ALBUM", "albumartist": "ALBUMARTIST",
    "year": "DATE", "genre": "GENRE", "track": "TRACKNUMBER", "disc": "DISCNUMBER",
}
_MP4_MAP = {
    "title": "\xa9nam", "artist": "\xa9ART", "album": "\xa9alb", "albumartist": "aART",
    "year": "\xa9day", "genre": "\xa9gen", "track": "trkn", "disc": "disk",
}
_APE_MAP = {
    "title": "Title", "artist": "Artist", "album": "Album", "albumartist": "Album Artist",
    "year": "Year", "genre": "Genre", "track": "Track", "disc": "Disc",
}
_ASF_MAP = {
    "title": "Title", "artist": "Author", "album": "WM/AlbumTitle",
    "albumartist": "WM/AlbumArtist", "year": "WM/Year", "genre": "WM/Genre",
    "track": "WM/TrackNumber", "disc": "WM/PartOfSet",
}


def family_of(path: str | Path) -> str:
    ext = Path(path).suffix.lower()
    if ext in _ID3_FAMILY:
        return "id3"
    if ext == ".flac":
        return "flac"
    if ext in _VORBIS_FAMILY:
        return "vorbis"
    if ext in (".m4a", ".m4b", ".mp4"):
        return "mp4"
    if ext == ".ape":
        return "ape"
    if ext == ".wma":
        return "asf"
    return "id3"


def is_audio(path: str | Path) -> bool:
    return Path(path).suffix.lower() in AUDIO_EXTS


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return " / ".join(_text(v) for v in value if v not in (None, ""))
    return str(value).strip()


def _drop(tags, key) -> None:
    """删除标签键。FLAC/Vorbis 的标签对象 pop 只接受一个参数，不能传 default。"""
    try:
        del tags[key]
    except (KeyError, TypeError):
        pass


def _num(value: Any) -> str:
    """把 3/12、3 of 12 统一成 3。"""
    s = _text(value)
    m = re.match(r"\s*0*(\d+)", s)
    return m.group(1) if m else s


def _first_int(value: Any) -> str:
    s = _text(value)
    m = re.search(r"(\d{4})", s)
    return m.group(1) if m else s[:10]


def read_tags(path: str | Path) -> dict:
    p = Path(path)
    out: dict[str, Any] = {
        "path": str(p), "name": p.name, "ext": p.suffix.lower().lstrip("."),
        "size": p.stat().st_size if p.exists() else 0,
        "mtime": int(p.stat().st_mtime) if p.exists() else 0,
        "title": "", "artist": "", "album": "", "albumartist": "",
        "year": "", "genre": "", "track": "", "disc": "",
        "has_cover": False, "has_lyrics": False, "duration": 0, "bitrate": 0,
        "lossless": False, "error": "",
    }
    if not p.exists():
        out["error"] = "文件不存在"
        return out

    try:
        f = MFile(str(p))
    except Exception as exc:  # 损坏文件不应中断整目录扫描
        out["error"] = f"无法解析: {exc}"
        return out
    if f is None:
        out["error"] = "不支持的格式"
        return out

    fam = family_of(p)
    tags = f.tags if f.tags is not None else {}

    try:
        if fam == "id3":
            for field, frame in _ID3_MAP.items():
                out[field] = _text(tags.get(frame))
            out["year"] = _first_int(out["year"])
            out["track"] = _num(out["track"])
            out["disc"] = _num(out["disc"])
            out["has_cover"] = any(k.startswith("APIC") for k in tags.keys())
            out["has_lyrics"] = any(k.startswith("USLT") for k in tags.keys())
        elif fam == "flac":
            for field, key in _VORBIS_MAP.items():
                out[field] = _text(tags.get(key))
            out["year"] = _first_int(out["year"])
            out["track"] = _num(out["track"])
            out["disc"] = _num(out["disc"])
            out["has_cover"] = bool(getattr(f, "pictures", []))
            out["has_lyrics"] = bool(tags.get("LYRICS") or tags.get("UNSYNCEDLYRICS"))
        elif fam == "vorbis":
            for field, key in _VORBIS_MAP.items():
                out[field] = _text(tags.get(key))
            out["year"] = _first_int(out["year"])
            out["track"] = _num(out["track"])
            out["disc"] = _num(out["disc"])
            out["has_cover"] = bool(tags.get("METADATA_BLOCK_PICTURE"))
            out["has_lyrics"] = bool(tags.get("LYRICS") or tags.get("UNSYNCEDLYRICS"))
        elif fam == "mp4":
            for field, key in _MP4_MAP.items():
                val = tags.get(key)
                if field in ("track", "disc") and val:
                    pair = val[0]
                    out[field] = str(pair[0]) if isinstance(pair, tuple) and pair else _num(val)
                else:
                    out[field] = _text(val)
            out["year"] = _first_int(out["year"])
            out["has_cover"] = bool(tags.get("covr"))
            out["has_lyrics"] = bool(tags.get("\xa9lyr"))
        elif fam == "ape":
            for field, key in _APE_MAP.items():
                out[field] = _text(tags.get(key))
            out["year"] = _first_int(out["year"])
            out["track"] = _num(out["track"])
            out["has_cover"] = any(k.startswith("Cover Art") for k in tags.keys())
            out["has_lyrics"] = bool(tags.get("Lyrics"))
        elif fam == "asf":
            val = tags.get("WM/Picture")
            for field, key in _ASF_MAP.items():
                out[field] = _text(tags.get(key))
            out["year"] = _first_int(out["year"])
            out["track"] = _num(out["track"])
            out["has_cover"] = bool(val)
            out["has_lyrics"] = bool(tags.get("WM/Lyrics"))
    except Exception as exc:
        out["error"] = f"读取标签失败: {exc}"

    info = getattr(f, "info", None)
    if info is not None:
        out["duration"] = round(float(getattr(info, "length", 0) or 0))
        out["bitrate"] = int((getattr(info, "bitrate", 0) or 0) / 1000)
        out["lossless"] = bool(getattr(info, "bits_per_sample", 0))
    return out


def _cover_bytes(f, fam: str) -> tuple[bytes, str] | None:
    try:
        if fam == "id3":
            for key in f.tags.keys():
                if key.startswith("APIC"):
                    frame = f.tags[key]
                    return bytes(frame.data), frame.mime or "image/jpeg"
        elif fam == "flac":
            pics = getattr(f, "pictures", [])
            if pics:
                return pics[0].data, pics[0].mime or "image/jpeg"
        elif fam == "vorbis":
            raw = f.tags.get("METADATA_BLOCK_PICTURE")
            if raw:
                from mutagen.flac import Picture
                pic = Picture(base64.b64decode(str(raw[0])))
                return pic.data, pic.mime or "image/jpeg"
        elif fam == "mp4":
            covr = f.tags.get("covr")
            if covr:
                item = covr[0]
                mime = "image/png" if getattr(item, "imageformat", None) == 14 else "image/jpeg"
                return bytes(item), mime
    except Exception:
        return None
    return None


def read_cover(path: str | Path) -> tuple[bytes, str] | None:
    try:
        f = MFile(str(path))
        if f is None or f.tags is None:
            return None
        return _cover_bytes(f, family_of(path))
    except Exception:
        return None


def read_lyrics(path: str | Path) -> str:
    """读取内嵌歌词（不参与目录扫描，避免列表接口返回大段文本）。"""
    try:
        p = Path(path)
        f = MFile(str(p))
        if f is None or f.tags is None:
            return ""
        fam = family_of(p)
        tags = f.tags
        if fam == "id3":
            for key in tags.keys():
                if key.startswith("USLT"):
                    return str(tags[key].text or "").strip()
            return ""
        if fam in ("flac", "vorbis"):
            for key in ("LYRICS", "UNSYNCEDLYRICS", "lyrics", "unsyncedlyrics"):
                val = tags.get(key)
                if val:
                    return _text(val)
            return ""
        if fam == "mp4":
            return _text(tags.get("\xa9lyr"))
        if fam == "ape":
            return _text(tags.get("Lyrics") or tags.get("LYRICS"))
        if fam == "asf":
            return _text(tags.get("WM/Lyrics"))
    except Exception:
        return ""
    return ""


def _set_id3(tags, field: str, value: str) -> None:
    from mutagen.id3 import TIT2, TPE1, TALB, TPE2, TDRC, TCON, TRCK, TPOS
    frames = {"TIT2": TIT2, "TPE1": TPE1, "TALB": TALB, "TPE2": TPE2,
              "TDRC": TDRC, "TCON": TCON, "TRCK": TRCK, "TPOS": TPOS}
    fid = _ID3_MAP[field]
    if value:
        tags.delall(fid)
        tags.add(frames[fid](encoding=3, text=[value]))
    else:
        tags.delall(fid)


def write_tags(path: str | Path, meta: dict, cover: tuple[bytes, str] | None = None,
               lyrics: str | None = None, remove_cover: bool = False) -> dict:
    """写入标签，返回写入后的最新标签。cover 为 (bytes, mime)。"""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(str(p))
    fam = family_of(p)
    f = MFile(str(p))
    if f is None:
        raise ValueError("不支持的音频格式")

    if f.tags is None:
        f.add_tags()

    if fam == "id3":
        for field in FIELDS:
            _set_id3(f.tags, field, _text(meta.get(field)))
        if lyrics is not None:
            from mutagen.id3 import USLT
            f.tags.delall("USLT")
            if lyrics.strip():
                f.tags.add(USLT(encoding=3, lang="chi", desc="", text=lyrics))
        if remove_cover:
            for key in [k for k in f.tags.keys() if k.startswith("APIC")]:
                f.tags.delall(key)
        if cover:
            from mutagen.id3 import APIC
            data, mime = cover
            for key in [k for k in f.tags.keys() if k.startswith("APIC")]:
                f.tags.delall(key)
            f.tags.add(APIC(encoding=3, mime=mime, type=3, desc="Cover", data=data))
        f.save()

    elif fam in ("flac", "vorbis"):
        for field in FIELDS:
            key = _VORBIS_MAP[field]
            value = _text(meta.get(field))
            if value:
                f.tags[key] = [value]
            else:
                _drop(f.tags, key)
        if lyrics is not None:
            for key in ("LYRICS", "UNSYNCEDLYRICS"):
                _drop(f.tags, key)
            if lyrics.strip():
                f.tags["LYRICS"] = [lyrics]
        if fam == "flac":
            if remove_cover:
                f.clear_pictures()
            if cover:
                from mutagen.flac import Picture
                data, mime = cover
                f.clear_pictures()
                pic = Picture()
                pic.type, pic.mime, pic.data = 3, mime, data
                f.add_picture(pic)
        elif cover:
            from mutagen.flac import Picture
            data, mime = cover
            pic = Picture()
            pic.type, pic.mime, pic.data = 3, mime, data
            f.tags["METADATA_BLOCK_PICTURE"] = [base64.b64encode(pic.write()).decode()]
        f.save()

    elif fam == "mp4":
        for field in FIELDS:
            key = _MP4_MAP[field]
            value = _text(meta.get(field))
            if field in ("track", "disc"):
                if value.isdigit():
                    f.tags[key] = [(int(value), 0)]
                else:
                    _drop(f.tags, key)
                continue
            if value:
                f.tags[key] = [value]
            else:
                _drop(f.tags, key)
        if lyrics is not None:
            if lyrics.strip():
                f.tags["\xa9lyr"] = [lyrics]
            else:
                _drop(f.tags, "\xa9lyr")
        if remove_cover:
            _drop(f.tags, "covr")
        if cover:
            from mutagen.mp4 import MP4Cover
            data, mime = cover
            fmt = MP4Cover.FORMAT_PNG if "png" in mime else MP4Cover.FORMAT_JPEG
            f.tags["covr"] = [MP4Cover(data, imageformat=fmt)]
        f.save()

    elif fam == "ape":
        for field in FIELDS:
            key = _APE_MAP[field]
            value = _text(meta.get(field))
            if value:
                f.tags[key] = value
            elif key in f.tags:
                del f.tags[key]
        if lyrics is not None:
            if lyrics.strip():
                f.tags["Lyrics"] = lyrics
            elif "Lyrics" in f.tags:
                del f.tags["Lyrics"]
        if remove_cover and "Cover Art (Front)" in f.tags:
            del f.tags["Cover Art (Front)"]
        if cover:
            # mutagen 1.48 把 BinaryValue 改名为 APEBinaryValue，老版本仍是 BinaryValue
            try:
                from mutagen.apev2 import APEBinaryValue as _ApeBin
            except ImportError:  # pragma: no cover - 旧版本兼容
                from mutagen.apev2 import BinaryValue as _ApeBin
            data, mime = cover
            ext = "png" if "png" in mime else "jpg"
            f.tags["Cover Art (Front)"] = _ApeBin(b"cover." + ext.encode() + b"\x00" + data)
        f.save()

    elif fam == "asf":
        for field in FIELDS:
            key = _ASF_MAP[field]
            value = _text(meta.get(field))
            if value:
                f.tags[key] = [value]
            else:
                _drop(f.tags, key)
        if lyrics is not None:
            if lyrics.strip():
                f.tags["WM/Lyrics"] = [lyrics]
            else:
                _drop(f.tags, "WM/Lyrics")
        f.save()

    return read_tags(p)


def write_lyrics_only(path: str | Path, lyrics: str) -> dict:
    """只写歌词，不动其它字段（用于「单独抓取歌词」）。"""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(str(p))
    fam = family_of(p)
    f = MFile(str(p))
    if f is None:
        raise ValueError("不支持的音频格式")
    if f.tags is None:
        f.add_tags()
    text = lyrics or ""
    if fam == "id3":
        from mutagen.id3 import USLT
        f.tags.delall("USLT")
        if text.strip():
            f.tags.add(USLT(encoding=3, lang="chi", desc="", text=text))
    elif fam in ("flac", "vorbis"):
        for key in ("LYRICS", "UNSYNCEDLYRICS"):
            _drop(f.tags, key)
        if text.strip():
            f.tags["LYRICS"] = [text]
    elif fam == "mp4":
        if text.strip():
            f.tags["\xa9lyr"] = [text]
        else:
            _drop(f.tags, "\xa9lyr")
    elif fam == "ape":
        if text.strip():
            f.tags["Lyrics"] = text
        elif "Lyrics" in f.tags:
            del f.tags["Lyrics"]
    elif fam == "asf":
        if text.strip():
            f.tags["WM/Lyrics"] = [text]
        else:
            _drop(f.tags, "WM/Lyrics")
    f.save()
    return read_tags(p)


_LEAD_NUM = re.compile(r"^\s*(\d{1,3})\s*[\.\-_\)]?\s+(?=\S)")
_YEAR_TAG = re.compile(r"[\(\[]?(19|20)\d{2}[\)\]]?\s*$")


def guess_from_filename(path: str | Path) -> dict:
    """从文件名/目录名推断元数据，作为刮削搜索的初始关键词。"""
    p = Path(path)
    stem = p.stem
    stem = re.sub(r"[\(\[][^\)\]]*(320|flac|ape|wav|mp3|kbps|hires|dsd|24bit)[^\)\]]*[\)\]]",
                  "", stem, flags=re.I)
    track = ""
    m = _LEAD_NUM.match(stem)
    if m:
        track = str(int(m.group(1)))
        stem = stem[m.end():]
    stem = stem.replace("_", " ").strip(" -_")

    artist, title = "", stem
    alt_artist, alt_title = "", ""
    if " - " in stem:
        left, right = stem.split(" - ", 1)
        artist, title = left.strip(), right.strip()
        # 「标题 - 艺术家」和「艺术家 - 标题」都很常见，保留反序组合供打分兜底
        alt_artist, alt_title = right.strip(), left.strip()
    else:
        # 「郑秀文-越吻越伤心」这种只用一个短横线的情况同样常见，拆开再判断方向
        m3 = re.match(r"^([^-－—]{1,40})[-－—]([^-－—《》]{1,80})$", stem)
        if m3 and m3.group(1).strip() and m3.group(2).strip():
            left, right = m3.group(1).strip(), m3.group(2).strip()
            artist, title = left, right
            alt_artist, alt_title = right, left
        else:
            m2 = _YEAR_TAG.search(stem)
            if m2:
                title = stem[: m2.start()].strip(" -_")

    return {
        "title": title.strip(),
        "artist": artist.strip(),
        "alt_title": alt_title.strip(),
        "alt_artist": alt_artist.strip(),
        "album": p.parent.name if p.parent.name not in (".", "") else "",
        "track": track,
    }


def signature(track: dict) -> str:
    """用于判断是否已刮削：标题、艺术家、专辑齐全且不同于文件名。"""
    has_core = bool(track.get("title") and track.get("artist") and track.get("album"))
    return "tagged" if has_core else "raw"
