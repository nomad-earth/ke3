"""封面：每册一张图，图里只有刊名、期号、卷次、条数与来源数。

内核不认识源名，封面自然也不许出现源名——它只画"这一册是什么"。
没有可用字体或没有 Pillow 时，静默跳过封面（打印一行提示），绝不因为封面把整期搞挂。
"""
from __future__ import annotations

import io
import os
from datetime import date
from pathlib import Path

W, H = 1200, 1800

SERIF_BOLD = [
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-SemiBold.ttc",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
]
SERIF_LIGHT = [
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Light.ttc",
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
]
# 旧项目（KindleEar + WhereMyLife 封面池）的封面是「真实照片 + 底部粗白字」那种。
# 用户明确要这个路子：一台旧 Mac 上那 21 张照片按天轮换，字压在照片下沿。
PHOTO = [".jpg", ".jpeg", ".png"]
SANS_BLACK = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Black.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/System/Library/Fonts/Supplemental/Arial Black.ttf",
]
SANS = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Light.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
]

INK_TOP = (13, 20, 28)
INK_BOTTOM = (26, 40, 56)
GOLD = (198, 164, 92)
PAPER = (240, 236, 228)
DIM = (150, 164, 176)


def _font(paths: list[str], size: int):
    from PIL import ImageFont
    for p in paths:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                continue
    return None


def _gradient():
    from PIL import Image
    img = Image.new("RGB", (W, H), INK_TOP)
    px = img.load()
    for y in range(H):
        t = y / (H - 1)
        # 中间略亮，像纸面被灯照到
        k = 1 - abs(t - 0.45) * 1.4
        r = int(INK_TOP[0] + (INK_BOTTOM[0] - INK_TOP[0]) * t + 14 * k)
        g = int(INK_TOP[1] + (INK_BOTTOM[1] - INK_TOP[1]) * t + 18 * k)
        b = int(INK_TOP[2] + (INK_BOTTOM[2] - INK_TOP[2]) * t + 24 * k)
        for x in range(W):
            px[x, y] = (min(r, 255), min(g, 255), min(b, 255))
    return img


def _spaced(draw, xy, text: str, font, fill, gap: int = 6):
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=font, fill=fill)
        w = draw.textlength(ch, font=font)
        x += w + gap
    return x


def _center_spaced(draw, y, text: str, font, fill, gap: int = 6):
    total = sum(draw.textlength(c, font=font) for c in text) + gap * (len(text) - 1)
    _spaced(draw, ((W - total) / 2, y), text, font, fill, gap)


def photo_pool() -> list[Path]:
    """照片池目录：KE3_COVERS_DIR，其次当前目录下的 covers/。没有就返回空。"""
    cands = [os.environ.get("KE3_COVERS_DIR") or "", "covers"]
    for c in cands:
        if not c:
            continue
        d = Path(c)
        if d.is_dir():
            files = sorted(f for f in d.iterdir() if f.suffix.lower() in PHOTO)
            if files:
                return files
    return []


def _issue_ordinal(issue: str) -> int:
    try:
        y, m, d = (int(x) for x in str(issue)[:10].split("-"))
        return date(y, m, d).toordinal()
    except Exception:
        return date(2026, 1, 1).toordinal()


