"""第九轮夹具：封面。

用户反馈："为啥没有加上封面呢"。封面不是装饰，是 Kindle 书架上唯一能认出的东西——
五本同名期刊排在书架上，没有封面就只能看文件名。
"""
import json
import os
import sys
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ke3 import cover as cover_mod
from ke3 import profile as P
from ke3.build import build_books
from ke3.capture import Fetcher
from ke3.deliver import LocalOutbox
from ke3.runner import run
from ke3.state import State

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


T0 = datetime(2026, 5, 5, 6, 0, tzinfo=timezone.utc)


def renderer_ok() -> bool:
    """本机请得动画笔没有：有 Pillow、有中文字体。云端有，mac 开发机没有。
    没画笔不算缺陷——内核本来就要求画不出来也要照常出书，但断言要按本机能力写，
    不许假装封面存在。"""
    return cover_mod.render("x", "2026-05-05", 1, 1, 1, 1) is not None


def sections(n_items=6):
    return [{"name": "测试板块", "parent": "", "full": "测试板块", "name_en": "",
             "volume": "1", "domain": "x.invalid",
             "items": [{"source_id": "s-a", "item_key": f"k{i}", "title": f"标题{i}",
                        "body": "正文" * 30} for i in range(n_items)]}]


@case
def cover_is_inside_the_epub_and_declared():
    """封面图 + cover.xhtml 都要在包里，opf 里要有 name=cover 和 guide 引用。"""
    tmp = tempfile.mkdtemp()
    p = build_books("2026-05-05", "试刊", sections(), tmp, 60)[0]
    if not renderer_ok():
        with zipfile.ZipFile(p) as z:
            assert "OEBPS/cover.png" not in z.namelist()
            assert "OEBPS/sec-1.xhtml" in z.namelist(), "没画笔时正文也不许丢"
        print("   （本机无 Pillow/字体：只验画不出来也照常出书）")
        return
    with zipfile.ZipFile(p) as z:
        names = z.namelist()
        assert "OEBPS/cover.png" in names, names
        assert "OEBPS/cover.xhtml" in names, names
        png = z.read("OEBPS/cover.png")
        assert png[:8] == b"\x89PNG\r\n\x1a\n", "封面不是 PNG"
        assert len(png) > 20000, f"封面太小，疑似空白：{len(png)} 字节"
        opf = z.read("OEBPS/content.opf").decode()
    assert 'name="cover" content="cover-img"' in opf, opf[:600]
    assert 'properties="cover-image"' in opf
    assert "<guide>" in opf and 'type="cover"' in opf
    # 封面必须是第一屏
    assert opf.index('idref="cover"') < opf.index('idref="toc"'), "封面不在正文之前"


@case
def cover_can_be_turned_off():
    """KE3_COVER=0 时不出封面，其余照旧（老版本兼容，也便于排查封面色板）。"""
    old = os.environ.get("KE3_COVER")
    os.environ["KE3_COVER"] = "0"
    try:
        tmp = tempfile.mkdtemp()
        p = build_books("2026-05-05", "试刊", sections(), tmp, 60)[0]
        with zipfile.ZipFile(p) as z:
            names = z.namelist()
            opf = z.read("OEBPS/content.opf").decode()
        assert "OEBPS/cover.png" not in names, names
        assert 'name="cover"' not in opf
    finally:
        if old is None:
            os.environ.pop("KE3_COVER", None)
        else:
            os.environ["KE3_COVER"] = old


@case
def missing_renderer_never_breaks_the_issue():
    """机器上没字体/Pillow 时，封面静默跳过，书必须照常出。
    （这条是真需求：云端换机、字体被裁，不许因为一张图整期发不出去。）"""
    old = cover_mod.render
    cover_mod.render = lambda *a, **k: None
    try:
        tmp = tempfile.mkdtemp()
        p = build_books("2026-05-05", "试刊", sections(), tmp, 60)[0]
        with zipfile.ZipFile(p) as z:
            assert "OEBPS/cover.png" not in z.namelist()
            assert "OEBPS/sec-1.xhtml" in z.namelist()
    finally:
        cover_mod.render = old


