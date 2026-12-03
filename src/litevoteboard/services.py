"""書き込み系の処理。DB更新 → キャッシュ無効化 → イベント発火、の順で行う。"""

from __future__ import annotations

import re
import secrets
import unicodedata
from dataclasses import dataclass

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from . import media
from .core import AppContext
from .hooks import Invalid
from .models import (
    CLOSED_STATUSES,
    STATUSES,
    Attachment,
    Category,
    Comment,
    Proposal,
    Revision,
    StatusChange,
    Tag,
    User,
    Vote,
    utcnow,
)
from .security import DUMMY_HASH, hash_password, verify_password

USERNAME_RE = re.compile(r"[a-z0-9_]{3,20}")
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,29}")
TAG_RE = re.compile(r"[\w-]{1,30}")  # \w は日本語なども含むが、"/" や "." は含まない
MAX_TAGS = 5


class NotFound(Exception):
    pass


@dataclass(frozen=True)
class Identity:
    id: int
    username: str
    is_admin: bool
    lang: str | None = None
    epoch: int = 0  # ログイン時点の session_epoch。DBの値と違えばセッションは無効

    @classmethod
    def of(cls, user: User) -> "Identity":
        return cls(user.id, user.username, user.is_admin, user.lang, user.session_epoch)


def proposal_url(proposal_id: int) -> str:
    return f"/p/{proposal_id}/"


def invalidate_proposal_pages(ctx: AppContext, proposal_id: int) -> None:
    """提案の詳細ページと、コメントの分割ページ (/p/<id>/c/<n>/) をまとめて無効化する。

    投票は票数しか変わらず、分割ページには票数を載せていないので、詳細ページだけを消せばよい。
    """
    ctx.cache.invalidate(proposal_url(proposal_id))
    ctx.cache.invalidate_tree(f"{proposal_url(proposal_id)}c/")


# --- ユーザー -------------------------------------------------------------


def new_webauthn_handle() -> str:
    return secrets.token_urlsafe(16)  # 個人情報を含まない、推測できない値


def normalize_username(username: str) -> str:
    username = username.strip().lower()
    if not USERNAME_RE.fullmatch(username):
        raise Invalid("invalid.username")
    return username


def check_password(password: str) -> str:
    if not 8 <= len(password) <= 256:
        raise Invalid("invalid.password")
    return password


def new_user(
    ctx: AppContext,
    username: str,
    password: str | None,
    lang: str | None = None,
    handle: str | None = None,
) -> User:
    """User を組み立てる(まだ保存しない)。password=None はパスキーだけで使うアカウント。"""
    return User(
        username=normalize_username(username),
        password_hash=hash_password(check_password(password)) if password is not None else "",
        lang=lang if lang in ctx.i18n.catalogs else None,
        webauthn_handle=handle or new_webauthn_handle(),
    )


def register(
    ctx: AppContext, username: str, password: str, lang: str | None = None
) -> Identity:
    user = new_user(ctx, username, password, lang)
    try:
        with ctx.Session.begin() as s:
            s.add(user)
    except IntegrityError:
        raise Invalid("invalid.username_taken") from None
    ctx.hooks.emit("user_registered", user_id=user.id, username=user.username, ctx=ctx)
    return Identity.of(user)


def set_language(ctx: AppContext, user_id: int, lang: str) -> None:
    """表示言語をアカウントに保存する(別の端末でログインしても引き継がれる)。"""
    if lang not in ctx.i18n.catalogs:
        raise Invalid("invalid.language")
    with ctx.Session.begin() as s:
        _active_user(s, user_id).lang = lang


def authenticate(ctx: AppContext, username: str, password: str) -> Identity | None:
    with ctx.Session() as s:
        user = s.scalar(select(User).where(User.username == username.strip().lower()))
    if len(password) > 256:
        return None
    usable = user is not None and user.has_password
    # 存在しない・パスワード未設定のユーザーでも、同じ時間をかけてから失敗させる
    ok = verify_password(password, user.password_hash if usable else DUMMY_HASH)
    if not (usable and ok and user.is_active):
        return None
    return Identity.of(user)


