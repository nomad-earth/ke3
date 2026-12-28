"""封面：每册一张图，图里只有刊名、期号、卷次、条数与板块数。

内核不认识源名，封面自然也不许出现源名——它只画"这一册是什么"。
没有可用字体或没有 Pillow 时，静默跳过封面（打印一行提示），绝不因为封面把整期搞挂。
"""
from __future__ import annotations

import io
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


def render(title: str, issue: str, vol_no: int = 1, vol_total: int = 1,
           items: int = 0, sections: int = 0, footer: str = "kindleair") -> bytes | None:
    """画一张 1200×1800 的 PNG 封面；画不出来返回 None。"""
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

    # 中段：第 n/N 册（小字，居中线之上）
    if vol_total > 1:
        _center_spaced(draw, 1390, f"第 {vol_no} / {vol_total} 册", f_meta, DIM + (255,), gap=2)
        y_line = 1452
    else:
        y_line = 1452
    draw.line([(W / 2 - 60, y_line), (W / 2 + 60, y_line)], fill=GOLD + (150,), width=2)

    # 这一册有多少条、多少个板块
    _center_spaced(draw, y_line + 34, f"{items} 条 · {sections} 个板块", f_meta, PAPER + (210,), gap=2)

    # 底部一行极小字：标来源系统，不抢标题
    _center_spaced(draw, H - 104, footer.upper(), f_small, GOLD + (110,), gap=6)

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()
