"""パスキーのテスト。ブラウザと認証器の役は、下の FakeAuthenticator がソフトウェアで演じる。"""

import hashlib
import os

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fido2.cose import ES256
from fido2.utils import websafe_decode, websafe_encode
from fido2.webauthn import (
    Aaguid,
    AttestationObject,
    AttestedCredentialData,
    AuthenticatorData,
    CollectedClientData,
)
from starlette.testclient import TestClient

from conftest import make_app, post

ORIGIN = "https://vote.example.test"
UP, UV, AT = (
    AuthenticatorData.FLAG.UP,
    AuthenticatorData.FLAG.UV,
    AuthenticatorData.FLAG.AT,
)


class FakeAuthenticator:
    def __init__(self, origin=ORIGIN, rp_id="vote.example.test", counter=0):
        self.origin, self.rp_id, self.counter = origin, rp_id, counter
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = os.urandom(32)
        self.user_handle = b"1"  # 登録時にサーバーから渡された値で上書きされる

    def _rp_hash(self):
        return hashlib.sha256(self.rp_id.encode()).digest()

    def _base(self, client_data):
        return {
            "id": websafe_encode(self.credential_id),
            "rawId": websafe_encode(self.credential_id),
            "type": "public-key",
            "clientExtensionResults": {},
            "response": {"clientDataJSON": websafe_encode(client_data)},
        }

    def create(self, options):
        pk = options["publicKey"]
        self.user_handle = websafe_decode(pk["user"]["id"])
        client_data = CollectedClientData.create(
            CollectedClientData.TYPE.CREATE, websafe_decode(pk["challenge"]), self.origin
        )
        credential = AttestedCredentialData.create(
            Aaguid.NONE, self.credential_id, ES256.from_cryptography_key(self.key.public_key())
        )
        auth_data = AuthenticatorData.create(self._rp_hash(), UP | UV | AT, self.counter, credential)
        out = self._base(client_data)
        out["response"]["attestationObject"] = websafe_encode(
            AttestationObject.create("none", auth_data, {})
        )
        return out

    def get(self, options, counter=None):
        pk = options["publicKey"]
        if counter is not None:
            self.counter = counter
        client_data = CollectedClientData.create(
            CollectedClientData.TYPE.GET, websafe_decode(pk["challenge"]), self.origin
        )
        auth_data = AuthenticatorData.create(self._rp_hash(), UP | UV, self.counter)
        signature = self.key.sign(auth_data + client_data.hash, ec.ECDSA(hashes.SHA256()))
        out = self._base(client_data)
        out["response"].update(
            authenticatorData=websafe_encode(auth_data),
            signature=websafe_encode(signature),
            userHandle=websafe_encode(self.user_handle),
        )
        return out


@pytest.fixture
def app(tmp_path):
    return make_app(tmp_path, origin=ORIGIN)


def add_passkey(client, authenticator, name="my phone"):
    options = client.post("/passkey/register/options", json={}).json()
    return client.post(
        "/passkey/register/verify", json={"credential": authenticator.create(options), "name": name}
    )


def passkey_login(client, authenticator, **kwargs):
    options = client.post("/passkey/login/options", json={}).json()
    return client.post(
        "/passkey/login/verify", json={"credential": authenticator.get(options, **kwargs), "next": "/p/1/"}
    )


def fresh(app):
    return TestClient(app, follow_redirects=False)


def test_register_then_login_with_passkey(app, alice):
    authenticator = FakeAuthenticator()
    options = alice.post("/passkey/register/options", json={}).json()["publicKey"]
    assert options["rp"]["id"] == "vote.example.test"
    assert options["user"]["name"] == "alice"
    assert options["authenticatorSelection"]["residentKey"] == "required"

    assert add_passkey(alice, authenticator).json() == {"ok": True}
    assert "my phone" in alice.get("/account").text

    with fresh(app) as other:
        assert other.get("/api/me").json()["user"] is None
        res = passkey_login(other, authenticator)
        assert res.status_code == 200 and res.json() == {"next": "/p/1/"}
        assert other.get("/api/me").json()["user"] == "alice"
        assert "lvb_auth=1" in "; ".join(res.headers.get_list("set-cookie"))


def test_same_passkey_cannot_be_registered_twice(alice):
    authenticator = FakeAuthenticator()
    assert add_passkey(alice, authenticator).status_code == 200
    options = alice.post("/passkey/register/options", json={}).json()["publicKey"]
    assert len(options["excludeCredentials"]) == 1  # ブラウザ側でも弾ける
    res = add_passkey(alice, authenticator)
    assert res.status_code == 400 and "既に登録" in res.json()["error"]


def test_registration_requires_login(client):
    assert client.post("/passkey/register/options", json={}).status_code == 403
    assert client.post("/passkey/register/verify", json={}).status_code == 403


