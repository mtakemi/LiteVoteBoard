"""パスキーでの新規登録、パスワードの設定、管理者によるユーザー管理のテスト。"""

import pytest
from starlette.testclient import TestClient

from conftest import make_app, post
from test_passkeys import ORIGIN, FakeAuthenticator, add_passkey, passkey_login


@pytest.fixture
def app(tmp_path):
    return make_app(tmp_path, origin=ORIGIN)


def fresh(app):
    return TestClient(app, follow_redirects=False)


def me(client):
    return client.get("/api/me").json()["user"]


def passkey_signup(client, authenticator, username):
    options = client.post("/passkey/signup/options", json={"username": username})
    if options.status_code != 200:
        return options
    return client.post(
        "/passkey/signup/verify",
        json={"credential": authenticator.create(options.json()), "next": "/latest/"},
    )


def login(client, username, password):
    return post(client, "/login", username=username, password=password)


# --- パスキーで新規登録 ---------------------------------------------------


def test_register_page_offers_a_choice_only_when_passkeys_work(app, tmp_path):
    with fresh(app) as c:
        page = c.get("/register").text
        assert "data-signup-method" in page and "passkey.js" in page
    with fresh(make_app(tmp_path / "plain")) as c:  # LVB_ORIGIN なし
        page = c.get("/register").text
        assert "data-signup-method" not in page and "passkey.js" not in page


def test_signup_with_passkey_only(app):
    authenticator = FakeAuthenticator()
    with fresh(app) as c:
        res = passkey_signup(c, authenticator, "Carol")
        assert res.status_code == 200 and res.json() == {"next": "/latest/"}
        assert me(c) == "carol"
        page = c.get("/account").text
        assert "パスワードは設定されていません" in page and "現在のパスワード" not in page

    with fresh(app) as other:
        assert login(other, "carol", "").status_code == 400  # パスワードではログインできない
        assert login(other, "carol", "anything-at-all").status_code == 400
        assert passkey_login(other, authenticator).status_code == 200
        assert me(other) == "carol"


def test_signup_user_handle_is_random(app, ctx):
    from litevoteboard.models import User

    options = None
    with fresh(app) as c:
        options = c.post("/passkey/signup/options", json={"username": "dave"}).json()
    handle = options["publicKey"]["user"]["id"]
    assert handle != "MQ" and len(handle) >= 16  # "MQ" は "1" (ユーザー番号) の base64url
    with ctx.Session() as s:
        assert s.query(User).count() == 0  # 1往復目ではアカウントを作らない


def test_signup_rejects_taken_or_bad_usernames(app, alice):
    with fresh(app) as c:
        res = passkey_signup(c, FakeAuthenticator(), "alice")
        assert res.status_code == 400 and "既に使われています" in res.json()["error"]
        res = passkey_signup(c, FakeAuthenticator(), "x")
        assert res.status_code == 400
        res = c.post("/passkey/signup/options", json={"username": 5})
        assert res.status_code == 400


def test_signup_username_taken_while_using_the_device(app):
    with fresh(app) as c, fresh(app) as rival:
        options = c.post("/passkey/signup/options", json={"username": "erin"}).json()
        post(rival, "/register", username="erin", password="password1")  # 先を越される
        res = c.post("/passkey/signup/verify", json={"credential": FakeAuthenticator().create(options)})
        assert res.status_code == 400 and "既に使われています" in res.json()["error"]
        assert me(c) is None


def test_signup_challenge_is_single_use_and_needs_options(app):
    authenticator = FakeAuthenticator()
    with fresh(app) as c:
        assert c.post("/passkey/signup/verify", json={"credential": {}}).status_code == 400
        options = c.post("/passkey/signup/options", json={"username": "frank"}).json()
        body = {"credential": authenticator.create(options)}
        assert c.post("/passkey/signup/verify", json=body).status_code == 200
        assert c.post("/passkey/signup/verify", json=body).status_code == 400


def test_signup_respects_closed_registration(tmp_path):
    app = make_app(tmp_path, origin=ORIGIN, open_registration=False)
    with fresh(app) as c:
        assert c.post("/passkey/signup/options", json={"username": "gina"}).status_code == 403


