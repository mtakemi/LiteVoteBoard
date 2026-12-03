"""一覧の並び順と「対応中 / 完了」の切り替え。"""

import re

from conftest import post

from litevoteboard import services


def _titles(html):
    return re.findall(r'<a class="title" href="/p/\d+/">([^<]*)</a>', html)


def _setup(ctx):
    """A: 票が多い / B: コメントが多い / C: 新しく票が無い。"""
    uids = [services.register(ctx, f"user{i}", "correct horse").id for i in range(4)]
    a = services.create_proposal(ctx, uids[0], "提案A", "本文", None, "ui")
    b = services.create_proposal(ctx, uids[0], "提案B", "本文", None, "ui")
    services.create_proposal(ctx, uids[0], "提案C", "本文", None, "")
    for uid in uids:
        services.cast_vote(ctx, uid, a, 1)
    services.cast_vote(ctx, uids[1], b, 1)
    for _ in range(3):
        services.add_comment(ctx, uids[2], b, "議論")
    services.add_comment(ctx, uids[2], a, "最後のコメント")  # A が最近動いた
    return uids


def test_sort_orders(client, ctx):
    _setup(ctx)
    assert _titles(client.get("/").text) == ["提案A", "提案B", "提案C"]
    assert _titles(client.get("/latest/").text) == ["提案C", "提案B", "提案A"]
    assert _titles(client.get("/active/").text) == ["提案A", "提案B", "提案C"]
    assert _titles(client.get("/discussed/").text) == ["提案B", "提案A", "提案C"]
    assert _titles(client.get("/few-votes/").text) == ["提案C", "提案B", "提案A"]


def test_controls_keep_other_conditions(client, ctx):
    _setup(ctx)
    page = client.get("/t/ui/discussed/").text
    assert _titles(page) == ["提案B", "提案A"]
    assert 'href="/t/ui/closed/discussed/"' in page  # 状態を切り替えても並び順を保つ
    assert 'href="/t/ui/few-votes/"' in page
    assert re.search(r'<a href="/t/ui/discussed/" aria-current="page">コメント数</a>', page)
    cat = client.get("/c/general/closed/latest/")
    assert cat.status_code == 200 and "完了した提案はまだありません" in cat.text
    assert 'href="/closed/latest/"' in cat.text  # 「すべて」も同じ条件で


def test_unknown_sort_is_404(client, ctx):
    _setup(ctx)
    assert client.get("/c/general/bogus/").status_code == 404
    assert client.get("/closed/closed/").status_code == 404
    assert client.get("/search", params={"q": "A", "sort": "bogus"}).status_code == 404


def test_closed_lists_use_same_sorts(admin, ctx):
    _setup(ctx)
    for pid in (1, 2):
        post(admin, "/admin/status", id=str(pid), status="done")
    assert _titles(admin.get("/").text) == ["提案C"]
    assert _titles(admin.get("/closed/").text) == ["提案A", "提案B"]
    assert _titles(admin.get("/closed/latest/").text) == ["提案B", "提案A"]


def test_paging_keeps_sort(tmp_path):
    from starlette.testclient import TestClient

    from conftest import make_app

    app = make_app(tmp_path, page_size=2)
    _setup(app.state.ctx)
    with TestClient(app) as client:
        first = client.get("/latest/").text
        assert 'href="/latest/page/2/"' in first
        assert _titles(client.get("/latest/page/2/").text) == ["提案A"]


def test_search_sort(alice, ctx):
    _setup(ctx)
    page = alice.get("/search", params={"q": "本文", "sort": "latest"}).text
    assert _titles(page) == ["提案C", "提案B", "提案A"]
    assert 'href="/search?q=%E6%9C%AC%E6%96%87&amp;sort=discussed"' in page
    assert '<input type="hidden" name="sort" value="latest">' in page


def test_vote_refreshes_sorted_lists(client, ctx):
    uids = _setup(ctx)
    assert _titles(client.get("/few-votes/").text) == ["提案C", "提案B", "提案A"]
    for uid in uids[:2]:
        services.cast_vote(ctx, uid, 3, 1)
    # 一覧は消して作り直される(テストでは即時)
    assert _titles(client.get("/few-votes/").text) == ["提案B", "提案C", "提案A"]
