"""管理者によるユーザー管理(一覧・追加・変更・削除)。

どの操作も「操作する人が今も有効な管理者か」をDBで確かめてから行う。
管理者が自分自身の権限やアカウントを消して、誰も管理できなくなる事故は防ぐ。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import media, passkeys
from .core import AppContext
from .hooks import Invalid
from .models import Comment, Passkey, Proposal, User, utcnow
from .security import hash_password
from .services import NotFound, check_password, new_user, normalize_username

PAGE_SIZE = 50

log = logging.getLogger("litevoteboard.admin")


class SetupError(Exception):
    """初期管理者の設定が正しくない(起動を止める)。"""


def ensure_initial_admin(ctx: AppContext) -> str | None:
    """LVB_ADMIN_PASSWORD があり、管理者が1人もいなければ初期管理者を作る。作った名前を返す。

    一度作ったら、以後の起動では何もしない。管理画面でパスワードを変えても、
    .env の値で上書きされることはない(名前を変えたり削除したりしても作り直さない)。
    """
    password = ctx.settings.admin_password
    if not password:
        return None
    with ctx.Session() as s:
        if s.scalar(select(func.count()).select_from(User).where(User.is_admin.is_(True))):
            return None
        try:
            username = normalize_username(ctx.settings.admin_username)
            check_password(password)
        except Invalid as exc:
            raise SetupError(
                f"LVB_ADMIN_USERNAME / LVB_ADMIN_PASSWORD が不正です ({exc.key}): "
                "名前は半角英小文字・数字・_ の3〜20文字、パスワードは8文字以上にしてください"
            ) from None
        if s.scalar(select(User.id).where(User.username == username)) is not None:
            # 誰かが先に同じ名前で登録していた。その人を勝手に管理者にはしない
            raise SetupError(
                f"初期管理者 {username} を作れません。同じ名前の一般ユーザーが既にいます。"
                "LVB_ADMIN_USERNAME を別の名前にするか、promote コマンドで管理者を指定してください"
            )
    user = new_user(ctx, username, password)
    user.is_admin = True
    try:
        with ctx.Session.begin() as s:
            s.add(user)
    except IntegrityError:
        return None  # 複数プロセスが同時に起動した。もう一方が作った
    log.warning(
        "初期管理者 %s を作成しました。ログイン後にパスワードを変更し、"
        "LVB_ADMIN_PASSWORD は .env から削除してください",
        username,
    )
    ctx.hooks.emit("user_registered", user_id=user.id, username=user.username, ctx=ctx)
    return username


@dataclass(frozen=True)
class UserRow:
    user: User
    passkey_count: int


def _admin(s: Session, admin_id: int) -> User:
    admin = s.get(User, admin_id)
    if admin is None or not admin.is_active or not admin.is_admin:
        raise NotFound()  # 管理画面の存在自体を見せない
    return admin


def _target(s: Session, user_id: int) -> User:
    user = s.get(User, user_id)
    if user is None:
        raise NotFound()
    return user


def list_users(
    ctx: AppContext, admin_id: int, query: str = "", page: int = 1
) -> tuple[list[UserRow], bool]:
    """ユーザー一覧(新しい順)と、次のページがあるかどうか。"""
    with ctx.Session() as s:
        _admin(s, admin_id)
        count = (
            select(func.count())
            .select_from(Passkey)
            .where(Passkey.user_id == User.id)
            .scalar_subquery()
        )
        stmt = select(User, count).order_by(User.id.desc())
        query = query.strip().lower()[:20]
        if query:
            stmt = stmt.where(User.username.contains(query, autoescape=True))
        rows = s.execute(stmt.limit(PAGE_SIZE + 1).offset((page - 1) * PAGE_SIZE)).all()
        return [UserRow(u, n) for u, n in rows[:PAGE_SIZE]], len(rows) > PAGE_SIZE


def get_user(ctx: AppContext, admin_id: int, user_id: int) -> tuple[User, list[Passkey]]:
    with ctx.Session() as s:
        _admin(s, admin_id)
        user = _target(s, user_id)
        keys = list(s.scalars(select(Passkey).where(Passkey.user_id == user_id).order_by(Passkey.id)))
        return user, keys


def create_user(
    ctx: AppContext, admin_id: int, username: str, password: str, is_admin: bool
) -> int:
    user = new_user(ctx, username, password)
    user.is_admin = is_admin
    try:
        with ctx.Session.begin() as s:
            _admin(s, admin_id)
            s.add(user)
    except IntegrityError:
        raise Invalid("invalid.username_taken") from None
    ctx.hooks.emit("user_registered", user_id=user.id, username=user.username, ctx=ctx)
    return user.id


def update_user(
    ctx: AppContext,
    admin_id: int,
    user_id: int,
    username: str,
    is_admin: bool,
    is_active: bool,
) -> None:
    username = normalize_username(username)
    renamed = False
    try:
        with ctx.Session.begin() as s:
            _admin(s, admin_id)
            user = _target(s, user_id)
            if user.deleted_at is not None:
                raise Invalid("users.deleted_notice")
            if user.id == admin_id and not (is_admin and is_active):
                raise Invalid("users.self")
            renamed = user.username != username
            if user.is_admin != is_admin or user.is_active != is_active:
                user.session_epoch += 1  # 権限が変わったら、今のセッションは捨てさせる
            user.username, user.is_admin, user.is_active = username, is_admin, is_active
    except IntegrityError:
        raise Invalid("invalid.username_taken") from None
    if renamed:
        ctx.cache.purge_all()  # 投稿者名は静的HTMLに焼き込まれている


def set_password(ctx: AppContext, admin_id: int, user_id: int, password: str) -> None:
    """パスワードを再設定する。パスキーを失くした人の復旧にも使う。全端末でログアウトさせる。"""
    check_password(password)
    with ctx.Session.begin() as s:
        _admin(s, admin_id)
        user = _target(s, user_id)
        if user.deleted_at is not None:
            raise Invalid("users.deleted_notice")
        user.password_hash = hash_password(password)
        user.session_epoch += 1


def delete_passkey(ctx: AppContext, admin_id: int, user_id: int, passkey_id: int) -> None:
    with ctx.Session.begin() as s:
        _admin(s, admin_id)
        passkeys.remove(s, _target(s, user_id), passkey_id)


def delete_user(ctx: AppContext, admin_id: int, user_id: int, hide_content: bool) -> None:
    """アカウントを削除する。

    提案・コメント・投票は他の行から参照されているので、行そのものは消さずに
    名前と認証情報を消して「退会したユーザー」にする。ユーザー名は再び使えるようになる。
    """
    with ctx.Session.begin() as s:
        _admin(s, admin_id)
        user = _target(s, user_id)
        if user.id == admin_id:
            raise Invalid("users.self")
        if user.deleted_at is not None:
            raise NotFound()
        # "-" は通常のユーザー名に使えないので、誰の名前とも衝突しない
        user.username = f"deleted-{user.id}"
        user.password_hash = ""
        user.webauthn_handle = None
        user.is_admin = False
        user.is_active = False
        user.lang = None
        user.session_epoch += 1
        user.deleted_at = utcnow()
        for passkey in s.scalars(select(Passkey).where(Passkey.user_id == user.id)):
            s.delete(passkey)

        if hide_content:
            s.execute(update(Proposal).where(Proposal.author_id == user.id).values(hidden=True))
            affected = list(
                s.scalars(
                    select(Comment.proposal_id)
                    .where(Comment.author_id == user.id, Comment.hidden.is_(False))
                    .distinct()
                )
            )
            s.execute(update(Comment).where(Comment.author_id == user.id).values(hidden=True))
            for proposal_id in affected:  # 非表示にしたぶんコメント数を数え直す
                visible = (
                    select(func.count())
                    .select_from(Comment)
                    .where(Comment.proposal_id == proposal_id, Comment.hidden.is_(False))
                    .scalar_subquery()
                )
                s.execute(
                    update(Proposal).where(Proposal.id == proposal_id).values(comment_count=visible)
                )

    if hide_content:
        media.set_hidden(ctx, True, owner_id=user_id)  # アップロードした画像なども公開をやめる
    ctx.cache.purge_all()  # 投稿者名・非表示にした内容は全ページに関わる
    ctx.hooks.emit("user_deleted", user_id=user_id, ctx=ctx)