def test_passwordless_user_cannot_remove_last_passkey(app):
    first, second = FakeAuthenticator(), FakeAuthenticator()
    with fresh(app) as c:
        passkey_signup(c, first, "hank")
        res = post(c, "/passkey/delete", id="1")
        assert res.status_code == 400 and "最後のパスキーは削除できません" in res.text

        add_passkey(c, second)  # 2つあれば1つは消せる
        assert post(c, "/passkey/delete", id="1").status_code == 303
        assert post(c, "/passkey/delete", id="2").status_code == 400

        # パスワードを設定すれば、最後の1つも消せる
        assert post(c, "/account/password", new_password="password1").status_code == 303
        assert post(c, "/passkey/delete", id="2").status_code == 303
        assert login(c, "hank", "password1").status_code == 303


# --- 自分のパスワード -----------------------------------------------------


def test_change_own_password_logs_out_other_devices(app, alice):
    with fresh(app) as laptop:
        login(laptop, "alice", "correct horse")
        assert me(laptop) == "alice"

        res = post(alice, "/account/password", current_password="wrong", new_password="new password")
        assert res.status_code == 400 and "現在のパスワードが違います" in res.text
        res = post(alice, "/account/password", current_password="correct horse", new_password="short")
        assert res.status_code == 400

        res = post(alice, "/account/password", current_password="correct horse", new_password="new password")
        assert res.headers["location"] == "/account?saved=1"
        assert me(alice) == "alice"  # 変更した端末はログインしたまま
        assert me(laptop) is None  # 他の端末はログアウトされる
        assert login(laptop, "alice", "correct horse").status_code == 400
        assert login(laptop, "alice", "new password").status_code == 303


def test_password_change_is_rate_limited(alice):
    for _ in range(10):
        res = post(alice, "/account/password", current_password="wrong", new_password="new password")
        assert "現在のパスワードが違います" in res.text
    # 回数を超えると、正しいパスワードでも受け付けない(総当たり対策)
    res = post(alice, "/account/password", current_password="correct horse", new_password="new password")
    assert res.status_code == 400 and "現在のパスワードが違います" not in res.text


def test_expired_session_clears_the_marker_cookie(app, alice, ctx):
    from litevoteboard.models import User

    with ctx.Session.begin() as s:
        s.get(User, 1).session_epoch += 1
    res = alice.get("/api/me")
    assert res.json()["user"] is None
    assert any(c.startswith("lvb_auth=") for c in res.headers.get_list("set-cookie"))


# --- 管理者: ユーザー管理 -------------------------------------------------


@pytest.fixture
def bob(app):
    with fresh(app) as c:
        post(c, "/register", username="bob", password="password1")
        yield c


def test_user_admin_requires_admin(app, alice, bob):
    for url in ("/admin/users", "/admin/users/1"):
        assert bob.get(url).status_code == 404
    assert post(bob, "/admin/users", username="x_user", password="password1").status_code == 404
    assert post(bob, "/admin/users/1", action="delete", confirm="1").status_code == 404
    with fresh(app) as anonymous:
        assert anonymous.get("/admin/users").headers["location"] == "/login?next=/admin/users"


def test_list_and_search_users(admin, bob):
    page = admin.get("/admin/users").text
    assert "alice" in page and "bob" in page and "管理者" in page
    page = admin.get("/admin/users?q=bo").text
    assert "bob" in page and ">alice<" not in page
    assert "該当するユーザーはいません" in admin.get("/admin/users?q=zzz").text


def test_admin_creates_user(app, admin):
    res = post(admin, "/admin/users", username="Ivy", password="initial123", is_admin="1")
    assert res.status_code == 303 and res.headers["location"] == "/admin/users/2"
    assert "ivy" in admin.get("/admin/users/2").text
    res = post(admin, "/admin/users", username="ivy", password="initial123")
    assert res.status_code == 400 and "既に使われています" in res.text
    assert 'value="ivy"' in res.text and "initial123" not in res.text  # パスワードは再表示しない
    with fresh(app) as c:
        assert login(c, "ivy", "initial123").status_code == 303
        assert c.get("/api/me").json() == {"user": "ivy", "admin": True, "vote": 0}