def session_user(ctx: AppContext, user_id: int, epoch: int) -> Identity | None:
    """セッションに入っている利用者が、今もログインしていてよいかを確かめる。"""
    with ctx.Session() as s:
        user = s.get(User, user_id)
        if user is None or not user.is_active or user.session_epoch != epoch:
            return None
        return Identity.of(user)


def change_own_password(ctx: AppContext, user_id: int, current: str, new: str) -> Identity:
    """自分のパスワードを設定・変更する。他の端末のセッションは無効になる。"""
    check_password(new)
    with ctx.Session.begin() as s:
        user = _active_user(s, user_id)
        if user.has_password and not verify_password(current[:256], user.password_hash):
            raise Invalid("invalid.current_password")
        user.password_hash = hash_password(new)
        user.session_epoch += 1
        return Identity.of(user)


def _active_user(s: Session, user_id: int) -> User:
    user = s.get(User, user_id)
    if user is None or not user.is_active:
        raise Invalid("invalid.account")
    return user


def _admin(s: Session, user_id: int) -> User:
    user = _active_user(s, user_id)
    if not user.is_admin:
        raise NotFound()
    return user


# --- 提案 -----------------------------------------------------------------


def parse_tags(raw: str) -> list[str]:
    tags: list[str] = []
    for part in re.split(r"[,\s、]+", unicodedata.normalize("NFKC", raw)):
        name = part.lstrip("#").lower()
        if not name:
            continue
        if not TAG_RE.fullmatch(name):
            raise Invalid("invalid.tag_chars", name=name)
        if name not in tags:
            tags.append(name)
    if len(tags) > MAX_TAGS:
        raise Invalid("invalid.too_many_tags", max=MAX_TAGS)
    return tags


def _proposal_input(
    ctx: AppContext, user_id: int, title: str, body: str, tags_raw: str, **extra
) -> dict:
    """提案の入力を検査・整形する(新規投稿と編集で共通)。プラグインの proposal_input も通す。"""
    data = {
        "title": " ".join(title.split()),
        "body": body.replace("\r\n", "\n").strip(),
        "tags": parse_tags(tags_raw),
    }
    if not 3 <= len(data["title"]) <= 120:
        raise Invalid("invalid.title")
    if not 1 <= len(data["body"]) <= 10_000:
        raise Invalid("invalid.body")
    return ctx.hooks.apply("proposal_input", data, user_id=user_id, **extra)


def _comment_input(ctx: AppContext, user_id: int, proposal_id: int, body: str, **extra) -> str:
    body = body.replace("\r\n", "\n").strip()
    if not 1 <= len(body) <= 5_000:
        raise Invalid("invalid.comment")
    return ctx.hooks.apply(
        "comment_input", body, user_id=user_id, proposal_id=proposal_id, **extra
    )


def _tags(s: Session, names: list[str]) -> list[Tag]:
    tags = []
    for name in names:
        tag = s.scalar(select(Tag).where(Tag.name == name))
        if tag is None:
            tag = Tag(name=name)
            s.add(tag)
        tags.append(tag)
    return tags


def _check_category(s: Session, category_id: int | None) -> int | None:
    """提案のカテゴリ。指定が無ければ既定のカテゴリにする(カテゴリなしの提案は作らない)。"""
    if category_id is None:
        return default_category_id(s)
    if s.get(Category, category_id) is None:
        raise Invalid("invalid.category")
    return category_id


def create_proposal(
    ctx: AppContext,
    user_id: int,
    title: str,
    body: str,
    category_id: int | None,
    tags_raw: str,
    attachments: str = "",
) -> int:
    """attachments は添付欄のトークン(カンマ区切り)。本文に挿入せず、本文の下に一覧で出す。"""
    data = _proposal_input(ctx, user_id, title, body, tags_raw)
    tokens = media.parse_tokens(attachments)
    media.check_count(data["body"], tokens)

    try:
        with ctx.Session.begin() as s:
            _active_user(s, user_id)
            category_id = _check_category(s, category_id)
            proposal = Proposal(
                title=data["title"],
                body=data["body"],
                author_id=user_id,
                category_id=category_id,
                tags=_tags(s, data["tags"]),
            )
            s.add(proposal)
            s.flush()
            media.link(s, user_id, data["body"], proposal_id=proposal.id, extra=tokens)
    except IntegrityError:  # 同名タグが同時に作られた
        raise Invalid("invalid.save_failed") from None

    ctx.cache.mark_lists_dirty()
    ctx.hooks.emit("proposal_created", proposal_id=proposal.id, user_id=user_id, ctx=ctx)
    return proposal.id


