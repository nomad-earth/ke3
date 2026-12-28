"""第十轮夹具：目录要能跳到每一条。

用户看到封面写「965 条 · 85 个板块」，翻开目录只有 85 行，问「目录上只有 80 个什么意思」。
答案是这个目录只列了板块，没有列条目——一本九百多条的书，找某一篇只能一页页翻。
"""
import os
import re
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ke3.build import build_books

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


def sections(n=3):
    return [{"name": "甲源", "parent": "科技", "full": "科技 / 甲源", "name_en": "A",
             "volume": "1", "domain": "x.invalid",
             "items": [{"source_id": "s-a", "item_key": f"k{i}",
                        "title": f"第{i}篇新闻标题", "body": "正文" * 20}
                       for i in range(n)]}]


def book(secs=None, cap=60):
    tmp = tempfile.mkdtemp()
    p = build_books("2026-05-05", "试刊", secs or sections(), tmp, cap)[0]
    z = zipfile.ZipFile(p)
    return {n: z.read(n).decode() for n in z.namelist() if n.endswith((".xhtml", ".ncx"))}


@case
def toc_lists_every_article():
    """目录里每一条都要有名字，不是只列板块。"""
    d = book()
    nav = d["OEBPS/toc.xhtml"]
    for i in range(3):
        assert f"第{i}篇新闻标题" in nav, f"目录里没有第{i}条：{nav[:400]}"


@case
def every_toc_article_link_lands_on_a_real_anchor():
    """目录里的 #aN 必须在正文页里真实存在，否则点了跳不动。"""
    d = book()
    nav = d["OEBPS/toc.xhtml"]
    links = re.findall(r'href="(sec-\d+\.xhtml)#(a\d+)"', nav)
    assert len(links) == 3, links
    for sec, anchor in links:
        page = d[f"OEBPS/{sec}"]
        assert f'id="{anchor}"' in page, f"{sec} 里没有锚点 {anchor}"


@case
def ncx_carries_articles_too():
    """Kindle 的「前往 > 目录」用的是 NCX；它只写板块的话，设备上仍然只看到几个位置。"""
    d = book()
    ncx = d["OEBPS/toc.ncx"]
    assert ncx.count("<navPoint") == 4, ncx.count("<navPoint")  # 1 板块 + 3 条
    assert ncx.count('src="sec-1.xhtml#a') == 3
    # playOrder 必须严格递增，否则 Kindle 目录顺序会乱
    orders = [int(x) for x in re.findall(r'playOrder="(\d+)"', ncx)]
    assert orders == sorted(set(orders)), orders


@case
def toc_does_not_get_swamped_by_placeholders():
    """占位条目（某源今天没有新内容）也要进目录可点，但不许让目录崩掉 XML。"""
    secs = sections(2)
    secs[0]["items"].append({"source_id": "s-b", "item_key": "ph",
                             "title": "乙源 今日没有新内容", "body": "该源今日没有新内容。",
                             "is_placeholder": True})
    d = book(secs)
    nav = d["OEBPS/toc.xhtml"]
    assert "乙源 今日没有新内容" in nav
    assert nav.count("<li") == 5, nav.count("<li")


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
