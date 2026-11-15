import re
import sqlite3
from pathlib import Path

from starlette.testclient import TestClient

import litevoteboard
from conftest import make_app, post
from test_app import site_file

PACKAGE = Path(litevoteboard.__file__).parent


def test_catalogs_have_the_same_keys(ctx):
    ja, en = ctx.i18n.catalogs["ja"], ctx.i18n.catalogs["en"]
    assert set(ja) == set(en)
    assert all(ja.values()) and all(en.values())


def test_every_key_used_in_code_is_translated(ctx):
    used = set()
    for path in [*PACKAGE.glob("templates/*.html"), *PACKAGE.glob("*.py")]:
        text = path.read_text(encoding="utf-8")
        used |= set(re.findall(r"""\b(?:_|t|translate|Invalid)\((?:request, )?"([a-z_]+\.[a-z0-9_]+)\"""", text))
    assert len(used) > 60
    assert used <= set(ctx.i18n.catalogs["ja"]), used - set(ctx.i18n.catalogs["ja"])


def test_default_language_is_japanese(client):
    page = client.get("/").text
    assert '<html lang="ja">' in page and "人気の提案" in page


def test_anonymous_can_switch_language(client):
    res = client.post("/lang", data={"lang": "en"}, headers={"Referer": "http://testserver/latest/"})
    assert res.status_code == 303 and res.headers["location"] == "/latest/"
    page = client.get("/").text
    assert '<html lang="en">' in page and "Top proposals" in page and "人気の提案" not in page
    assert "Log in" in client.get("/login").text
    assert "Page not found" in client.get("/nope").text

    post(client, "/lang", lang="ja")
    assert "人気の提案" in client.get("/").text


def test_unsupported_language_is_rejected(client):
    assert post(client, "/lang", lang="xx").status_code == 400
    assert post(client, "/lang", lang="../en").status_code == 400
    client.cookies.set("lvb_lang", "../../etc")
    assert '<html lang="ja">' in client.get("/").text  # 不正なCookieは既定言語として扱う


def test_language_redirect_cannot_leave_site(client):
    res = client.post("/lang", data={"lang": "en"}, headers={"Referer": "https://evil.example/x"})
    assert res.headers["location"] == "/"


def test_language_is_saved_per_user(app, alice):
    post(alice, "/lang", lang="en")
    assert "Logged in as alice." in alice.get("/account").text

    # 別の端末(Cookieなし)でログインしても、保存した言語になる
    with TestClient(app, follow_redirects=False) as other:
        assert "ログイン" in other.get("/login").text
        post(other, "/login", username="alice", password="correct horse")
        assert "Logged in as alice." in other.get("/account").text

    # 他のユーザーには影響しない
    with TestClient(app, follow_redirects=False) as bob:
        post(bob, "/register", username="bob", password="password1")
        assert "bob としてログインしています。" in bob.get("/account").text


def test_language_chosen_before_registering_is_kept(app):
    with TestClient(app, follow_redirects=False) as c:
        post(c, "/lang", lang="en")
        post(c, "/register", username="erin", password="password1")
    with TestClient(app, follow_redirects=False) as other:
        post(other, "/login", username="erin", password="password1")
        assert "Logged in as erin." in other.get("/account").text


def test_static_html_is_cached_per_language(alice, proposal, ctx):
    ja = alice.get("/p/1/")
    post(alice, "/lang", lang="en")
    en = alice.get("/p/1/")
    assert "コメントを書く" in ja.text and "Write a comment" in en.text
    assert "ダークモード対応" in en.text  # 利用者が書いた内容は翻訳しない
    assert en.headers["vary"] == "Cookie"
    assert site_file(ctx, "/p/1/", "ja").read_bytes() == ja.content
    assert site_file(ctx, "/p/1/", "en").read_bytes() == en.content

    # 書き込みがあれば全言語ぶん消える
    post(alice, "/p/1/vote", value="1")
    assert not site_file(ctx, "/p/1/", "ja").exists()
    assert not site_file(ctx, "/p/1/", "en").exists()


def test_validation_errors_are_translated(alice):
    assert "タイトルは3〜120文字" in post(alice, "/submit", title="ab", body="x").text
    post(alice, "/lang", lang="en")
    assert "Title must be 3–120 characters" in post(alice, "/submit", title="ab", body="x").text
    res = post(alice, "/submit", title="valid title", body="x", tags="a/b")
    assert "Tag &#34;a/b&#34; contains unsupported characters" in res.text


def test_plugin_messages_are_translated(tmp_path, monkeypatch):
    monkeypatch.setenv("LVB_BANNED_WORDS", "casino")
    app = make_app(tmp_path, plugins=("litevoteboard.plugins.banned_words",))
    with TestClient(app, follow_redirects=False) as c:
        post(c, "/register", username="dave", password="password1")
        assert "投稿できない語句" in post(c, "/submit", title="casino!", body="x").text
        post(c, "/lang", lang="en")
        assert "not allowed" in post(c, "/submit", title="casino!", body="x").text


def test_default_language_can_be_changed(tmp_path):
    app = make_app(tmp_path, default_lang="en")
    with TestClient(app) as c:
        assert "Top proposals" in c.get("/").text


def test_lang_column_is_added_to_an_existing_database(tmp_path):
    # 言語設定の列が無かった頃のDBを再現する
    db = sqlite3.connect(tmp_path / "litevoteboard.db")
    db.execute(
        "CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(20) UNIQUE, "
        "password_hash VARCHAR(200), is_admin BOOLEAN, is_active BOOLEAN, created_at DATETIME)"
    )
    db.commit()
    db.close()

    app = make_app(tmp_path)
    with TestClient(app, follow_redirects=False) as c:
        assert post(c, "/register", username="old", password="password1").status_code == 303
        assert post(c, "/lang", lang="en").status_code == 303
        assert "Logged in as old." in c.get("/account").text