def _visible_proposal(s: Session, proposal_id: int) -> Proposal:
    proposal = s.get(Proposal, proposal_id)
    if proposal is None or proposal.hidden:
        raise NotFound()
    return proposal


def cast_vote(ctx: AppContext, user_id: int, proposal_id: int, value: int) -> None:
    """+1 / -1 を投票する。同じ票をもう一度入れると取り消し、逆の票なら入れ替え。"""
    if value not in (1, -1):
        raise Invalid("invalid.vote")
    try:
        with ctx.Session.begin() as s:
            _active_user(s, user_id)
            proposal = _visible_proposal(s, proposal_id)
            if proposal.status in CLOSED_STATUSES:
                raise Invalid("vote.closed")  # 対応済み・見送りの提案は投票を締め切る
            vote = s.scalar(
                select(Vote).where(Vote.proposal_id == proposal_id, Vote.user_id == user_id)
            )
            up = down = 0
            if vote is None:
                s.add(Vote(proposal_id=proposal_id, user_id=user_id, value=value))
                up, down = (1, 0) if value == 1 else (0, 1)
            elif vote.value == value:
                s.delete(vote)
                up, down = (-1, 0) if value == 1 else (0, -1)
            else:
                vote.value = value
                up, down = (1, -1) if value == 1 else (-1, 1)
            # 読んでから書くのではなく SQL 側で加算する(同時投票でも数がずれない)
            s.execute(
                update(Proposal)
                .where(Proposal.id == proposal_id)
                .values(
                    upvotes=Proposal.upvotes + up,
                    downvotes=Proposal.downvotes + down,
                    score=Proposal.score + up - down,
                )
            )
    except IntegrityError:
        return  # 同じ人の投票が同時に届いた。先に入った方を採用する

    ctx.cache.invalidate(proposal_url(proposal_id))  # 票数は分割ページに載らない
    ctx.cache.mark_lists_dirty()
    ctx.hooks.emit("vote_cast", proposal_id=proposal_id, user_id=user_id, value=value, ctx=ctx)


def get_vote(ctx: AppContext, user_id: int, proposal_id: int) -> int:
    with ctx.Session() as s:
        value = s.scalar(
            select(Vote.value).where(Vote.proposal_id == proposal_id, Vote.user_id == user_id)
        )
    return value or 0


def add_comment(
    ctx: AppContext, user_id: int, proposal_id: int, body: str, attachments: str = ""
) -> int:
    body = _comment_input(ctx, user_id, proposal_id, body)
    tokens = media.parse_tokens(attachments)
    media.check_count(body, tokens)

    with ctx.Session.begin() as s:
        _active_user(s, user_id)
        _visible_proposal(s, proposal_id)
        comment = Comment(proposal_id=proposal_id, author_id=user_id, body=body)
        s.add(comment)
        s.flush()
        media.link(s, user_id, body, comment_id=comment.id, extra=tokens)
        s.execute(
            update(Proposal)
            .where(Proposal.id == proposal_id)
            .values(comment_count=Proposal.comment_count + 1, last_activity_at=utcnow())
        )

    invalidate_proposal_pages(ctx, proposal_id)
    ctx.cache.mark_lists_dirty()
    ctx.hooks.emit(
        "comment_created", comment_id=comment.id, proposal_id=proposal_id, user_id=user_id, ctx=ctx
    )
    return comment.id


# --- 自分の投稿一覧 -------------------------------------------------------
#
# 人によって内容が違うので静的HTMLにはしない(ログイン中の本人だけが見る)。
# 非表示にされた投稿も「非表示」として載せる(リンク先は 404 になるのでリンクは付けない)。

