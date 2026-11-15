from starlette.testclient import TestClient

from conftest import make_app, post


def site_file(ctx, url, lang="ja"):
    return ctx.settings.site_dir / lang / url.strip("/") / "index.html"


# --- アカウント -----------------------------------------------------------


def test_register_login_logout(client):
    assert post(client, "/register", username="bob", password="password1").status_code == 303
    assert client.get("/api/me").json() == {"user": "bob", "admin": False, "vote": 0}

    assert post(client, "/logout").status_code == 303
    assert client.get("/api/me").json()["user"] is None

    assert post(client, "/login", username="bob", password="wrong-password").status_code == 400
    assert post(client, "/login", username="bob", password="password1").status_code == 303
    assert client.get("/api/me").json()["user"] == "bob"


def test_register_validation(client):
    assert post(client, "/register", username="x", password="password1").status_code == 400
    assert post(client, "/register", username="bob", password="short").status_code == 400
    assert post(client, "/register", username="bob", password="password1").status_code == 303
    assert post(client, "/register", username="BOB", password="password1").status_code == 400


def test_login_rate_limit(client):
    for _ in range(10):
        assert post(client, "/login", username="nobody", password="x").status_code == 400
    assert post(client, "/login", username="nobody", password="x").status_code == 429


def test_login_next_cannot_leave_site(client):
    post(client, "/register", username="bob", password="password1")
    res = post(client, "/login", username="bob", password="password1", next="//evil.example/")
    assert res.headers["location"] == "/"
    res = post(client, "/login", username="bob", password="password1", next="/p/1/")
    assert res.headers["location"] == "/p/1/"


# --- 提案・投票・コメント -------------------------------------------------


def test_anonymous_is_sent_to_login(client):
    assert client.get("/submit").headers["location"] == "/login?next=/submit"
    assert post(client, "/p/1/vote", value="1").headers["location"] == "/login?next=/p/1/"
    assert post(client, "/p/1/comment", body="hi").headers["location"] == "/login?next=/p/1/"


def test_proposal_appears_in_lists(alice, proposal):
    assert proposal == "/p/1/"
    assert "ダークモード対応" in alice.get("/p/1/").text
    for url in ("/", "/latest/", "/t/ui/", "/t/改善/", "/tags/"):
        res = alice.get(url)
        assert res.status_code == 200, url
        assert "ダークモード対応" in res.text or url == "/tags/"
    assert "#改善" in alice.get("/tags/").text


def test_proposal_validation(alice):
    assert post(alice, "/submit", title="ab", body="x").status_code == 400
    assert post(alice, "/submit", title="valid title", body="").status_code == 400
    assert post(alice, "/submit", title="valid title", body="x", tags="a/b").status_code == 400
    assert post(alice, "/submit", title="valid title", body="x", tags="a b c d e f").status_code == 400
    assert post(alice, "/submit", title="valid title", body="x", category="999").status_code == 400


def test_vote_toggle_and_switch(alice, proposal, ctx):
    from litevoteboard.models import Proposal

    def counts():
        with ctx.Session() as s:
            p = s.get(Proposal, 1)
            return p.upvotes, p.downvotes, p.score

    post(alice, "/p/1/vote", value="1")
    assert counts() == (1, 0, 1)
    assert alice.get("/api/me?p=1").json()["vote"] == 1

    post(alice, "/p/1/vote", value="-1")  # 入れ替え
    assert counts() == (0, 1, -1)
    assert alice.get("/api/me?p=1").json()["vote"] == -1

    post(alice, "/p/1/vote", value="-1")  # 同じ票で取り消し
    assert counts() == (0, 0, 0)
    assert alice.get("/api/me?p=1").json()["vote"] == 0

    assert post(alice, "/p/1/vote", value="5").status_code == 400
    assert post(alice, "/p/999/vote", value="1").status_code == 404


def test_comment(alice, proposal):
    res = post(alice, "/p/1/comment", body="いいですね")
    assert res.headers["location"] == "/p/1/#c1"
    page = alice.get("/p/1/").text
    assert "いいですね" in page and "コメント (1)" in page
    assert "コメント 1" in alice.get("/").text
    assert post(alice, "/p/1/comment", body="   ").status_code == 400


