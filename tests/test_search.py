"""提案の検索(LIKE による部分一致)。"""

from conftest import post

from litevoteboard import search


def _titles(html):
    import re

    return re.findall(r'<a class="title" href="/p/\d+/">([^<]*)</a>', html)


def _submit(client, title, body="本文", tags=""):
    res = post(client, "/submit", title=title, body=body, tags=tags)
    assert res.status_code == 303


def test_parse_query():
    assert search.parse_query("  ダーク　モード  ダーク ") == ["ダーク", "モード"]
    assert len(search.parse_query("a b c d e f g")) == search.MAX_TERMS
    assert search.parse_query("") == []


def test_finds_title_body_tag_and_comment(alice, ctx):
    _submit(alice, "ダークモードに対応", body="夜でも見やすく")
    _submit(alice, "一覧を速く", body="ページ送りが重い", tags="性能")
    _submit(alice, "通知がほしい")
    post(alice, "/p/3/comment", body="メールではなくチャットで")

    assert _titles(alice.get("/search", params={"q": "モード"}).text) == ["ダークモードに対応"]
    assert _titles(alice.get("/search", params={"q": "見やすく"}).text) == ["ダークモードに対応"]
    assert _titles(alice.get("/search", params={"q": "性能"}).text) == ["一覧を速く"]
    assert _titles(alice.get("/search", params={"q": "チャット"}).text) == ["通知がほしい"]
    # 2文字や1文字でも見つかる(全文検索の trigram では見つからない長さ)
    assert _titles(alice.get("/search", params={"q": "速"}).text) == ["一覧を速く"]


def test_all_terms_must_match(alice):
    _submit(alice, "ダークモード", body="夜に見やすい")
    _submit(alice, "ライトモード", body="昼に見やすい")
    assert _titles(alice.get("/search", params={"q": "モード 夜"}).text) == ["ダークモード"]
    assert len(_titles(alice.get("/search", params={"q": "モード 見やすい"}).text)) == 2


def test_wildcards_are_literal(alice):
    _submit(alice, "割引を100%にする")
    _submit(alice, "割引を10倍にする")
    assert _titles(alice.get("/search", params={"q": "100%"}).text) == ["割引を100%にする"]
    assert _titles(alice.get("/search", params={"q": "_"}).text) == []


def test_ascii_is_case_insensitive(alice):
    _submit(alice, "Support Dark Mode")
    assert _titles(alice.get("/search", params={"q": "dark"}).text) == ["Support Dark Mode"]


def test_hidden_items_are_not_found(admin):
    _submit(admin, "見える提案")
    _submit(admin, "消す提案")
    post(admin, "/p/1/comment", body="消すコメント")
    post(admin, "/admin/hide", kind="proposal", id="2", hidden="1")
    post(admin, "/admin/hide", kind="comment", id="1", hidden="1")
    assert _titles(admin.get("/search", params={"q": "消す"}).text) == []


def test_page_is_dynamic_and_escaped(alice, ctx):
    res = alice.get("/search", params={"q": "<script>x</script>"})
    assert res.status_code == 200
    assert "<script>x" not in res.text and "&lt;script&gt;x" in res.text
    assert res.headers["cache-control"] == "no-store"
    assert not ctx.cache._file("ja", "/search").exists()
    # 検索語なしならフォームだけ
    assert "search-form" in alice.get("/search").text


def test_paging(alice, ctx, monkeypatch):
    monkeypatch.setattr(search, "PAGE_SIZE", 2)
    for i in range(5):
        _submit(alice, f"提案{i}")
    first = alice.get("/search", params={"q": "提案"}).text
    assert len(_titles(first)) == 2 and 'href="/search?q=%E6%8F%90%E6%A1%88&amp;page=2"' in first
    assert len(_titles(alice.get("/search", params={"q": "提案", "page": "3"}).text)) == 1
    assert alice.get("/search", params={"q": "提案", "page": "4"}).status_code == 404


def test_rate_limited(alice):
    for _ in range(30):
        assert alice.get("/search", params={"q": "x"}).status_code == 200
    assert alice.get("/search", params={"q": "x"}).status_code == 429


def test_gate_limits_concurrency_and_queue():
    import asyncio
    import threading

    release = threading.Event()
    running = []

    def slow():
        running.append(1)
        release.wait(5)
        return "ok"

    async def scenario():
        gate = search.Gate(concurrency=1, max_waiting=1)
        first = asyncio.create_task(gate.run(slow))
        while not running:
            await asyncio.sleep(0.01)
        second = asyncio.create_task(gate.run(slow))  # 順番待ち
        await asyncio.sleep(0.05)
        assert len(running) == 1 and gate.waiting == 1
        try:
            await gate.run(slow)  # 待ちもいっぱい
            raise AssertionError("Busy になるはず")
        except search.Busy:
            pass
        release.set()
        assert await first == "ok" and await second == "ok"
        assert gate.waiting == 0

    asyncio.run(scenario())


def test_busy_returns_503(alice, app, monkeypatch):
    async def busy(*args):
        raise search.Busy

    monkeypatch.setattr(app.state.search_gate, "run", busy)
    res = alice.get("/search", params={"q": "x"})
    assert res.status_code == 503 and "混み合っています" in res.text