MY_PAGE_SIZE = 20


def my_proposals(ctx: AppContext, user_id: int, page: int = 1) -> tuple[list[Proposal], bool]:
    """自分の提案(新しい順)と、次のページがあるかどうか。"""
    with ctx.Session() as s:
        _active_user(s, user_id)
        rows = list(
            s.scalars(
                select(Proposal)
                .where(Proposal.author_id == user_id)
                .options(joinedload(Proposal.category))
                .order_by(Proposal.id.desc())
                .limit(MY_PAGE_SIZE + 1)
                .offset((page - 1) * MY_PAGE_SIZE)
            )
        )
    return rows[:MY_PAGE_SIZE], len(rows) > MY_PAGE_SIZE


@dataclass(frozen=True)
class MyComment:
    comment: Comment
    proposal_title: str
    proposal_hidden: bool

    @property
    def visible(self) -> bool:
        return not (self.comment.hidden or self.proposal_hidden)


def my_comments(ctx: AppContext, user_id: int, page: int = 1) -> tuple[list[MyComment], bool]:
    """自分のコメント(新しい順)と、どの提案へのコメントか。"""
    with ctx.Session() as s:
        _active_user(s, user_id)
        rows = s.execute(
            select(Comment, Proposal.title, Proposal.hidden)
            .join(Proposal, Proposal.id == Comment.proposal_id)
            .where(Comment.author_id == user_id)
            .order_by(Comment.id.desc())
            .limit(MY_PAGE_SIZE + 1)
            .offset((page - 1) * MY_PAGE_SIZE)
        ).all()
    items = [MyComment(c, title, hidden) for c, title, hidden in rows]
    return items[:MY_PAGE_SIZE], len(items) > MY_PAGE_SIZE


def my_counts(ctx: AppContext, user_id: int) -> tuple[int, int]:
    with ctx.Session() as s:
        proposals = s.scalar(select(func.count()).select_from(Proposal).where(Proposal.author_id == user_id))
        comments = s.scalar(select(func.count()).select_from(Comment).where(Comment.author_id == user_id))
    return proposals or 0, comments or 0


# --- 編集 -----------------------------------------------------------------
#
# 編集できるのは投稿した本人だけ(管理者でも他人の文章は書き換えない。管理者は非表示にできる)。
# 置き換える前の内容は Revision に残し、ページには「編集済み」と出す。


def _own_proposal(s: Session, user_id: int, proposal_id: int) -> Proposal:
    proposal = _visible_proposal(s, proposal_id)
    if proposal.author_id != user_id:
        raise NotFound()  # 他人の投稿は編集画面があることも見せない
    return proposal


def _own_comment(s: Session, user_id: int, comment_id: int) -> Comment:
    comment = s.get(Comment, comment_id)
    if comment is None or comment.hidden or comment.author_id != user_id:
        raise NotFound()
    _visible_proposal(s, comment.proposal_id)
    return comment


def get_own_proposal(ctx: AppContext, user_id: int, proposal_id: int) -> Proposal:
    """編集画面に出す、自分の提案(タグとカテゴリも読み込んだ状態)。"""
    with ctx.Session() as s:
        _active_user(s, user_id)
        proposal = _own_proposal(s, user_id, proposal_id)
        _ = proposal.tags, proposal.category
        return proposal


def get_own_comment(ctx: AppContext, user_id: int, comment_id: int) -> Comment:
    with ctx.Session() as s:
        _active_user(s, user_id)
        return _own_comment(s, user_id, comment_id)


def listed_attachments(ctx: AppContext, body: str, proposal_id: int | None = None,
                       comment_id: int | None = None) -> list[dict]:
    """編集画面の添付欄に最初から並べるもの(本文に挿入していない添付)。"""
    with ctx.Session() as s:
        if comment_id is not None:
            atts = media.attachments_of(s, comment_ids=[comment_id]).get(comment_id, [])
        else:
            atts = media.attachments_of(s, proposal_id=proposal_id).get(None, [])
    return media.listed(atts, body)