def render_photo(files: list[Path], title: str, issue: str, vol_no: int = 1,
                 vol_total: int = 1, items: int = 0, sections: int = 0,
                 part: int = 1, parts: int = 1) -> bytes | None:
    """照片封面：黑白照片铺满，下沿压一层暗渐变，粗白字刊名带黑投影。

    图里只用照片本身，不画任何源名；卷次/条数用最小字号压在下面一行。
    照片按「日期序数 + 册序」取模，同一天各册不同图、不同天不同图。
    """
    try:
        from PIL import Image, ImageDraw, ImageFilter, ImageOps
    except Exception:
        return None
    f_title = _font(SANS_BLACK, 150)
    f_meta = _font(SANS, 36)
    if not (f_title and f_meta):
        return None

    # 同一卷被切成几本时，续册必须换一张，不然书架上两本一模一样
    offset = (vol_no - 1) * max(parts, 1) + (part - 1)
    src = files[(_issue_ordinal(issue) + offset) % len(files)]
    try:
        im = Image.open(src).convert("L")
    except Exception:
        return None
    # 铺满 1200×1800（源图多为 592×800，放大后加一点锐化，电纸屏看不出来）
    scale = max(W / im.width, H / im.height)
    im = im.resize((max(W, int(im.width * scale + 0.5)), max(H, int(im.height * scale + 0.5))),
                   Image.LANCZOS)
    left = (im.width - W) // 2
    top = (im.height - H) // 2
    im = im.crop((left, top, left + W, top + H))
    im = ImageOps.autocontrast(im, cutoff=1)
    im = im.filter(ImageFilter.UnsharpMask(radius=2, percent=110, threshold=3))
    img = im.convert("RGB")

    # 下沿：先渐隐再压成一块实底黑。
    # 必须压到不透明——旧照片池每张下沿都烧着 "WhereMyLife" 白字，半透明盖不住，
    # 会和新书名叠成一团。
    shade = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    y_soft = int(H * 0.545)
    y_solid = int(H * 0.655)
    for y in range(y_soft, H):
        if y < y_solid:
            t = (y - y_soft) / max(1, y_solid - y_soft)
            a = int(255 * (t ** 1.5))
        else:
            a = 255
        sd.line([(0, y), (W, y)], fill=(6, 6, 6, a))
    img = Image.alpha_composite(img.convert("RGBA"), shade)
    draw = ImageDraw.Draw(img, "RGBA")

    # 标题：逐字加距、限制宽度；先画投影再画白字
    t = title
    while draw.textlength(t, font=f_title) > W - 140 and f_title.size > 70:
        f_title = _font(SANS_BLACK, f_title.size - 6) or f_title
    gap = 4
    total = sum(draw.textlength(c, font=f_title) for c in t) + gap * (len(t) - 1)
    x0 = (W - total) / 2
    ty = int(H * 0.775)
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    shd = ImageDraw.Draw(shadow)
    x = x0
    for ch in t:
        shd.text((x, ty + 7), ch, font=f_title, fill=(0, 0, 0, 190))
        x += draw.textlength(ch, font=f_title) + gap
    img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(7)))
    draw = ImageDraw.Draw(img, "RGBA")
    x = x0
    for ch in t:
        # 描边让字在亮照片上也不糊
        draw.text((x, ty), ch, font=f_title, fill=(255, 255, 255, 255),
                  stroke_width=2, stroke_fill=(0, 0, 0, 120))
        x += draw.textlength(ch, font=f_title) + gap

    # 标题上方一行：期号 + 卷次
    head = issue if vol_total <= 1 else f"{issue} · 第 {vol_no}/{vol_total} 册"
    if vol_total > 1 and parts > 1:
        head += f" · 续 {part}"          # 卷内续册：不标的话设备上会有两个「卷3」
    _center_spaced(draw, int(H * 0.712), head, f_meta, (235, 235, 235, 235), gap=1)
    # 标题下方一行：条数
    _center_spaced(draw, int(H * 0.935), f"{items} 条 · {sections} 个来源", f_meta,
                   (255, 255, 255, 185), gap=1)

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def render(title: str, issue: str, vol_no: int = 1, vol_total: int = 1,
           items: int = 0, sections: int = 0, footer: str = "kindleair",
           part: int = 1, parts: int = 1) -> bytes | None:
    """画一张 1200×1800 的 PNG 封面；画不出来返回 None。

    有照片池就用照片封面（用户要的旧项目那种）；没有就退回深墨金字那套。
    """
    pool = photo_pool()
    if pool:
        data = render_photo(pool, title, issue, vol_no, vol_total, items, sections,
                            part=part, parts=parts)
        if data:
            return data
    try:
        from PIL import Image, ImageDraw, ImageFilter
    except Exception:
        return None
    f_title = _font(SERIF_BOLD, 118)
    f_sub = _font(SERIF_LIGHT, 52)
    f_meta = _font(SANS, 34)
    f_small = _font(SANS, 26)
    if not (f_title and f_sub and f_meta):
        return None

    img = _gradient()
    draw = ImageDraw.Draw(img, "RGBA")

    # 顶部与底部的细金线
    draw.line([(90, 150), (W - 90, 150)], fill=GOLD + (160,), width=3)
    draw.line([(90, H - 150), (W - 90, H - 150)], fill=GOLD + (160,), width=3)
    # 四角小十字
    for cx, cy in ((90, 150), (W - 90, 150), (90, H - 150), (W - 90, H - 150)):
        draw.line([(cx - 12, cy), (cx + 12, cy)], fill=GOLD + (220,), width=3)
        draw.line([(cx, cy - 12), (cx, cy + 12)], fill=GOLD + (220,), width=3)

    # 淡淡的一层光斑，避免纯色发死
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([(W * 0.15, H * 0.06), (W * 0.85, H * 0.52)], fill=(255, 236, 200, 14))
    img = Image.alpha_composite(img.convert("RGBA"), glow.filter(ImageFilter.GaussianBlur(120)))
    draw = ImageDraw.Draw(img, "RGBA")

    # 刊名（过长自动缩字号）
    t = title
    while draw.textlength(t, font=f_title) > W - 240 and f_title.size > 60:
        f_title = _font(SERIF_BOLD, f_title.size - 6) or f_title
    _center_spaced(draw, 300, t, f_title, PAPER + (255,), gap=10)

    # 期号
    _center_spaced(draw, 486, issue, f_sub, GOLD + (235,), gap=4)

    # 卷次：大而淡的数字，落在中段空白处（单独一层，透明度可控）
    f_num = _font(SERIF_BOLD, 560)
    if f_num:
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        num = f"{vol_no:02d}"
        w = ld.textlength(num, font=f_num)
        ld.text(((W - w) / 2, 640), num, font=f_num, fill=(255, 245, 225, 255))
        # 把整层压到 9% 透明度，再叠上去
        r, g, b, a = layer.split()
        a = a.point(lambda v: int(v * 0.09))
        layer = Image.merge("RGBA", (r, g, b, a))
        img = Image.alpha_composite(img, layer)
        draw = ImageDraw.Draw(img, "RGBA")

    # 中段：第 n/N 册（小字，居中线之上）；卷内被切成多册时再标「续 k」
    if vol_total > 1:
        tag = f"第 {vol_no} / {vol_total} 册"
        if parts > 1:
            tag += f" · 续 {part}"
        _center_spaced(draw, 1390, tag, f_meta, DIM + (255,), gap=2)
        y_line = 1452
    else:
        y_line = 1452
    draw.line([(W / 2 - 60, y_line), (W / 2 + 60, y_line)], fill=GOLD + (150,), width=2)

    # 这一册有多少条、多少个来源
    _center_spaced(draw, y_line + 34, f"{items} 条 · {sections} 个来源", f_meta, PAPER + (210,), gap=2)

    # 底部一行极小字：标来源系统，不抢标题
    _center_spaced(draw, H - 104, footer.upper(), f_small, GOLD + (110,), gap=6)

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()
