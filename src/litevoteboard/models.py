"""DBスキーマ。SQLAlchemy の方言非依存な型だけを使い、他のRDBへ移行しやすくしている。"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    # SQLite はタイムゾーンを保持しないので、UTC の naive datetime に統一する
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(20), unique=True)
    # 空文字 = パスワード未設定(パスキーだけでログインする人)
    password_hash: Mapped[str] = mapped_column(String(200), default="")
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    lang: Mapped[str | None] = mapped_column(String(16), nullable=True)  # None = サイトの既定言語
    # パスキーに保存する利用者ID。None は古いアカウントで、ユーザー番号を使う
    webauthn_handle: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 増やすと、その利用者の既存のセッションがすべて無効になる(全端末ログアウト)
    session_epoch: Mapped[int] = mapped_column(Integer, default=0)
    # 削除済み。行は残し、名前を伏せる(提案やコメントの投稿者として参照されているため)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    @property
    def has_password(self) -> bool:
        return bool(self.password_hash)


class Passkey(Base):
    """WebAuthn の認証情報。秘密鍵は利用者の端末にあり、ここには公開鍵だけを保存する。"""

    __tablename__ = "passkeys"
    __table_args__ = (Index("ix_passkeys_user", "user_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # 認証情報IDは最大1023バイトあり、そのままでは一意索引に向かないのでハッシュで引く
    credential_hash: Mapped[str] = mapped_column(String(64), unique=True)
    credential_data: Mapped[bytes] = mapped_column(LargeBinary)  # ID と公開鍵 (AttestedCredentialData)
    sign_count: Mapped[int] = mapped_column(Integer, default=0)
    name: Mapped[str] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Attachment(Base):
    """アップロードされた画像・動画・ファイル。中身はディスク(<data>/media)に置く。

    投稿されるまでは proposal_id / comment_id が空で、一定時間後に掃除される。
    """

    __tablename__ = "attachments"
    __table_args__ = (
        Index("ix_attachments_owner", "owner_id", "created_at"),
        Index("ix_attachments_proposal", "proposal_id"),
        Index("ix_attachments_comment", "comment_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token: Mapped[str] = mapped_column(String(22), unique=True)  # URLに使う推測できない値
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(1))  # i=画像 v=動画 f=ファイル
    ext: Mapped[str] = mapped_column(String(10))
    filename: Mapped[str] = mapped_column(String(120))  # 無害化した元のファイル名
    size: Mapped[int] = mapped_column(Integer)
    proposal_id: Mapped[int | None] = mapped_column(
        ForeignKey("proposals.id", ondelete="SET NULL"), nullable=True
    )
    comment_id: Mapped[int | None] = mapped_column(
        ForeignKey("comments.id", ondelete="SET NULL"), nullable=True
    )
    hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(30), unique=True)
    name: Mapped[str] = mapped_column(String(50))
    position: Mapped[int] = mapped_column(Integer, default=0)  # 小さいほど前に並ぶ
    # 既定のカテゴリ(常に1つだけ)。提案フォームで最初に選ばれ、削除したカテゴリの提案の移し先になる
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)


class Tag(Base):
    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(30), unique=True)


proposal_tags = Table(
    "proposal_tags",
    Base.metadata,
    Column("proposal_id", ForeignKey("proposals.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True),
    Index("ix_proposal_tags_tag", "tag_id"),
)


class Proposal(Base):
    __tablename__ = "proposals"
    __table_args__ = (
        Index("ix_proposals_score", "score"),
        Index("ix_proposals_created", "created_at"),
        Index("ix_proposals_category", "category_id"),
        Index("ix_proposals_status", "status"),
        Index("ix_proposals_activity", "last_activity_at"),
        Index("ix_proposals_comments", "comment_count"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    body: Mapped[str] = mapped_column(Text)
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"), nullable=True)
    # 集計値は非正規化して持つ(一覧表示のたびに votes を数えない)
    upvotes: Mapped[int] = mapped_column(Integer, default=0)
    downvotes: Mapped[int] = mapped_column(Integer, default=0)
    score: Mapped[int] = mapped_column(Integer, default=0)
    comment_count: Mapped[int] = mapped_column(Integer, default=0)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    edited_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # 最後に編集した日時
    # 対応の状態(STATUSES のどれか)。変えられるのは管理者だけ
    status: Mapped[str] = mapped_column(String(16), default="open")
    # 最後にコメント・編集・状態の変更があった日時(「最近の動き」順に使う。投票では変えない)
    last_activity_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    author: Mapped[User] = relationship()
    category: Mapped[Category | None] = relationship()
    tags: Mapped[list[Tag]] = relationship(secondary=proposal_tags, order_by=Tag.name)


class Vote(Base):
    __tablename__ = "votes"
    __table_args__ = (UniqueConstraint("proposal_id", "user_id", name="uq_vote_once"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    proposal_id: Mapped[int] = mapped_column(ForeignKey("proposals.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    value: Mapped[int] = mapped_column(SmallInteger)  # +1 / -1
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Comment(Base):
    __tablename__ = "comments"
    __table_args__ = (Index("ix_comments_proposal", "proposal_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    proposal_id: Mapped[int] = mapped_column(ForeignKey("proposals.id", ondelete="CASCADE"))
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    body: Mapped[str] = mapped_column(Text)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    edited_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    author: Mapped[User] = relationship()


class Revision(Base):
    """編集で置き換えられる前の内容。投票の後に中身をすり替えていないか、管理者が確かめるために残す。

    proposal_id だけが入っていれば提案の、comment_id も入っていればコメントの履歴。
    """

    __tablename__ = "revisions"
    __table_args__ = (
        Index("ix_revisions_proposal", "proposal_id"),
        Index("ix_revisions_comment", "comment_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    proposal_id: Mapped[int] = mapped_column(ForeignKey("proposals.id", ondelete="CASCADE"))
    comment_id: Mapped[int | None] = mapped_column(
        ForeignKey("comments.id", ondelete="CASCADE"), nullable=True
    )
    title: Mapped[str | None] = mapped_column(String(120), nullable=True)  # コメントは None
    body: Mapped[str] = mapped_column(Text)
    tags: Mapped[str | None] = mapped_column(String(200), nullable=True)  # カンマ区切り
    category: Mapped[str | None] = mapped_column(String(50), nullable=True)  # 当時のカテゴリ名
    # この内容が使われていた期間の始まり(投稿日時か、前回の編集日時)と、置き換えられた日時
    written_at: Mapped[datetime] = mapped_column(DateTime)
    replaced_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# 提案の状態。前の3つが「対応中」、後ろの2つが「完了」(完了した提案は投票を締め切る)
OPEN_STATUSES = ("open", "reviewing", "planned")
CLOSED_STATUSES = ("done", "declined")
STATUSES = OPEN_STATUSES + CLOSED_STATUSES


class StatusChange(Base):
    """提案の状態の変更記録。管理者が付けた理由と一緒に、詳細ページに履歴として出す。"""

    __tablename__ = "status_changes"
    __table_args__ = (Index("ix_status_changes_proposal", "proposal_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    proposal_id: Mapped[int] = mapped_column(ForeignKey("proposals.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    old_status: Mapped[str] = mapped_column(String(16))
    new_status: Mapped[str] = mapped_column(String(16))
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    user: Mapped[User] = relationship()