def edit_proposal(
    ctx: AppContext,
    user_id: int,
    proposal_id: int,
    title: str,
    body: str,
    category_id: int | None,
    tags_raw: str,
    attachments: str = "",
) -> bool:
    """自分の提案を書き換える。中身も添付も変わらなければ何もせず False を返す。"""
    data = _proposal_input(ctx, user_id, title, body, tags_raw, proposal_id=proposal_id)
    tokens = media.parse_tokens(attachments)
    media.check_count(data["body"], tokens)
    try:
        with ctx.Session.begin() as s:
            _active_user(s, user_id)
            proposal = _own_proposal(s, user_id, proposal_id)
            category_id = _check_category(s, category_id)
            old_tags = [t.name for t in proposal.tags]
            text_changed = not (
                proposal.title == data["title"]
                and proposal.body == data["body"]
                and proposal.category_id == category_id
                and old_tags == sorted(data["tags"])
            )
            files_changed = _linked_tokens(s, proposal_id=proposal.id) != (
                media.body_tokens(data["body"]) | set(tokens)
            )
            if not (text_changed or files_changed):
                return False
            if text_changed:
                s.add(
                    Revision(
                        proposal_id=proposal.id,
                        title=proposal.title,
                        body=proposal.body,
                        tags=",".join(old_tags),
                        category=proposal.category.name if proposal.category else None,
                        written_at=proposal.edited_at or proposal.created_at,
                    )
                )
            proposal.title = data["title"]
            proposal.body = data["body"]
            proposal.category_id = category_id
            proposal.tags = _tags(s, data["tags"])
            proposal.edited_at = utcnow()
            proposal.last_activity_at = proposal.edited_at
            media.relink(s, user_id, data["body"], proposal_id=proposal.id, extra=tokens)
    except IntegrityError:  # 同名タグが同時に作られた
        raise Invalid("invalid.save_failed") from None

    invalidate_proposal_pages(ctx, proposal_id)
    ctx.cache.mark_lists_dirty()  # タイトル・タグ・カテゴリは一覧にも出る
    ctx.hooks.emit("proposal_edited", proposal_id=proposal_id, user_id=user_id, ctx=ctx)
    return True


def _linked_tokens(s: Session, proposal_id: int | None = None,
                   comment_id: int | None = None) -> set[str]:
    if comment_id is not None:
        cond = Attachment.comment_id == comment_id
    else:
        cond = (Attachment.proposal_id == proposal_id) & Attachment.comment_id.is_(None)
    return set(s.scalars(select(Attachment.token).where(cond)))


def edit_comment(
    ctx: AppContext, user_id: int, comment_id: int, body: str, attachments: str = ""
) -> int:
    """自分のコメントを書き換える。戻り値は提案のID(戻り先に使う)。"""
    with ctx.Session() as s:
        _active_user(s, user_id)
        proposal_id = _own_comment(s, user_id, comment_id).proposal_id
    body = _comment_input(ctx, user_id, proposal_id, body, comment_id=comment_id)
    tokens = media.parse_tokens(attachments)
    media.check_count(body, tokens)
    with ctx.Session.begin() as s:
        comment = _own_comment(s, user_id, comment_id)
        text_changed = comment.body != body
        files_changed = _linked_tokens(s, comment_id=comment.id) != (
            media.body_tokens(body) | set(tokens)
        )
        if not (text_changed or files_changed):
            return proposal_id
        if text_changed:
            s.add(
                Revision(
                    proposal_id=proposal_id,
                    comment_id=comment.id,
                    body=comment.body,
                    written_at=comment.edited_at or comment.created_at,
                )
            )
        comment.body = body
        comment.edited_at = utcnow()
        s.get(Proposal, proposal_id).last_activity_at = comment.edited_at
        media.relink(s, user_id, body, comment_id=comment.id, extra=tokens)

    invalidate_proposal_pages(ctx, proposal_id)
    ctx.cache.mark_lists_dirty()  # 「最近の動き」順が変わる
    ctx.hooks.emit(
        "comment_edited", comment_id=comment_id, proposal_id=proposal_id, user_id=user_id, ctx=ctx
    )
    return proposal_id