def test_user_content_is_escaped(alice):
    post(alice, "/submit", title="<script>alert(1)</script>", body='<img src=x onerror="alert(1)">')
    post(alice, "/p/1/comment", body="<b>bold</b>")
    for url in ("/p/1/", "/"):
        text = alice.get(url).text
        assert "<script>alert" not in text and "<img" not in text and "<b>" not in text
    assert "&lt;script&gt;" in alice.get("/p/1/").text


# --- 静的HTMLキャッシュ ---------------------------------------------------


def test_pages_are_written_as_static_html(alice, proposal, ctx):
    assert not site_file(ctx, "/p/1/").exists()
    first = alice.get("/p/1/")
    assert site_file(ctx, "/p/1/").read_bytes() == first.content

    # 2回目はファイルから返る(DBを見ない)ことを、ファイルを書き換えて確かめる
    site_file(ctx, "/p/1/").write_text("from disk", encoding="utf-8")
    assert alice.get("/p/1/").text == "from disk"


def test_writes_invalidate_static_html(alice, proposal, ctx):
    alice.get("/p/1/")
    alice.get("/")
    alice.get("/t/ui/")
    post(alice, "/p/1/vote", value="1")
    assert not site_file(ctx, "/p/1/").exists()
    assert not site_file(ctx, "/").exists()
    assert not site_file(ctx, "/t/ui/").exists()
    assert '<strong class="score" title="スコア">1</strong>' in alice.get("/p/1/").text


def test_not_found_is_not_cached(client, ctx):
    assert client.get("/p/1/").status_code == 404
    assert client.get("/t/nothing/").status_code == 404
    assert client.get("/c/nothing/").status_code == 404
    assert client.get("/page/2/").status_code == 404
    assert not (ctx.settings.site_dir / "ja" / "p").exists()
    assert not (ctx.settings.site_dir / "ja" / "t").exists()


def test_cache_path_cannot_escape_site_dir(client, ctx):
    assert client.get("/t/%2e%2e/").status_code == 404
    assert client.get("/c/%2e%2e/").status_code == 404
    try:
        ctx.cache.get_or_render("ja", "/../outside/", lambda: "x")
    except ValueError:
        pass
    else:
        raise AssertionError("path traversal was not rejected")
    assert not (ctx.settings.site_dir / "outside").exists()


def test_static_pages_are_identical_for_everyone(alice, proposal, app):
    logged_in = alice.get("/p/1/").content
    with TestClient(app) as anonymous:
        assert anonymous.get("/p/1/").content == logged_in
    assert b"alice" in logged_in  # 投稿者名としては出る
    assert b'id="account-link">\xe3\x83\xad\xe3\x82\xb0\xe3\x82\xa4\xe3\x83\xb3<' in logged_in


def test_pagination(alice, tmp_path):
    app = make_app(tmp_path / "paged", page_size=2)
    with TestClient(app, follow_redirects=False) as c:
        post(c, "/register", username="carol", password="password1")
        for i in range(3):
            post(c, "/submit", title=f"proposal {i}", body="x")
        first = c.get("/latest/").text
        assert "proposal 2" in first and "proposal 1" in first and "proposal 0" not in first
        assert 'href="/latest/page/2/"' in first
        second = c.get("/latest/page/2/").text
        assert "proposal 0" in second and 'href="/latest/"' in second
        assert c.get("/latest/page/3/").status_code == 404


def test_build_all(alice, proposal, ctx):
    from litevoteboard.pages import build_all

    assert build_all(ctx) >= 12
    for url in ("/", "/latest/", "/tags/", "/t/ui/", "/t/改善/", "/p/1/"):
        assert site_file(ctx, url).exists(), url


def test_cache_can_be_disabled(tmp_path):
    app = make_app(tmp_path, static_cache=False)
    with TestClient(app) as c:
        assert c.get("/").status_code == 200
    assert not (app.state.ctx.settings.site_dir / "ja").exists()


# --- セキュリティ ---------------------------------------------------------


def test_cross_origin_post_is_rejected(alice, proposal):
    res = alice.post("/p/1/vote", data={"value": "1"}, headers={"Sec-Fetch-Site": "cross-site"})
    assert res.status_code == 403
    res = alice.post("/p/1/vote", data={"value": "1"}, headers={"Origin": "https://evil.example"})
    assert res.status_code == 403
    res = alice.post("/p/1/vote", data={"value": "1"}, headers={"Sec-Fetch-Site": "same-origin"})
    assert res.status_code == 303
    res = alice.post("/p/1/vote", data={"value": "1"}, headers={"Origin": "http://testserver"})
    assert res.status_code == 303


