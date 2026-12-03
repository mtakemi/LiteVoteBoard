"""コメントが多い提案の分割表示(詳細ページは最初と最新だけ、間は古い順の固定ページ)。"""

import re

from litevoteboard import pages, services

from conftest import post


def _uid(ctx, name="alice"):
    with ctx.Session() as s:
        from litevoteboard.models import User

        return s.query(User).filter_by(username=name).one().id


def _add_comments(ctx, n, start=1):
    uid = _uid(ctx)
    for i in range(start, start + n):
        services.add_comment(ctx, uid, 1, f"コメント本文{i}番")


def _numbers(html):
    return [int(x) for x in re.findall(r"コメント本文(\d+)番", html)]


def test_few_comments_are_all_on_detail_page(alice, proposal, ctx):
    _add_comments(ctx, pages.COMMENTS_INLINE_MAX)
    page = alice.get("/p/1/").text
    assert _numbers(page) == list(range(1, 51))
    assert "comments-omitted" not in page
    assert alice.get("/p/1/c/1/").status_code == 404
    assert alice.get("/comments/30").headers["location"] == "/p/1/#c30"


def test_many_comments_show_first_and_latest(alice, proposal, ctx):
    _add_comments(ctx, 75)
    page = alice.get("/p/1/").text
    assert _numbers(page) == list(range(1, 11)) + list(range(56, 76))
    assert "コメント (75)" in page
    assert "間のコメント 45 件は省略しています" in page
    assert 'href="/p/1/c/1/"' in page and 'href="/p/1/c/2/"' in page

    first = alice.get("/p/1/c/1/").text
    assert _numbers(first) == list(range(1, 51))
    assert 'href="/p/1/c/2/"' in first and 'data-proposal-id="1"' in first
    assert _numbers(alice.get("/p/1/c/2/").text) == list(range(51, 76))
    assert alice.get("/p/1/c/3/").status_code == 404
    assert alice.get("/p/1/c/0/").status_code == 404


def test_comment_link_redirects_to_its_page(alice, proposal, ctx):
    _add_comments(ctx, 75)
    where = {cid: alice.get(f"/comments/{cid}").headers["location"] for cid in (5, 30, 52, 60)}
    assert where == {
        5: "/p/1/#c5",
        30: "/p/1/c/1/#c30",
        52: "/p/1/c/2/#c52",
        60: "/p/1/#c60",
    }
    assert alice.get("/comments/999").status_code == 404


def test_hidden_comments_are_not_counted(admin, proposal, ctx):
    _add_comments(ctx, 75)
    post(admin, "/admin/hide", kind="comment", id="3", hidden="1")
    assert admin.get("/comments/3").status_code == 404
    # 非表示を除いた古い順の位置で区切る(4番目以降が1つずつ前にずれる)
    assert admin.get("/comments/52").headers["location"] == "/p/1/c/2/#c52"
    assert admin.get("/comments/51").headers["location"] == "/p/1/c/1/#c51"
    assert 3 not in _numbers(admin.get("/p/1/c/1/").text)
    post(admin, "/admin/hide", kind="proposal", id="1", hidden="1")
    assert admin.get("/p/1/c/1/").status_code == 404
    assert admin.get("/comments/30").status_code == 404


def test_new_comment_refreshes_pages_but_vote_does_not(alice, proposal, ctx):
    _add_comments(ctx, 75)
    alice.get("/p/1/")
    alice.get("/p/1/c/2/")
    page_file = ctx.cache._file("ja", "/p/1/c/2/")
    assert page_file.exists()

    post(alice, "/p/1/vote", value="1")
    assert page_file.exists()  # 分割ページには票数が無いので消さない

    _add_comments(ctx, 1, start=76)
    assert not page_file.exists()
    assert _numbers(alice.get("/p/1/c/2/").text) == list(range(51, 77))
    assert _numbers(alice.get("/p/1/").text)[-1] == 76


def test_invalidate_tree_blocks_stale_save(tmp_path):
    from litevoteboard.pagecache import PageCache

    cache = PageCache(tmp_path, ["ja"])

    def render():
        cache.invalidate_tree("/p/1/c/")  # 描画中に分割ページがまとめて消された
        return "old"

    assert cache.get_or_render("ja", "/p/1/c/1/", render) == b"old"
    assert not cache._file("ja", "/p/1/c/1/").exists()
    # 別の提案のページは影響を受けない
    cache.get_or_render("ja", "/p/2/c/1/", lambda: "x")
    assert cache._file("ja", "/p/2/c/1/").exists()


def test_build_writes_comment_pages(alice, proposal, ctx):
    _add_comments(ctx, 75)
    pages.build_all(ctx)
    assert ctx.cache._file("ja", "/p/1/c/2/").exists()
    assert not ctx.cache._file("ja", "/p/1/c/3/").exists()
