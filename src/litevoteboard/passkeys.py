"""パスキー (WebAuthn) の登録とログイン。

署名や証明書の検証は自前で書かず、Yubico の fido2 ライブラリに任せている。
ここでやるのは「どのサイトのパスキーか」の決定と、DBとの出し入れだけ。
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Mapping
from urllib.parse import urlsplit

from fido2.server import Fido2Server
from fido2.webauthn import (
    AttestedCredentialData,
    AuthenticationResponse,
    PublicKeyCredentialRpEntity,
    PublicKeyCredentialUserEntity,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .core import AppContext
from .hooks import Invalid
from .models import Passkey, User, utcnow
from .services import Identity, NotFound, new_user, normalize_username

log = logging.getLogger("litevoteboard.passkeys")

MAX_PASSKEYS = 10


def site_origin(configured: str, scheme: str, host: str | None) -> str | None:
    """パスキーを結び付けるサイトのオリジン。使えない環境では None。

    パスキーはオリジンに紐付くので、本番では LVB_ORIGIN の明示を必須にしている
    (リクエストの Host ヘッダーは送信側が自由に書けるため、信用しない)。
    開発用に http://localhost だけは設定なしで使える。IPアドレスは WebAuthn の仕様上使えない。
    """
    if configured:
        return configured
    if host and urlsplit(f"//{host}").hostname == "localhost":
        return f"{scheme}://{host}"
    return None


def make_server(site_name: str, origin: str) -> Fido2Server:
    rp_id = urlsplit(origin).hostname or ""
    return Fido2Server(
        PublicKeyCredentialRpEntity(id=rp_id, name=site_name),
        verify_origin=lambda candidate: candidate == origin,
    )


def user_handle(user: User) -> bytes:
    # 古いアカウントはユーザー番号を使っていた。登録済みのパスキーが使えるよう、そのまま残す
    return (user.webauthn_handle or str(user.id)).encode("ascii")


def _hash(credential_id: bytes) -> str:
    return hashlib.sha256(credential_id).hexdigest()


def _user_entity(handle: bytes, username: str) -> PublicKeyCredentialUserEntity:
    return PublicKeyCredentialUserEntity(id=handle, name=username, display_name=username)


def _creation_options(server: Fido2Server, user, existing=()):  # noqa: ANN001, ANN202
    options, state = server.register_begin(
        user,
        credentials=list(existing),  # 同じ端末の二重登録を防ぐ
        # ユーザー名を入力せずにログインできるよう、端末側に保存させる
        resident_key_requirement=ResidentKeyRequirement.REQUIRED,
        user_verification=UserVerificationRequirement.PREFERRED,
    )
    return dict(options), state


def _verify_creation(server: Fido2Server, state: Any, response: Any):  # noqa: ANN202
    try:
        auth_data = server.register_complete(state, response)
        credential = auth_data.credential_data
        assert credential is not None  # noqa: S101
        return credential, auth_data.counter
    except Exception as exc:  # 壊れた入力はライブラリ内で様々な例外になる
        log.info("passkey registration rejected: %s", exc)
        raise Invalid("passkey.failed") from None


def _new_passkey(user_id: int | None, credential, counter: int, name: str) -> Passkey:  # noqa: ANN001
    passkey = Passkey(
        credential_hash=_hash(credential.credential_id),
        credential_data=bytes(credential),
        sign_count=counter,
        name=" ".join(name.split())[:50],
    )
    if user_id is not None:
        passkey.user_id = user_id
    return passkey


def list_for_user(ctx: AppContext, user_id: int) -> list[Passkey]:
    with ctx.Session() as s:
        return list(s.scalars(select(Passkey).where(Passkey.user_id == user_id).order_by(Passkey.id)))


# --- 登録済みのアカウントに追加 -------------------------------------------


def begin_registration(
    ctx: AppContext, server: Fido2Server, user_id: int
) -> tuple[Mapping[str, Any], Any]:
    with ctx.Session() as s:
        user = s.get(User, user_id)
        if user is None or not user.is_active:
            raise Invalid("invalid.account")
        existing = [
            AttestedCredentialData(p.credential_data)
            for p in s.scalars(select(Passkey).where(Passkey.user_id == user_id))
        ]
    if len(existing) >= MAX_PASSKEYS:
        raise Invalid("passkey.too_many", max=MAX_PASSKEYS)
    return _creation_options(server, _user_entity(user_handle(user), user.username), existing)


def finish_registration(
    ctx: AppContext,
    server: Fido2Server,
    user_id: int,
    state: Any,
    response: Any,
    name: str,
    default_name: str,
) -> None:
    credential, counter = _verify_creation(server, state, response)
    try:
        with ctx.Session.begin() as s:
            user = s.get(User, user_id)
            if user is None or not user.is_active:
                raise Invalid("invalid.account")
            s.add(_new_passkey(user_id, credential, counter, name or default_name))
    except IntegrityError:
        raise Invalid("passkey.exists") from None
    ctx.hooks.emit("passkey_registered", user_id=user_id, ctx=ctx)


def remove(s: Session, user: User, passkey_id: int) -> None:
    """パスキーを1つ消す。ログイン手段が無くなる削除は拒否する。"""
    passkey = s.get(Passkey, passkey_id)
    if passkey is None or passkey.user_id != user.id:  # 他人のものは消せない
        raise NotFound()
    count = s.scalar(select(func.count()).select_from(Passkey).where(Passkey.user_id == user.id))
    if not user.has_password and count <= 1:
        raise Invalid("passkey.last")
    s.delete(passkey)


def delete(ctx: AppContext, user_id: int, passkey_id: int) -> None:
    with ctx.Session.begin() as s:
        user = s.get(User, user_id)
        if user is None:
            raise NotFound()
        remove(s, user, passkey_id)


# --- パスキーで新規登録 ---------------------------------------------------


def begin_signup(
    ctx: AppContext, server: Fido2Server, username: str
) -> tuple[Mapping[str, Any], Any, str, str]:
    """パスワードを使わない新規登録の1往復目。アカウントはまだ作らない。

    戻り値: (ブラウザに渡すオプション, 検証用の状態, 正規化したユーザー名, 利用者ID)
    """
    username = normalize_username(username)
    with ctx.Session() as s:
        if s.scalar(select(User.id).where(User.username == username)) is not None:
            raise Invalid("invalid.username_taken")  # 端末で操作させる前に知らせる
    handle = new_user(ctx, username, None).webauthn_handle
    options, state = _creation_options(server, _user_entity(handle.encode("ascii"), username))
    return options, state, username, handle


def finish_signup(
    ctx: AppContext,
    server: Fido2Server,
    state: Any,
    username: str,
    handle: str,
    response: Any,
    lang: str | None,
    passkey_name: str,
) -> Identity:
    """2往復目。パスキーを検証してから、アカウントとパスキーを同時に作る。"""
    credential, counter = _verify_creation(server, state, response)
    user = new_user(ctx, username, None, lang, handle)
    try:
        with ctx.Session.begin() as s:
            s.add(user)
            s.flush()
            s.add(_new_passkey(user.id, credential, counter, passkey_name))
    except IntegrityError:
        # 端末で操作している間に、同じ名前が先に登録された
        raise Invalid("invalid.username_taken") from None
    ctx.hooks.emit("user_registered", user_id=user.id, username=user.username, ctx=ctx)
    ctx.hooks.emit("passkey_registered", user_id=user.id, ctx=ctx)
    return Identity.of(user)


# --- ログイン -------------------------------------------------------------


def begin_login(server: Fido2Server) -> tuple[Mapping[str, Any], Any]:
    # 認証情報を指定しない = 端末に保存されたパスキーから利用者が選ぶ(ユーザー名の入力なし)
    options, state = server.authenticate_begin(
        user_verification=UserVerificationRequirement.PREFERRED
    )
    return dict(options), state


def finish_login(ctx: AppContext, server: Fido2Server, state: Any, response: Any) -> Identity:
    try:
        parsed = AuthenticationResponse.from_dict(response)
        credential_hash = _hash(parsed.raw_id)
        with ctx.Session.begin() as s:
            passkey = s.scalar(select(Passkey).where(Passkey.credential_hash == credential_hash))
            if passkey is None:
                raise ValueError("unknown credential")
            user = s.get(User, passkey.user_id)
            if user is None or not user.is_active:
                raise ValueError("inactive user")

            # ここで署名・チャレンジ・オリジンが検証される
            server.authenticate_complete(
                state, [AttestedCredentialData(passkey.credential_data)], parsed
            )

            handle = parsed.response.user_handle
            if handle and bytes(handle) != user_handle(user):
                raise ValueError("user handle mismatch")

            # 署名カウンターが巻き戻っていたら、鍵が複製された疑いがある。
            # (同期されるパスキーは常に 0 を返すので、その場合は検査しない)
            counter = parsed.response.authenticator_data.counter
            if (counter or passkey.sign_count) and counter <= passkey.sign_count:
                raise ValueError("signature counter did not increase")
            passkey.sign_count = counter
            passkey.last_used_at = utcnow()
            return Identity.of(user)
    except Exception as exc:
        # 失敗の理由(未登録・署名不正など)は利用者に区別して見せない
        log.info("passkey login rejected: %s", exc)
        raise Invalid("passkey.failed") from None