def test_only_urlencoded_forms_are_accepted(alice, proposal):
    assert alice.post("/p/1/vote", json={"value": "1"}).status_code == 415
    assert alice.post("/p/1/comment", data={"body": "x" * 70_000}).status_code == 413


def test_security_headers(client):
    for url in ("/", "/login", "/nope"):
        headers = client.get(url).headers
        assert "script-src 'self'" in headers["content-security-policy"]
        assert headers["x-content-type-options"] == "nosniff"
    assert client.get("/login").headers["cache-control"] == "no-store"
    assert client.get("/").headers["cache-control"] == "no-cache"


def test_session_cookie_flags(client):
    res = post(client, "/register", username="bob", password="password1")
    cookies = res.headers.get_list("set-cookie")
    session = next(c for c in cookies if c.startswith("lvb_session="))
    assert "httponly" in session.lower() and "samesite=lax" in session.lower()


# --- 管理 -----------------------------------------------------------------


def test_admin_requires_admin(alice, proposal):
    assert alice.get("/admin").status_code == 404
    assert post(alice, "/admin/hide", kind="proposal", id="1", hidden="1").status_code == 404
    assert post(alice, "/admin/category", slug="ui", name="UI").status_code == 404
    assert alice.get("/p/1/").status_code == 200


def test_admin_hide_and_categories(admin, proposal):
    assert admin.get("/admin").status_code == 200
    assert post(admin, "/admin/category", slug="ui", name="画面").status_code == 303
    assert post(admin, "/admin/category", slug="ui", name="重複").status_code == 400
    post(admin, "/submit", title="分類つきの提案", body="x", category="2")  # 1 は自動で作られる「一般」
    assert "分類つきの提案" in admin.get("/c/ui/").text

    post(admin, "/p/1/comment", body="消されるコメント")
    post(admin, "/admin/hide", kind="comment", id="1", hidden="1")
    page = admin.get("/p/1/").text
    assert "消されるコメント" not in page and "コメント (0)" in page

    admin.get("/")
    post(admin, "/admin/hide", kind="proposal", id="1", hidden="1")
    assert admin.get("/p/1/").status_code == 404
    assert "ダークモード対応" not in admin.get("/").text
    assert "ダークモード対応" in admin.get("/admin").text

    post(admin, "/admin/hide", kind="proposal", id="1", hidden="0")
    assert admin.get("/p/1/").status_code == 200


# --- プラグイン -----------------------------------------------------------


def test_plugins(tmp_path, monkeypatch):
    monkeypatch.setenv("LVB_BANNED_WORDS", "casino")
    app = make_app(tmp_path, plugins=("litevoteboard.plugins.banned_words",))
    ctx = app.state.ctx
    ctx.hooks.slot("footer", lambda: "<i>plain strings are escaped</i>")
    # render_body は Markdown から作ったHTMLを受け取り、加工したHTMLを返す
    ctx.hooks.filter("render_body", lambda html, kind: str(html).replace("<p>", '<p class="from-plugin">', 1))
    seen = []
    ctx.hooks.on("proposal_created", lambda **kw: seen.append(kw["proposal_id"]))
    ctx.hooks.on("proposal_created", lambda **kw: 1 / 0)  # 失敗しても本体は止まらない

    with TestClient(app, follow_redirects=False) as c:
        post(c, "/register", username="dave", password="password1")
        assert post(c, "/submit", title="Best CASINO", body="x").status_code == 400
        body = 'see https://example.com/a?b=1&c=2. <b>"https://x.test/"</b>'
        assert post(c, "/submit", title="link test", body=body).status_code == 303
        assert seen == [1]
        assert post(c, "/p/1/comment", body="casino!").status_code == 400

        page = c.get("/p/1/").text
        assert '<a href="https://example.com/a?b=1&amp;c=2" rel="nofollow ugc noopener">' in page
        assert '<p class="from-plugin">' in page
        assert "<b>" not in page
        assert "&lt;i&gt;plain strings are escaped&lt;/i&gt;" in page
