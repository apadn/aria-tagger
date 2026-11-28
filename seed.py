"""生成演示曲库：带内嵌封面的 WAV 文件，部分文件故意不带标签用于演示自动刮削。"""
from __future__ import annotations

import io
import math
import struct
import wave
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).parent / "data" / "demo"
FONTS = Path("C:/Windows/Fonts")

PALETTES = [
    ((238, 108, 77), (168, 50, 60), (30, 20, 40)),
    ((90, 130, 220), (40, 60, 140), (10, 12, 30)),
    ((240, 200, 120), (200, 120, 60), (40, 24, 20)),
    ((120, 200, 190), (30, 90, 110), (8, 20, 28)),
    ((200, 160, 230), (110, 60, 160), (22, 12, 34)),
    ((230, 230, 235), (150, 150, 165), (60, 62, 70)),
]


def font(name: str, size: int) -> ImageFont.FreeTypeFont | None:
    """Linux 容器里通常没有中文字体，此时返回 None，封面只画渐变。"""
    for cand in (name, "msyh.ttc", "segoeuib.ttf", "arial.ttf", "DejaVuSans.ttf"):
        p = FONTS / cand
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size)
            except Exception:
                continue
    return None


def make_cover(idx: int, title: str, artist: str) -> bytes:
    c1, c2, c3 = PALETTES[idx % len(PALETTES)]
    size = 700
    img = Image.new("RGB", (size, size), c3)
    d = ImageDraw.Draw(img)
    # 垂直渐变
    for y in range(size):
        t = y / size
        col = tuple(int(c1[i] * (1 - t) + c2[i] * t) for i in range(3))
        d.line([(0, y), (size, y)], fill=col)
    # 抽象光斑
    blob = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bd = ImageDraw.Draw(blob)
    for k in range(3):
        r = 180 + k * 70
        cx = 120 + (idx * 97 + k * 191) % 460
        cy = 140 + (idx * 131 + k * 97) % 420
        bd.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 255, 255, 26))
    blob = blob.filter(ImageFilter.GaussianBlur(60))
    img = Image.alpha_composite(img.convert("RGBA"), blob).convert("RGB")
    d = ImageDraw.Draw(img)
    d.rectangle([40, 40, size - 40, size - 40], outline=(255, 255, 255, 90), width=2)

    f_title = font("msyhbd.ttc", 62)
    f_artist = font("msyh.ttc", 30)
    if f_title is None:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=88)
        return buf.getvalue()
    # 自动折行
    words, lines, cur = title.replace("《", "").replace("》", "").split(" "), [], ""
    for w in words:
        test = (cur + " " + w).strip()
        if d.textlength(test, font=f_title) > size - 150 and cur:
            lines.append(cur)
            cur = w
        else:
            cur = test
    lines.append(cur)
    y = size - 190 - 70 * (len(lines) - 1)
    for line in lines[:3]:
        d.text((78, y), line, font=f_title, fill=(255, 255, 255))
        y += 74
    d.text((80, size - 120), artist.upper(), font=f_artist, fill=(255, 255, 255, 200))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return buf.getvalue()


def make_wav(path: Path, seconds: float = 3.0, freq: float = 220.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rate, amp = 22050, 900
    frames = bytearray()
    total = int(rate * seconds)
    for i in range(total):
        env = min(1.0, i / 2000) * max(0.0, 1 - i / total)
        v = int(amp * env * math.sin(2 * math.pi * freq * i / rate))
        frames += struct.pack("<h", v)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))


ALBUMS = [
    {
        "artist": "陈奕迅", "album": "认了吧", "year": "2007", "genre": "流行",
        "tracks": [("好久不见", 1), ("淘汰", 2), ("月黑风高", 3)],
        "tagged": [True, False, False],
    },
    {
        "artist": "周杰伦", "album": "范特西", "year": "2001", "genre": "流行",
        "tracks": [("简单爱", 1), ("双截棍", 2), ("开不了口", 3)],
        "tagged": [False, False, True],
    },
    {
        "artist": "Radiohead", "album": "In Rainbows", "year": "2007", "genre": "Alternative",
        "tracks": [("15 Step", 1), ("Nude", 2), ("Weird Fishes", 3)],
        "tagged": [True, False, False],
    },
    {
        "artist": "Daft Punk", "album": "Random Access Memories", "year": "2013", "genre": "Electronic",
        "tracks": [("Get Lucky", 1), ("Instant Crush", 2)],
        "tagged": [False, False],
    },
    {
        "artist": "李志", "album": "被禁忌的游戏", "year": "2007", "genre": "民谣",
        "tracks": [("天空之城", 1), ("梵高先生", 2)],
        "tagged": [False, True],
    },
    {
        "artist": "Norah Jones", "album": "Come Away With Me", "year": "2002", "genre": "Jazz",
        "tracks": [("Don't Know Why", 1), ("Come Away With Me", 2)],
        "tagged": [True, False],
    },
]


def main(root: Path | None = None, force: bool = False) -> None:
    from mutagen.id3 import APIC, TALB, TCON, TIT2, TPE1, TPE2, TRCK, TDRC

    global ROOT
    if root is not None:
        ROOT = Path(root)
    ROOT.mkdir(parents=True, exist_ok=True)
    created = 0
    for idx, album in enumerate(ALBUMS):
        folder = ROOT / album["artist"] / f"{album['album']} ({album['year']})"
        cover = make_cover(idx, album["album"], album["artist"])
        for (title, no), tagged in zip(album["tracks"], album["tagged"]):
            fname = f"{no:02d}. {album['artist']} - {title}.wav"
            path = folder / fname
            if path.exists() and not force:
                continue
            # 重写时 wave 会截断文件，旧标签一并清空
            make_wav(path, seconds=3 + no * 0.4, freq=180 + idx * 40 + no * 22)
            from mutagen.wave import WAVE
            audio = WAVE(str(path))
            audio.add_tags()
            t = audio.tags
            t.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=cover))
            if tagged:
                t.add(TIT2(encoding=3, text=[title]))
                t.add(TPE1(encoding=3, text=[album["artist"]]))
                t.add(TPE2(encoding=3, text=[album["artist"]]))
                t.add(TALB(encoding=3, text=[album["album"]]))
                t.add(TDRC(encoding=3, text=[album["year"]]))
                t.add(TCON(encoding=3, text=[album["genre"]]))
                t.add(TRCK(encoding=3, text=[str(no)]))
                # 模拟真实曲目时长，便于时长打分
                t.add(TRCK(encoding=3, text=[str(no)]))
            audio.save()
            created += 1
    print(f"演示曲库就绪：{ROOT}（新增 {created} 个文件）")


if __name__ == "__main__":
    import sys
    main(force="--force" in sys.argv)