def own_items(ctx: AppContext, user_id: int, proposal_id: int) -> dict:
    """提案ページのうち、この人が編集できるもの(静的HTMLには出せないので app.js が後から出す)。"""
    with ctx.Session() as s:
        proposal = s.get(Proposal, proposal_id)
        if proposal is None or proposal.hidden:
            return {"proposal": False, "comments": []}
        comments = s.scalars(
            select(Comment.id).where(
                Comment.proposal_id == proposal_id,
                Comment.author_id == user_id,
                Comment.hidden.is_(False),
            )
        )
        return {"proposal": proposal.author_id == user_id, "comments": list(comments)}


def history(ctx: AppContext, admin_id: int, proposal_id: int, comment_id: int | None = None):
    """管理者向けの編集履歴。(現在の投稿, 古い順に並べた Revision の一覧)。"""
    with ctx.Session() as s:
        _admin(s, admin_id)
        if comment_id is None:
            item = s.get(Proposal, proposal_id)
            cond = (Revision.proposal_id == proposal_id) & Revision.comment_id.is_(None)
            if item is not None:
                _ = item.tags, item.category, item.author
        else:
            item = s.get(Comment, comment_id)
            if item is not None and item.proposal_id != proposal_id:
                item = None
            cond = Revision.comment_id == comment_id
            if item is not None:
                _ = item.author
        if item is None:
            raise NotFound()
        revisions = list(s.scalars(select(Revision).where(cond).order_by(Revision.id)))
        return item, revisions


# --- 管理 -----------------------------------------------------------------


def set_hidden(ctx: AppContext, admin_id: int, kind: str, item_id: int, hidden: bool) -> None:
    with ctx.Session.begin() as s:
        _admin(s, admin_id)
        if kind == "proposal":
            proposal = s.get(Proposal, item_id)
            if proposal is None:
                raise NotFound()
            proposal.hidden = hidden
            proposal_id = proposal.id
        elif kind == "comment":
            comment = s.get(Comment, item_id)
            if comment is None:
                raise NotFound()
            if comment.hidden != hidden:
                comment.hidden = hidden
                s.execute(
                    update(Proposal)
                    .where(Proposal.id == comment.proposal_id)
                    .values(comment_count=Proposal.comment_count + (-1 if hidden else 1))
                )
            proposal_id = comment.proposal_id
            proposal_hidden = s.get(Proposal, proposal_id).hidden
        else:
            raise Invalid("invalid.target")

    # 添付の画像・ファイルも公開場所から出し入れする(URLを知っていても見られなくする)
    if kind == "proposal":
        media.set_hidden(ctx, hidden, proposal_id=item_id)
    elif hidden or not proposal_hidden:
        # 提案ごと非表示の間は、コメントを再表示してもファイルは出さない(提案の再表示で戻る)
        media.set_hidden(ctx, hidden, comment_id=item_id)
    invalidate_proposal_pages(ctx, proposal_id)
    ctx.cache.purge_lists()  # 非表示はすぐ反映する


STATUS_NOTE_MAX = 1000


def set_status(
    ctx: AppContext, admin_id: int, proposal_id: int, status: str, note: str = ""
) -> None:
    """提案の状態を変える(管理者だけ)。理由 (note) は履歴として詳細ページに出る。"""
    note = note.strip()
    if status not in STATUSES:
        raise Invalid("invalid.status")
    if len(note) > STATUS_NOTE_MAX:
        raise Invalid("status.note_too_long", max=STATUS_NOTE_MAX)
    with ctx.Session.begin() as s:
        _admin(s, admin_id)
        proposal = _visible_proposal(s, proposal_id)
        if proposal.status == status:
            raise Invalid("status.unchanged")
        s.add(
            StatusChange(
                proposal_id=proposal_id,
                user_id=admin_id,
                old_status=proposal.status,
                new_status=status,
                note=note,
            )
        )
        old = proposal.status
        proposal.status = status
        proposal.last_activity_at = utcnow()

    ctx.cache.invalidate(proposal_url(proposal_id))  # 分割ページには状態を載せていない
    ctx.cache.purge_lists()  # 「対応中」と「完了」の一覧を行き来するので、すぐ反映する
    ctx.hooks.emit(
        "status_changed",
        proposal_id=proposal_id,
        user_id=admin_id,
        old_status=old,
        new_status=status,
        ctx=ctx,
    )


