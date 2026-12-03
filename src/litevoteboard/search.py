"""提案の検索(タイトル・本文・タグ・コメント)。

今は LIKE による部分一致で探す。どのDBでも同じに動き、日本語も分かち書きなしで見つかる。
件数が増えて遅くなったら、この中身だけを全文検索(SQLite の FTS5 trigram、PostgreSQL の pg_trgm など)に
差し替える。呼び出し側 (app.py) は search() の結果だけを使うこと。

検索結果は検索語によって変わるので静的HTMLにはしない。
"""

from __future__ import annotations

import asyncio
from typing import Callable, TypeVar

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import joinedload, selectinload
from starlette.concurrency import run_in_threadpool

from .core import AppContext
from .models import Comment, Proposal, Tag

MAX_QUERY_LENGTH = 100
MAX_TERMS = 5
PAGE_SIZE = 20
# 同時に実行する検索の数と、順番待ちできる数。当たらない語の検索は全件を調べるので重く、
# 制限しないと検索が続いたときに投票などの処理が CPU を待たされる
CONCURRENCY = 2
MAX_WAITING = 20

T = TypeVar("T")


class Busy(Exception):
    """順番待ちがいっぱいで、検索を受け付けられない。"""


class Gate:
    """検索の同時実行を CONCURRENCY 件に絞る。待っている間はスレッドを使わない(イベントループで待つ)ので、
    検索が詰まっても他の処理のスレッドを奪わない。"""

    def __init__(self, concurrency: int = CONCURRENCY, max_waiting: int = MAX_WAITING) -> None:
        self._slots = asyncio.Semaphore(concurrency)
        self._max_waiting = max_waiting
        self.waiting = 0

    async def run(self, fn: Callable[..., T], *args: object) -> T:
        if self.waiting >= self._max_waiting:
            raise Busy
        self.waiting += 1
        try:
            await self._slots.acquire()
        finally:
            self.waiting -= 1
        try:
            return await run_in_threadpool(fn, *args)
        finally:
            self._slots.release()


def parse_query(text: str) -> list[str]:
    """空白(全角を含む)で区切った検索語。重複は除き、多すぎる分は捨てる。"""
    terms: list[str] = []
    for term in text[:MAX_QUERY_LENGTH].split():
        if term not in terms:
            terms.append(term)
    return terms[:MAX_TERMS]


def _matches(term: str, case_insensitive: bool):  # noqa: ANN202
    """1つの検索語が、タイトル・本文・タグ・表示中のコメントのどれかに含まれる。

    SQLite の LIKE は英字の大文字・小文字を区別しないので、そのまま使う(lower() を挟むと遅くなる)。
    区別するDB (PostgreSQL など) では lower() を付けた比較 (icontains) にする。
    """
    def has(column):  # noqa: ANN001, ANN202
        op = column.icontains if case_insensitive else column.contains
        return op(term, autoescape=True)

    # autoescape: 検索語の % や _ をワイルドカードとして扱わない
    in_comments = exists().where(
        Comment.proposal_id == Proposal.id,
        Comment.hidden.is_(False),
        has(Comment.body),
    )
    return or_(
        has(Proposal.title),
        has(Proposal.body),
        Proposal.tags.any(has(Tag.name)),
        in_comments,
    )


def search(
    ctx: AppContext, text: str, page: int = 1, sort: str = "popular"
) -> tuple[list[Proposal], bool]:
    """すべての検索語を含む提案(並び順は一覧と同じ選択肢)と、次のページがあるかどうか。

    対応中・完了のどちらの提案も対象にする(結果には状態の札が付く)。
    """
    from .pages import LIST_SORTS  # pages は描画まわりを読み込むので、使うときに読む
    terms = parse_query(text)
    if not terms:
        return [], False
    case_insensitive = ctx.engine.dialect.name != "sqlite"
    with ctx.Session() as s:
        rows = list(
            s.scalars(
                select(Proposal)
                .where(Proposal.hidden.is_(False), and_(*(_matches(t, case_insensitive) for t in terms)))
                .options(
                    joinedload(Proposal.author),
                    joinedload(Proposal.category),
                    selectinload(Proposal.tags),
                )
                .order_by(*LIST_SORTS.get(sort, LIST_SORTS["popular"]))
                .limit(PAGE_SIZE + 1)
                .offset((page - 1) * PAGE_SIZE)
            )
        )
    return rows[:PAGE_SIZE], len(rows) > PAGE_SIZE
