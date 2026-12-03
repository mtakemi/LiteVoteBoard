"""自分の提案・コメント一覧。"""

from starlette.testclient import TestClient

from conftest import make_app, post


def test_my_proposals_and_comments(alice, proposal):
    post(alice, "/p/1/comment", body="**大事な**コメント ![図](/media/i/aaaaaaaaaaaaaaaaaaaaaa.png)")
    page = alice.get("/my/proposals")
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    assert 'href="/p/1/"' in page.text and "ダークモード対応" in page.text
    assert 'href="/p/1/edit"' in page.text

    page = alice.get("/my/comments").text
    assert 'href="/comments/1"' in page and "「ダークモード対応」へのコメント" in page
    assert "大事なコメント 図" in page  # Markdown の記号は抜き出しに出ない
    assert 'href="/comments/1/edit"' in page


def test_only_own_posts_are_listed(app, alice, proposal):
    with TestClient(app, follow_redirects=False) as bob:
        post(bob, "/register", username="bob", password="password1")
        post(bob, "/submit", title="bob の提案", body="x")
        post(bob, "/p/1/comment", body="bob のコメント")
        mine = bob.get("/my/proposals").text
        assert "bob の提案" in mine and "ダークモード対応" not in mine
        assert "bob のコメント" in bob.get("/my/comments").text
    assert "bob の提案" not in alice.get("/my/proposals").text
    assert "bob のコメント" not in alice.get("/my/comments").text


def test_hidden_posts_are_marked_without_links(admin, proposal):
    post(admin, "/p/1/comment", body="消されるコメント")
    post(admin, "/admin/hide", kind="comment", id="1", hidden="1")
    page = admin.get("/my/comments").text
    assert "消されるコメント" in page and "非表示" in page and 'href="/comments/1"' not in page

    post(admin, "/admin/hide", kind="proposal", id="1", hidden="1")
    page = admin.get("/my/proposals").text
    assert "ダークモード対応" in page and "非表示" in page and 'href="/p/1/"' not in page


def test_login_required_and_bad_urls(client):
    assert client.get("/my/proposals").headers["location"] == "/login?next=/my/proposals"
    assert client.get("/my/other").status_code == 404


def test_my_posts_pagination(tmp_path):
    from litevoteboard import services

    app = make_app(tmp_path)
    with TestClient(app, follow_redirects=False) as c:
        post(c, "/register", username="carol", password="password1")
        post(c, "/submit", title="最初の提案", body="x")
        for i in range(21):  # コメントの回数制限を避けて直接作る
            services.add_comment(app.state.ctx, 1, 1, f"comment-{i:02d}")
        first = c.get("/my/comments").text
        assert "comment-20" in first and "comment-00" not in first and 'href="/my/comments?page=2"' in first
        second = c.get("/my/comments?page=2").text
        assert "comment-00" in second and 'href="/my/comments"' in second
        assert c.get("/my/comments?page=3").status_code == 404


def test_nav_link_is_hidden_in_static_pages(alice, proposal):
    page = alice.get("/p/1/").text
    assert '<a href="/my/proposals" class="auth-only" hidden>' in page