def _category_name(name: str) -> str:
    name = " ".join(name.split())
    if not 1 <= len(name) <= 50:
        raise Invalid("invalid.category_name")
    return name


def add_category(ctx: AppContext, admin_id: int | None, slug: str, name: str) -> None:
    """admin_id=None は CLI からの呼び出し(権限チェックなし)。最初のカテゴリは既定になる。"""
    slug, name = slug.strip().lower(), _category_name(name)
    if not SLUG_RE.fullmatch(slug):
        raise Invalid("invalid.slug")
    try:
        with ctx.Session.begin() as s:
            if admin_id is not None:
                _admin(s, admin_id)
            last = s.scalar(select(func.max(Category.position))) or 0
            has_default = s.scalar(select(Category.id).where(Category.is_default.is_(True)))
            s.add(Category(slug=slug, name=name, position=last + 1, is_default=has_default is None))
    except IntegrityError:
        raise Invalid("invalid.slug_taken") from None
    ctx.cache.purge_all()  # カテゴリの一覧はどのページにも出る


def ensure_default_category(ctx: AppContext) -> None:
    """起動時に呼ぶ。カテゴリが1つも無ければ既定の「一般」を作り、既定が無ければ先頭を既定にする。"""
    with ctx.Session.begin() as s:
        categories = list(s.scalars(select(Category).order_by(Category.position, Category.id)))
        if not categories:
            name = ctx.i18n.translate(ctx.i18n.default, "category.default_name")
            s.add(Category(slug="general", name=name, position=1, is_default=True))
        elif not any(c.is_default for c in categories):
            categories[0].is_default = True
        else:
            return
    ctx.cache.purge_all()


def default_category_id(s: Session) -> int | None:
    return s.scalar(select(Category.id).where(Category.is_default.is_(True)))


def update_category(
    ctx: AppContext, admin_id: int, category_id: int, name: str, position: int | None
) -> None:
    """名前と並び順を変える。スラッグ(URL)は変えない(外からのリンクが切れるため)。"""
    name = _category_name(name)
    with ctx.Session.begin() as s:
        _admin(s, admin_id)
        category = s.get(Category, category_id)
        if category is None:
            raise NotFound()
        category.name = name
        if position is not None:
            category.position = position
    ctx.cache.purge_all()  # カテゴリ名は一覧・詳細ページに出る


def set_default_category(ctx: AppContext, admin_id: int, category_id: int) -> None:
    with ctx.Session.begin() as s:
        _admin(s, admin_id)
        if s.get(Category, category_id) is None:
            raise NotFound()
        s.execute(update(Category).values(is_default=Category.id == category_id))
    ctx.cache.purge_all()


def delete_category(ctx: AppContext, admin_id: int, category_id: int) -> int:
    """カテゴリを消す。その提案は既定のカテゴリへ移す(提案は消さない)。移した数を返す。"""
    with ctx.Session.begin() as s:
        _admin(s, admin_id)
        category = s.get(Category, category_id)
        if category is None:
            raise NotFound()
        if category.is_default:
            raise Invalid("invalid.delete_default_category")
        moved = s.execute(
            update(Proposal)
            .where(Proposal.category_id == category_id)
            .values(category_id=default_category_id(s))
        ).rowcount
        s.delete(category)
    ctx.cache.purge_all()
    return moved


def category_rows(ctx: AppContext) -> list[tuple[Category, int]]:
    """管理画面用: カテゴリと、そこにある提案の数。"""
    with ctx.Session() as s:
        count = (
            select(func.count())
            .select_from(Proposal)
            .where(Proposal.category_id == Category.id)
            .scalar_subquery()
        )
        return list(s.execute(select(Category, count).order_by(Category.position, Category.id)).all())


def promote(ctx: AppContext, username: str) -> None:
    with ctx.Session.begin() as s:
        user = s.scalar(select(User).where(User.username == username.strip().lower()))
        if user is None:
            raise NotFound()
        user.is_admin = True