@case
def every_volume_gets_its_own_cover_number():
    """分卷时每册封面画自己的卷号，不是五个一模一样的封面。"""
    tmp = tempfile.mkdtemp()
    secs1 = sections(3)
    secs1[0]["volume"] = "1"
    secs2 = sections(3)
    secs2[0]["volume"] = "2"
    secs2[0]["name"] = "另一个板块"
    if not renderer_ok():
        print("   （本机无 Pillow/字体，跳过卷封面差异断言）")
        return
    p1 = build_books("2026-05-05", "试刊-卷1", secs1, tmp, 60)[0]
    p2 = build_books("2026-05-05", "试刊-卷2", secs2, tmp, 60)[0]
    with zipfile.ZipFile(p1) as z1, zipfile.ZipFile(p2) as z2:
        a = z1.read("OEBPS/cover.png")
        b = z2.read("OEBPS/cover.png")
    assert a != b, "两卷封面一模一样，卷号没画进去"


@case
def volume_number_survives_one_call_per_volume():
    """上层按卷各调一次时，卷号必须由调用方传进来。
    真事故：五本封面的巨大数字全写 01，因为每次装配只看得到自己那一册。"""
    tmp = tempfile.mkdtemp()
    p = build_books("2026-05-05", "试刊-卷2", sections(), tmp, 60,
                    volume_no=2, volume_total=5)[0]
    with zipfile.ZipFile(p) as z:
        opf = z.read("OEBPS/content.opf").decode()
    assert "第 2/5 册" in opf, opf[:400]


def _fake_pool(n=3):
    """造一小池黑白照片，下沿故意烧一行白字，模拟旧项目那 21 张 WhereMyLife 封面。"""
    from PIL import Image, ImageDraw
    tmp = tempfile.mkdtemp()
    for i in range(n):
        im = Image.new("L", (592, 800), 200 - i * 60)
        d = ImageDraw.Draw(im)
        for y in range(0, 800, 40):
            d.line([(0, y), (592, y)], fill=150 - i * 40)
        d.text((40, 560), "WhereMyLife", fill=255)
        im.save(os.path.join(tmp, f"c{i}.jpg"), quality=88)
    return tmp


@case
def photo_pool_wins_and_hides_the_burned_text():
    """有照片池就走照片封面：下沿必须是压死的黑，旧照片上的白字不能透出来。"""
    if not renderer_ok():
        print("   （本机无 Pillow/字体，跳过照片封面断言）")
        return
    from PIL import Image
    import io
    pool = _fake_pool()
    old = os.environ.get("KE3_COVERS_DIR")
    os.environ["KE3_COVERS_DIR"] = pool
    try:
        tmp = tempfile.mkdtemp()
        p = build_books("2026-05-05", "试刊", sections(), tmp, 60)[0]
        with zipfile.ZipFile(p) as z:
            png = z.read("OEBPS/cover.png")
        im = Image.open(io.BytesIO(png)).convert("L")
        assert im.size == (1200, 1800)
        # 只看左右两侧（中间要写条数白字，本来就亮）
        edge = im.crop((0, 1300, 120, 1800)).getdata()
        edge2 = im.crop((1080, 1300, 1200, 1800)).getdata()
        top = max(list(edge) + list(edge2))
        assert top < 60, f"下沿没有压黑，旧白字会透出来：最亮 {top}"
        # 照片区必须真的有图（不是整张纯黑）
        assert max(im.crop((0, 0, 1200, 600)).getdata()) > 120
    finally:
        if old is None:
            os.environ.pop("KE3_COVERS_DIR", None)
        else:
            os.environ["KE3_COVERS_DIR"] = old