def test_wrong_origin_is_rejected(app, alice):
    # フィッシングサイトで作られた応答は、オリジンが違うので通らない
    assert add_passkey(alice, FakeAuthenticator(origin="https://evil.example")).status_code == 400

    authenticator = FakeAuthenticator()
    add_passkey(alice, authenticator)
    authenticator.origin = "https://evil.example"
    with fresh(app) as other:
        assert passkey_login(other, authenticator).status_code == 400
        assert other.get("/api/me").json()["user"] is None


def test_wrong_rp_id_is_rejected(alice):
    assert add_passkey(alice, FakeAuthenticator(rp_id="other.example")).status_code == 400


def test_challenge_is_single_use(app, alice):
    authenticator = FakeAuthenticator()
    add_passkey(alice, authenticator)
    with fresh(app) as other:
        options = other.post("/passkey/login/options", json={}).json()
        body = {"credential": authenticator.get(options)}
        assert other.post("/passkey/login/verify", json=body).status_code == 200
    with fresh(app) as replay:  # 盗み見た応答を別のセッションで再送しても通らない
        replay.post("/passkey/login/options", json={})
        assert replay.post("/passkey/login/verify", json=body).status_code == 400
        assert replay.post("/passkey/login/verify", json=body).status_code == 400


def test_bad_signature_and_unknown_credential(app, alice):
    authenticator = FakeAuthenticator()
    add_passkey(alice, authenticator)
    with fresh(app) as other:
        authenticator.key = ec.generate_private_key(ec.SECP256R1())  # 別の鍵で署名
        assert passkey_login(other, authenticator).status_code == 400
        assert passkey_login(other, FakeAuthenticator()).status_code == 400
        for junk in (None, "x", [], {}, {"id": "a", "rawId": "!!", "response": {}}):
            other.post("/passkey/login/options", json={})
            res = other.post("/passkey/login/verify", json={"credential": junk})
            assert res.status_code == 400, junk
        assert other.get("/api/me").json()["user"] is None


def test_signature_counter_rollback_is_rejected(app, alice):
    authenticator = FakeAuthenticator(counter=5)
    add_passkey(alice, authenticator)
    with fresh(app) as other:
        assert passkey_login(other, authenticator, counter=6).status_code == 200
        assert passkey_login(other, authenticator, counter=6).status_code == 400  # 増えていない
        assert passkey_login(other, authenticator, counter=7).status_code == 200


def test_synced_passkeys_with_zero_counter_keep_working(app, alice):
    authenticator = FakeAuthenticator(counter=0)
    add_passkey(alice, authenticator)
    with fresh(app) as other:
        assert passkey_login(other, authenticator).status_code == 200
        assert passkey_login(other, authenticator).status_code == 200


def test_delete_passkey(app, alice):
    authenticator = FakeAuthenticator()
    add_passkey(alice, authenticator)

    with fresh(app) as bob:  # 他人のパスキーは消せない
        post(bob, "/register", username="bob", password="password1")
        assert post(bob, "/passkey/delete", id="1").status_code == 404

    assert post(alice, "/passkey/delete", id="1").status_code == 303
    assert "my phone" not in alice.get("/account").text
    with fresh(app) as other:
        assert passkey_login(other, authenticator).status_code == 400


def test_cross_origin_requests_are_rejected(alice):
    res = alice.post("/passkey/login/options", json={}, headers={"Sec-Fetch-Site": "cross-site"})
    assert res.status_code == 403
    assert alice.post("/passkey/login/options", data={"a": "b"}).status_code == 415


def test_passkeys_need_a_configured_origin(tmp_path):
    app = make_app(tmp_path)  # LVB_ORIGIN なし
    with TestClient(app, follow_redirects=False) as c:  # http://testserver
        assert "passkey.js" not in c.get("/login").text
        assert c.post("/passkey/login/options", json={}).status_code == 404
    with TestClient(app, base_url="http://localhost:8000", follow_redirects=False) as c:
        assert "passkey.js" in c.get("/login").text
        options = c.post("/passkey/login/options", json={}).json()
        assert options["publicKey"]["rpId"] == "localhost"
    with TestClient(app, base_url="http://127.0.0.1:8000", follow_redirects=False) as c:
        assert "passkey.js" not in c.get("/login").text  # IPアドレスでは使えない


def test_origin_setting_is_validated(tmp_path):
    for bad in ("http://example.com", "https://example.com/app", "example.com"):
        with pytest.raises(RuntimeError):
            make_app(tmp_path, origin=bad)
    assert make_app(tmp_path, origin="https://example.com/").state.ctx.settings.origin == "https://example.com"


def test_login_page_shows_passkey_button(client):
    page = client.get("/login").text
    assert "data-passkey-login" in page and "パスキーでログイン" in page