def test_admin_renames_user_and_static_pages_follow(admin, bob, ctx):
    post(bob, "/submit", title="bob の提案", body="x")
    assert "bob" in admin.get("/p/1/").text
    res = post(admin, "/admin/users/2", action="update", username="robert", is_active="1")
    assert res.headers["location"] == "/admin/users/2?saved=1"
    page = admin.get("/p/1/").text
    assert "robert" in page and ">bob<" not in page
    assert me(bob) == "robert"  # 名前はセッションではなくDBから読む

    res = post(admin, "/admin/users/2", action="update", username="alice", is_active="1")
    assert res.status_code == 400 and "既に使われています" in res.text


def test_admin_suspends_user_immediately(admin, bob):
    assert me(bob) == "bob"
    post(admin, "/admin/users/2", action="update", username="bob")  # チェックなし = 停止
    assert me(bob) is None
    assert post(bob, "/submit", title="still here?", body="x").headers["location"].startswith("/login")
    assert login(bob, "bob", "password1").status_code == 400
    assert "停止中" in admin.get("/admin/users").text

    post(admin, "/admin/users/2", action="update", username="bob", is_active="1")
    assert login(bob, "bob", "password1").status_code == 303


def test_admin_grants_and_revokes_admin(admin, bob):
    post(admin, "/admin/users/2", action="update", username="bob", is_admin="1", is_active="1")
    login(bob, "bob", "password1")  # 権限が変わるとログインし直しになる
    assert bob.get("/admin/users").status_code == 200
    post(admin, "/admin/users/2", action="update", username="bob", is_active="1")
    assert me(bob) is None  # 権限を外されたセッションは即座に無効
    login(bob, "bob", "password1")
    assert bob.get("/admin/users").status_code == 404


def test_admin_cannot_lock_themselves_out(admin):
    for fields in ({"is_active": "1"}, {"is_admin": "1"}, {}):
        res = post(admin, "/admin/users/1", action="update", username="alice", **fields)
        assert res.status_code == 400 and "自分自身" in res.text
    res = post(admin, "/admin/users/1", action="delete", confirm="1")
    assert res.status_code == 400
    assert admin.get("/admin/users").status_code == 200
    assert "アカウントを削除" not in admin.get("/admin/users/1").text


def test_admin_resets_password_to_recover_passkey_user(app, admin):
    authenticator = FakeAuthenticator()
    with fresh(app) as phone:
        passkey_signup(phone, authenticator, "jane")  # id=2、パスワードなし
        assert "パスキーのみ" in admin.get("/admin/users/2").text

        # 端末をなくした → 管理者が仮のパスワードを設定する
        assert post(admin, "/admin/users/2", action="password", password="short").status_code == 400
        post(admin, "/admin/users/2", action="password", password="temporary1")
        assert me(phone) is None  # 既存のセッションは無効
        with fresh(app) as new_phone:
            assert login(new_phone, "jane", "temporary1").status_code == 303
            # なくした端末のパスキーは管理者が消せる(パスワードがあるので最後の1つでも可)
            assert post(admin, "/admin/users/2", action="delete_passkey", passkey_id="1").status_code == 303
            assert passkey_login(new_phone, authenticator).status_code == 400


def test_admin_cannot_remove_last_login_method(app, admin):
    with fresh(app) as c:
        passkey_signup(c, FakeAuthenticator(), "kate")
    res = post(admin, "/admin/users/2", action="delete_passkey", passkey_id="1")
    assert res.status_code == 400 and "最後のパスキー" in res.text


def test_admin_deletes_user_and_keeps_posts(app, admin, bob):
    post(bob, "/submit", title="bob の提案", body="x")
    post(bob, "/p/1/comment", body="bob のコメント")
    post(bob, "/p/1/vote", value="1")

    res = post(admin, "/admin/users/2", action="delete")
    assert res.status_code == 400 and "確認のチェック" in res.text
    assert post(admin, "/admin/users/2", action="delete", confirm="1").headers["location"] == "/admin/users"

    assert me(bob) is None
    assert login(bob, "bob", "password1").status_code == 400
    page = admin.get("/p/1/").text
    assert "bob の提案" in page and "bob のコメント" in page and "退会したユーザー" in page
    assert '<strong class="score" title="スコア">1</strong>' in page  # 投票は残る
    assert "退会したユーザー" in admin.get("/").text
    assert "削除済み" in admin.get("/admin/users").text
    assert post(admin, "/admin/users/2", action="delete", confirm="1").status_code == 404

    # ユーザー名は再び使える
    with fresh(app) as c:
        assert post(c, "/register", username="bob", password="password2").status_code == 303


