from __future__ import annotations

from sqlalchemy import Engine, create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from .models import Base


def make_engine(url: str) -> Engine:
    if not url.startswith("sqlite"):
        return create_engine(url, pool_pre_ping=True)

    engine = create_engine(url, connect_args={"timeout": 15})

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record):  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")  # 読み取りが書き込みを待たない
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


def init_db(engine: Engine) -> None:
    Base.metadata.create_all(engine)
    _add_missing_columns(engine)


# 後から既存テーブルに増えた列。古いDBにはこれを ALTER TABLE で足す
_LATER_USER_COLUMNS = {
    "lang": "VARCHAR(16)",  # ユーザーごとの表示言語
    "webauthn_handle": "VARCHAR(64)",  # パスキーに保存する利用者ID
    "session_epoch": "INTEGER NOT NULL DEFAULT 0",  # 全端末ログアウト用
    "deleted_at": "DATETIME",  # アカウント削除
}
_LATER_COLUMNS = {
    "users": _LATER_USER_COLUMNS,
    "proposals": {"edited_at": "DATETIME"},  # 編集
    "comments": {"edited_at": "DATETIME"},
    "categories": {"is_default": "BOOLEAN NOT NULL DEFAULT 0"},  # 既定のカテゴリ
}


def _add_missing_columns(engine: Engine) -> None:
    """create_all は既存テーブルに列を足さないので、後から増えた列だけここで追加する。"""
    inspector = inspect(engine)
    with engine.begin() as conn:
        for table, later in _LATER_COLUMNS.items():
            columns = {c["name"] for c in inspector.get_columns(table)}
            for name, ddl in later.items():
                if name not in columns:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
