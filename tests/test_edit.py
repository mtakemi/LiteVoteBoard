"""提案・コメントの編集と編集履歴。"""

from urllib.parse import quote

from starlette.testclient import TestClient

from conftest import post


def site_file(ctx, url, lang="ja"):
    return ctx.settings.site_dir / lang / url.strip("/") / "index.html"


def other_client(app, name="bob"):
    c = TestClient(app, follow_redirects=False)
    c.__enter__()
    assert post(c, "/register", username=name, password="password1").status_code == 303
    return c


def test_author_can_edit_proposal(alice, proposal, ctx):
    form = alice.get("/p/1/edit").text
    assert "ダークモード対応" in form and "夜でも見やすく" in form and 'value="ui 改善"' in form

    alice.get("/p/1/")
    alice.get("/t/ui/")
    res = post(alice, "/p/1/edit", title="ダークモードとハイコントラスト", body="**両方**ほしい", tags="ui, a11y")
    assert res.status_code == 303 and res.headers["location"] == "/p/1/"
    assert not site_file(ctx, "/p/1/").exists()  # 詳細と一覧のキャッシュが消える
    assert not site_file(ctx, "/t/ui/").exists()

    page = alice.get("/p/1/").text
    assert "ダークモードとハイコントラスト" in page and "<strong>両方</strong>" in page
    assert '<span class="edited"' in page and "#a11y" in page and "#改善" not in page
    assert "ダークモードとハイコントラスト" in alice.get("/t/a11y/").text


def test_unchanged_edit_is_not_marked(alice, proposal):
    post(alice, "/p/1/edit", title="ダークモード対応", body="夜でも見やすく", tags="改善 ui")
    assert 'class="edited"' not in alice.get("/p/1/").text


def test_only_author_can_edit(app, alice, proposal):
    post(alice, "/p/1/comment", body="alice のコメント")
    bob = other_client(app)
    try:
        assert bob.get("/p/1/edit").status_code == 404
        assert post(bob, "/p/1/edit", title="乗っ取り", body="x").status_code == 404
        assert bob.get("/comments/1/edit").status_code == 404
        assert post(bob, "/comments/1/edit", body="乗っ取り").status_code == 404
        assert bob.get("/api/me?p=1").json()["mine"] == {"proposal": False, "comments": []}
    finally:
        bob.__exit__(None, None, None)
    assert "乗っ取り" not in alice.get("/p/1/").text
    assert alice.get("/api/me?p=1").json()["mine"] == {"proposal": True, "comments": [1]}


def test_admin_cannot_edit_others_posts(app, admin, proposal):
    bob = other_client(app)
    try:
        post(bob, "/submit", title="bob の提案", body="本文")
    finally:
        bob.__exit__(None, None, None)
    assert admin.get("/p/2/edit").status_code == 404


def test_anonymous_is_sent_to_login(client):
    assert client.get("/p/1/edit").headers["location"] == "/login?next=/p/1/edit"
    assert post(client, "/comments/1/edit", body="x").headers["location"] == "/login?next=/comments/1/edit"


def test_edit_validation_and_hidden_posts(admin, proposal):
    assert post(admin, "/p/1/edit", title="ab", body="x").status_code == 400
    assert post(admin, "/p/1/edit", title="valid", body="", tags="").status_code == 400
    post(admin, "/p/1/comment", body="コメント")
    assert post(admin, "/comments/1/edit", body="  ").status_code == 400

    post(admin, "/admin/hide", kind="comment", id="1", hidden="1")
    assert admin.get("/comments/1/edit").status_code == 404
    post(admin, "/admin/hide", kind="proposal", id="1", hidden="1")
    assert admin.get("/p/1/edit").status_code == 404


def test_comment_edit_and_history(admin, proposal):
    post(admin, "/p/1/comment", body="最初の文")
    res = post(admin, "/comments/1/edit", body="直した文")
    assert res.headers["location"] == "/comments/1"
    page = admin.get("/p/1/").text
    assert "直した文" in page and "最初の文" not in page and 'class="edited"' in page
    assert 'href="/admin/history/1/1"' in page

    history = admin.get("/admin/history/1/1").text
    assert "直した文" in history and "最初の文" in history

    post(admin, "/p/1/edit", title="新しいタイトル", body="新しい本文", tags="")
    history = admin.get("/admin/history/1").text
    assert "新しいタイトル" in history and "ダークモード対応" in history and "#改善" in history


def test_history_is_admin_only(app, alice, proposal):
    post(alice, "/p/1/edit", title="変更後", body="x")
    assert alice.get("/admin/history/1").status_code == 404
    assert alice.get("/admin/history/1/99").status_code == 404


def test_banned_words_apply_to_edits(tmp_path, monkeypatch):
    from conftest import make_app

    monkeypatch.setenv("LVB_BANNED_WORDS", "casino")
    app = make_app(tmp_path, plugins=("litevoteboard.plugins.banned_words",))
    with TestClient(app, follow_redirects=False) as c:
        post(c, "/register", username="dave", password="password1")
        post(c, "/submit", title="普通の提案", body="x")
        post(c, "/p/1/comment", body="普通のコメント")
        assert post(c, "/p/1/edit", title="casino", body="x").status_code == 400
        assert post(c, "/comments/1/edit", body="casino!").status_code == 400


def test_edit_events(alice, proposal, ctx):
    seen = []
    ctx.hooks.on("proposal_edited", lambda **kw: seen.append(("p", kw["proposal_id"])))
    ctx.hooks.on("comment_edited", lambda **kw: seen.append(("c", kw["comment_id"])))
    post(alice, "/p/1/comment", body="a")
    post(alice, "/p/1/edit", title="変更後のタイトル", body="x")
    post(alice, "/comments/1/edit", body="b")
    assert seen == [("p", 1), ("c", 1)]


def test_removed_attachments_are_unlinked(alice, ctx):
    from litevoteboard.models import Attachment

    def upload(name):
        return alice.post("/upload", content=b"%PDF-1.4 x", headers={
            "Content-Type": "application/octet-stream", "X-Upload-Name": quote(name)}).json()

    a, b = upload("a.pdf"), upload("b.pdf")
    post(alice, "/submit", title="添付つき", body=a["markdown"])
    post(alice, "/p/1/edit", title="添付つき", body=b["markdown"])
    with ctx.Session() as s:
        linked = {att.filename: att.proposal_id for att in s.query(Attachment)}
    assert linked == {"a.pdf": None, "b.pdf": 1}