def test_admin_deletes_user_and_hides_their_posts(admin, bob):
    post(admin, "/submit", title="alice の提案", body="x")
    post(bob, "/submit", title="bob のスパム", body="x")
    post(bob, "/p/1/comment", body="スパムコメント")
    post(admin, "/p/1/comment", body="普通のコメント")
    assert "コメント 2" in admin.get("/").text

    post(admin, "/admin/users/2", action="delete", confirm="1", hide_content="1")
    assert admin.get("/p/2/").status_code == 404
    page = admin.get("/p/1/").text
    assert "スパムコメント" not in page and "普通のコメント" in page and "コメント (1)" in page
    top = admin.get("/").text
    assert "bob のスパム" not in top and "コメント 1" in top


def test_asset_urls_change_with_their_content(app, client, ctx, tmp_path):
    import re

    page = client.get("/register").text
    assert re.search(r'/static/style\.css\?v=[0-9a-f]{10}"', page)
    assert re.search(r'/static/passkey\.js\?v=[0-9a-f]{10}"', page)

    # アセットが変わったら(=アップデート後の起動)、古いURLを含む静的HTMLは作り直す
    client.get("/")
    assert (ctx.settings.site_dir / "ja" / "index.html").exists()
    (ctx.settings.site_dir / ".assets").write_text("old", encoding="ascii")
    make_app(tmp_path, origin=ORIGIN)
    assert not (ctx.settings.site_dir / "ja" / "index.html").exists()


def test_old_sessions_without_epoch_still_work(app, alice):
    # 以前のバージョンのセッション(epoch なし)はそのまま使える
    import base64
    import json

    from itsdangerous import TimestampSigner

    signer = TimestampSigner(app.state.ctx.settings.secret_key)
    old = signer.sign(base64.b64encode(json.dumps({"uid": 1, "name": "alice"}).encode())).decode()
    with fresh(app) as c:
        c.cookies.set("lvb_session", old)
        assert me(c) == "alice"


# --- 初期管理者 (.env の LVB_ADMIN_PASSWORD) ---------------------------


def test_initial_admin_is_created_once(tmp_path):
    app = make_app(tmp_path, admin_username="root", admin_password="first-password")
    with TestClient(app, follow_redirects=False) as c:
        assert post(c, "/login", username="root", password="first-password").status_code == 303
        assert c.get("/api/me").json()["admin"] is True
        # 管理画面からパスワードを変える
        res = post(c, "/account/password", current_password="first-password",
                   new_password="changed-password")
        assert res.status_code in (200, 303)
        assert post(c, "/login", username="root", password="changed-password").status_code == 303

    # 再起動しても .env の値で上書きしない
    again = make_app(tmp_path, admin_username="root", admin_password="first-password")
    with TestClient(again, follow_redirects=False) as c:
        assert post(c, "/login", username="root", password="first-password").status_code == 400
        assert post(c, "/login", username="root", password="changed-password").status_code == 303


def test_initial_admin_is_not_created_when_an_admin_exists(admin, tmp_path, ctx):
    from litevoteboard.models import User

    # alice が管理者になっているデータで、初期管理者の設定を付けて起動し直す
    make_app(ctx.settings.data_dir, admin_username="root", admin_password="some-password")
    with ctx.Session() as s:
        assert s.query(User).filter_by(username="root").first() is None


def test_initial_admin_never_promotes_an_existing_user(tmp_path):
    from litevoteboard.admin_users import SetupError

    with TestClient(make_app(tmp_path), follow_redirects=False) as c:
        post(c, "/register", username="admin", password="stranger-pw")
    with pytest.raises(SetupError):
        make_app(tmp_path, admin_password="admin-password")


def test_initial_admin_rejects_bad_values(tmp_path):
    from litevoteboard.admin_users import SetupError

    with pytest.raises(SetupError):
        make_app(tmp_path / "a", admin_password="short")
    with pytest.raises(SetupError):
        make_app(tmp_path / "b", admin_username="Bad Name!", admin_password="long-enough")


def test_admin_password_is_not_in_settings_repr(tmp_path):
    from litevoteboard.config import Settings

    assert "secret-pw" not in repr(Settings(admin_password="secret-pw", secret_key="k" * 40))