@case
def photo_cover_differs_per_volume():
    """同一天五册不能五张同一幅照片。"""
    if not renderer_ok():
        print("   （本机无 Pillow/字体，跳过）")
        return
    pool = _fake_pool()
    old = os.environ.get("KE3_COVERS_DIR")
    os.environ["KE3_COVERS_DIR"] = pool
    try:
        a = cover_mod.render("试刊", "2026-05-05", 1, 5, 1, 1)
        b = cover_mod.render("试刊", "2026-05-05", 2, 5, 1, 1)
        assert a and b and a != b, "两册封面一样，没按卷轮换"
        c = cover_mod.render("试刊", "2026-05-06", 1, 5, 1, 1)
        assert c != a, "换一天还是同一张，没按天轮换"
    finally:
        if old is None:
            os.environ.pop("KE3_COVERS_DIR", None)
        else:
            os.environ["KE3_COVERS_DIR"] = old


@case
def split_volume_gets_its_own_title_and_photo():
    """一卷超容量被切成两本时：书名要标「续 n」，封面也要换一张。
    真事故：卷3 被切成 983 条 + 21 条两本，同名同封面，书架上分不出谁是谁。"""
    if not renderer_ok():
        print("   （本机无 Pillow/字体，跳过）")
        return
    pool = _fake_pool()
    old = os.environ.get("KE3_COVERS_DIR")
    os.environ["KE3_COVERS_DIR"] = pool
    try:
        tmp = tempfile.mkdtemp()
        big = sections(40)
        big[0]["volume"] = "3"
        ps = build_books("2026-05-05", "试刊-卷3", big, tmp, 20,
                         volume_no=3, volume_total=5)
        assert len(ps) >= 2, ps
        titles, covers = [], []
        for p in ps:
            with zipfile.ZipFile(p) as z:
                opf = z.read("OEBPS/content.opf").decode()
                import re as _re
                titles.append(_re.search(r"<dc:title>(.*?)</dc:title>", opf).group(1))
                covers.append(z.read("OEBPS/cover.png"))
        assert "续 1" in titles[0] and "续 2" in titles[1], titles
        assert covers[0] != covers[1], "续册封面和正册一样"
    finally:
        if old is None:
            os.environ.pop("KE3_COVERS_DIR", None)
        else:
            os.environ["KE3_COVERS_DIR"] = old


@case
def runner_output_has_a_cover():
    """整链跑一遍：真跑出来的那本书要有封面，不许只在 build 单测里成立。"""
    tmp = tempfile.mkdtemp()
    json.dump({"version": 1, "sources": [{"source_id": "s-a", "name": "甲源",
                                         "feed": "https://ex.invalid/a.xml",
                                         "window_hours": 24, "content_age_hours": 200}]},
              open(os.path.join(tmp, "profile.json"), "w", encoding="utf-8"), ensure_ascii=False)
    prof = P.load(os.path.join(tmp, "profile.json"))
    st = State(os.path.join(tmp, "state.db"))
    prof.sync(st)
    rss = ('<?xml version="1.0"?><rss version="2.0"><channel><item><guid>k1</guid>'
           '<title>一条新闻</title><description>正文</description>'
           f'<pubDate>{(T0 - timedelta(hours=1)).strftime("%a, %d %b %Y %H:%M:%S +0000")}'
           '</pubDate></item></channel></rss>')
    r = run(prof, st, "2026-05-05", Fetcher({"https://ex.invalid/a.xml": rss}),
            LocalOutbox(os.path.join(tmp, "ob")), os.path.join(tmp, "b"), "试刊", now=T0)
    assert r.result == "success", r
    with zipfile.ZipFile(r.files[0]) as z:
        names = z.namelist()
    if renderer_ok():
        assert "OEBPS/cover.png" in names, names
    else:
        assert "OEBPS/cover.png" not in names, names
        print("   （本机无 Pillow/字体，只验整链照常出书）")
    st.close()


if __name__ == "__main__":
    failed = 0
    for fn in CASES:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except Exception as e:
            failed += 1
            print(f"FAIL {fn.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(CASES) - failed}/{len(CASES)} 通过")
    sys.exit(1 if failed else 0)
