"""静的HTMLとして書き出される公開ページの描画。

ここのページは閲覧者によらず同じ内容でなければならない(ログイン状態などは app.js が後から反映する)。
"""

from __future__ import annotations

import itertools
from functools import lru_cache
from urllib.parse import quote

from markupsafe import Markup
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload, selectinload

from . import media, richtext
from .core import AppContext
from .models import (
    CLOSED_STATUSES,
    OPEN_STATUSES,
    STATUSES,
    Category,
    Comment,
    Proposal,
    StatusChange,
    Tag,
    proposal_tags,
)
from .services import SLUG_RE, TAG_RE, proposal_url

MAX_PAGE = 5000

# --- 一覧 -----------------------------------------------------------------
#
# 一覧は「どの提案か (scope: top / category / tag)」「対応中か完了か (state)」「並び順 (sort)」の組み合わせ。
# nginx は URL の ? 以降を見ずに同じファイルを返すので、組み合わせはすべてパスで表す。
#   /                     人気・対応中(既定)
#   /latest/              新着・対応中
#   /c/ui/closed/active/  カテゴリ ui の完了した提案を、最近の動きの順に
# 既定の値 (open / popular) はパスに出さない。

LIST_SCOPES = ("top", "category", "tag")
LIST_STATES = ("open", "closed")
# 並び順。キーは URL に出る名前
LIST_SORTS = {
    "popular": (Proposal.score.desc(), Proposal.id.desc()),
    "latest": (Proposal.id.desc(),),
    "active": (Proposal.last_activity_at.desc(), Proposal.id.desc()),  # 最後にコメント・編集・状態の変更があった順
    "discussed": (Proposal.comment_count.desc(), Proposal.id.desc()),
    # 票が少ない順(まだあまり見られていない提案を探す)。同じ票数なら新しい順
    "few-votes": ((Proposal.upvotes + Proposal.downvotes).asc(), Proposal.id.desc()),
}
# 一覧の見出し(トップのとき)と、並び順の切り替えに出す名前の翻訳キー
_SORT_HEADINGS = {
    "popular": "list.top",
    "latest": "list.latest",
    "active": "list.active",
    "discussed": "list.discussed",
    "few-votes": "list.few_votes",
}


def valid_key(scope: str, key: str | None) -> bool:
    if scope == "category":
        return bool(key and SLUG_RE.fullmatch(key))
    if scope == "tag":
        return bool(key and TAG_RE.fullmatch(key))
    return key is None


def list_base(scope: str, key: str | None, state: str = "open", sort: str = "popular") -> str:
    base = {"top": "/", "category": f"/c/{key}/", "tag": f"/t/{key}/"}[scope]
    if state == "closed":
        base += "closed/"
    if sort != "popular":
        base += f"{sort}/"
    return base


def list_url(
    scope: str, key: str | None, page: int, state: str = "open", sort: str = "popular"
) -> str:
    base = list_base(scope, key, state, sort)
    return base if page <= 1 else f"{base}page/{page}/"


def all_list_variants() -> list[tuple[str, str]]:
    """(state, sort) のすべての組み合わせ。"""
    return [(state, sort) for state in LIST_STATES for sort in LIST_SORTS]


def _href(url: str) -> str:
    return quote(url, safe="/")


def submit_url_for(slug: str) -> str:
    """そのカテゴリを選んだ状態の提案フォーム。"""
    return f"/submit?category={quote(slug)}"


def _categories(s) -> list[Category]:  # noqa: ANN001
    return list(s.scalars(select(Category).order_by(Category.position, Category.name)))


def render_list(
    ctx: AppContext,
    lang: str,
    scope: str,
    key: str | None,
    page: int,
    state: str = "open",
    sort: str = "popular",
) -> str | None:
    if state not in LIST_STATES or sort not in LIST_SORTS:
        return None
    t = ctx.i18n.translator(lang)
    size = ctx.settings.page_size
    statuses = OPEN_STATUSES if state == "open" else CLOSED_STATUSES
    with ctx.Session() as s:
        query = (
            select(Proposal)
            .where(Proposal.hidden.is_(False), Proposal.status.in_(statuses))
            .options(
                joinedload(Proposal.author),
                joinedload(Proposal.category),
                selectinload(Proposal.tags),
            )
            .order_by(*LIST_SORTS[sort])
        )
        submit_url = None
        if scope == "top":
            heading = t("list.closed") if state == "closed" else t(_SORT_HEADINGS[sort])
        elif scope == "category":
            category = s.scalar(select(Category).where(Category.slug == key))
            if category is None:
                return None
            heading = t("list.category", name=category.name)
            submit_url = submit_url_for(category.slug)
            query = query.where(Proposal.category_id == category.id)
        elif scope == "tag":
            tag = s.scalar(select(Tag).where(Tag.name == key))
            if tag is None:
                return None
            heading = t("list.tag", name=tag.name)
            query = query.where(Proposal.tags.any(Tag.id == tag.id))
        else:
            return None

        # 1件多く取って「次のページ」の有無を知る(COUNT を発行しない)
        rows = list(s.scalars(query.limit(size + 1).offset((page - 1) * size)))
        if page > 1 and not rows:
            return None
        has_next = len(rows) > size

        def link(state: str = state, sort: str = sort, scope: str = scope, key: str | None = key) -> str:
            return _href(list_base(scope, key, state, sort))

        return ctx.render(
            "list.html",
            lang,
            heading=heading,
            kind=scope,
            key=key,
            state=state,
            sort=sort,
            submit_url=submit_url,
            proposals=rows[:size],
            categories=_categories(s),
            # 並び順・状態・カテゴリを切り替えるリンク(他の条件はそのまま保つ)
            sort_links=[(name, t(f"sort.{name}"), link(sort=name)) for name in LIST_SORTS],
            state_links=[(name, t(f"list.state.{name}"), link(state=name)) for name in LIST_STATES],
            all_link=link(scope="top", key=None),
            category_link=lambda slug: link(scope="category", key=slug),
            page=page,
            prev_url=_href(list_url(scope, key, page - 1, state, sort)) if page > 1 else None,
            next_url=(
                _href(list_url(scope, key, page + 1, state, sort))
                if has_next and page < MAX_PAGE
                else None
            ),
        )


def render_tags(ctx: AppContext, lang: str) -> str:
    with ctx.Session() as s:
        count = func.count(Proposal.id)
        rows = s.execute(
            select(Tag.name, count)
            .join(proposal_tags, proposal_tags.c.tag_id == Tag.id)
            .join(Proposal, Proposal.id == proposal_tags.c.proposal_id)
            .where(Proposal.hidden.is_(False))
            .group_by(Tag.id, Tag.name)
            .order_by(count.desc(), Tag.name)
            .limit(500)
        ).all()
        return ctx.render("tags.html", lang, tags=rows)


TEXT_CACHE_SIZE = 2000  # 覚えておく本文の数(1件あたり本文の数倍のメモリを使う)


def _render_text(ctx: AppContext, text: str, kind: str) -> Markup:
    return Markup(ctx.hooks.apply("render_body", richtext.render(text), kind=kind))


def render_text(ctx: AppContext, text: str, kind: str) -> Markup:
    """本文・コメントの Markdown をHTMLにする。プラグインは render_body で加工できる。

    同じ本文の変換結果は覚えておいて使い回す。コメントの多い提案は投票のたびに
    ページを作り直すので、毎回すべてのコメントを変換し直すと重いため。
    (render_body フィルターは、同じ入力には同じ結果を返すこと。静的HTMLに焼き込まれる点でも同じ)
    プレビューは入力のたびに中身が変わり、使い回せないので覚えない。
    """
    if kind == "preview":
        return _render_text(ctx, text, kind)
    cached = ctx.text_cache
    if cached is None:

        @lru_cache(maxsize=TEXT_CACHE_SIZE)
        def cached(version: int, kind: str, text: str) -> Markup:  # noqa: ARG001
            return _render_text(ctx, text, kind)

        ctx.text_cache = cached
    # プラグインがフィルターを足したら version が変わり、古い結果は使われなくなる
    return cached(ctx.hooks.version, kind, text)


# --- コメントの分割 -------------------------------------------------------
#
# コメントが多い提案は、詳細ページに「最初の COMMENTS_HEAD 件」と「最新の COMMENTS_TAIL 件」だけを出し、
# 間は古い順に COMMENTS_PER_PAGE 件ずつの固定ページ (/p/<id>/c/<n>/) に分ける。
# ページの区切りは古い順の位置で決まるので、新しいコメントが付いても前のページの中身は変わらない
# (最初の反応と最新の議論が両方見え、ページは静的HTMLとしてキャッシュできる)。

COMMENTS_INLINE_MAX = 50  # これ以下なら全件を詳細ページに出す
COMMENTS_HEAD = 10
COMMENTS_TAIL = 20
COMMENTS_PER_PAGE = 50


def comment_page_url(proposal_id: int, page: int) -> str:
    return f"{proposal_url(proposal_id)}c/{page}/"


def _visible_comments(proposal_id: int):  # noqa: ANN202
    return (Comment.proposal_id == proposal_id) & Comment.hidden.is_(False)


def _comment_count(s, proposal_id: int) -> int:  # noqa: ANN001
    return s.scalar(select(func.count()).select_from(Comment).where(_visible_comments(proposal_id)))


def _comment_rows(ctx: AppContext, s, comments: list[Comment]) -> list[tuple]:  # noqa: ANN001
    """(コメント, 本文のHTML, 本文の下に並べる添付) の一覧。"""
    atts = media.attachments_of(s, comment_ids=[c.id for c in comments])
    return [
        (c, render_text(ctx, c.body, "comment"), media.listed(atts.get(c.id, []), c.body))
        for c in comments
    ]


def _page_range(page: int, total: int) -> tuple[int, int]:
    """そのページに載るコメントが何件目から何件目か(1始まり)。"""
    return (page - 1) * COMMENTS_PER_PAGE + 1, min(page * COMMENTS_PER_PAGE, total)


def render_detail(ctx: AppContext, lang: str, proposal_id: int) -> str | None:
    with ctx.Session() as s:
        proposal = s.scalar(
            select(Proposal)
            .where(Proposal.id == proposal_id, Proposal.hidden.is_(False))
            .options(
                joinedload(Proposal.author),
                joinedload(Proposal.category),
                selectinload(Proposal.tags),
            )
        )
        if proposal is None:
            return None
        total = _comment_count(s, proposal_id)
        query = (
            select(Comment).where(_visible_comments(proposal_id)).options(joinedload(Comment.author))
        )
        omitted_pages = []
        if total <= COMMENTS_INLINE_MAX:
            head, tail = list(s.scalars(query.order_by(Comment.id))), []
        else:
            head = list(s.scalars(query.order_by(Comment.id).limit(COMMENTS_HEAD)))
            tail = list(s.scalars(query.order_by(Comment.id.desc()).limit(COMMENTS_TAIL)))[::-1]
            # 間のコメント(COMMENTS_HEAD 件目の次から、最新 COMMENTS_TAIL 件の手前まで)を含むページ
            first = COMMENTS_HEAD // COMMENTS_PER_PAGE + 1
            last = (total - COMMENTS_TAIL - 1) // COMMENTS_PER_PAGE + 1
            omitted_pages = [
                (comment_page_url(proposal_id, n), *_page_range(n, total))
                for n in range(first, last + 1)
            ]
        status_history = list(
            s.scalars(
                select(StatusChange)
                .where(StatusChange.proposal_id == proposal_id)
                .options(joinedload(StatusChange.user))
                .order_by(StatusChange.id)
            )
        )
        # 本文に挿入していない添付は、本文の下に一覧で出す
        atts = media.attachments_of(s, proposal_id=proposal_id)
        return ctx.render(
            "detail.html",
            lang,
            p=proposal,
            submit_url=submit_url_for(proposal.category.slug) if proposal.category else None,
            body_html=render_text(ctx, proposal.body, "proposal"),
            attachments=media.listed(atts.get(None, []), proposal.body),
            closed=proposal.status in CLOSED_STATUSES,
            statuses=STATUSES,
            status_history=status_history,
            comment_total=total,
            comments_head=_comment_rows(ctx, s, head),
            comments_tail=_comment_rows(ctx, s, tail),
            omitted=total - len(head) - len(tail),
            omitted_pages=omitted_pages,
        )


def render_comments_page(ctx: AppContext, lang: str, proposal_id: int, page: int) -> str | None:
    """コメントの分割ページ(古い順に COMMENTS_PER_PAGE 件ずつ)。分ける必要が無い提案には無い。"""
    with ctx.Session() as s:
        proposal = s.scalar(
            select(Proposal)
            .where(Proposal.id == proposal_id, Proposal.hidden.is_(False))
            .options(joinedload(Proposal.category))
        )
        if proposal is None:
            return None
        total = _comment_count(s, proposal_id)
        last = -(-total // COMMENTS_PER_PAGE)
        if total <= COMMENTS_INLINE_MAX or not 1 <= page <= last:
            return None
        comments = list(
            s.scalars(
                select(Comment)
                .where(_visible_comments(proposal_id))
                .options(joinedload(Comment.author))
                .order_by(Comment.id)
                .limit(COMMENTS_PER_PAGE)
                .offset((page - 1) * COMMENTS_PER_PAGE)
            )
        )
        start, end = _page_range(page, total)
        return ctx.render(
            "comments.html",
            lang,
            p=proposal,
            submit_url=submit_url_for(proposal.category.slug) if proposal.category else None,
            comments=_comment_rows(ctx, s, comments),
            page=page,
            last=last,
            start=start,
            end=end,
            total=total,
            prev_url=comment_page_url(proposal_id, page - 1) if page > 1 else None,
            next_url=comment_page_url(proposal_id, page + 1) if page < last else None,
        )


def comment_location(ctx: AppContext, comment_id: int) -> str | None:
    """コメントが載っているページのURL(#c<id> 付き)。見られないコメントなら None。

    「自分の投稿」などからのリンクは、ページの区切りを知らなくてよいように /comments/<id> を指し、
    ここで実際のページへ転送する。
    """
    with ctx.Session() as s:
        comment = s.get(Comment, comment_id)
        if comment is None or comment.hidden:
            return None
        proposal = s.get(Proposal, comment.proposal_id)
        if proposal is None or proposal.hidden:
            return None
        total = _comment_count(s, proposal.id)
        index = s.scalar(
            select(func.count())
            .select_from(Comment)
            .where(_visible_comments(proposal.id), Comment.id < comment_id)
        )
    anchor = f"#c{comment_id}"
    if total <= COMMENTS_INLINE_MAX or index < COMMENTS_HEAD or index >= total - COMMENTS_TAIL:
        return proposal_url(proposal.id) + anchor
    return comment_page_url(proposal.id, index // COMMENTS_PER_PAGE + 1) + anchor


def build_all(ctx: AppContext) -> int:
    """全ページを静的HTMLとして書き出す(CLI の build)。書き出したページ数を返す。"""
    ctx.cache.purge_all()
    with ctx.Session() as s:
        ids = list(s.scalars(select(Proposal.id).where(Proposal.hidden.is_(False))))
        lists = [("top", None)]
        lists += [("category", slug) for slug in s.scalars(select(Category.slug))]
        lists += [("tag", name) for name in s.scalars(select(Tag.name))]

    count = 0
    for lang in ctx.cache.languages:
        for (scope, key), (state, sort) in itertools.product(lists, all_list_variants()):
            for page in range(1, MAX_PAGE + 1):
                html = ctx.cache.get_or_render(
                    lang,
                    list_url(scope, key, page, state, sort),
                    lambda: render_list(ctx, lang, scope, key, page, state, sort),
                )
                if html is None:
                    break
                count += 1
        ctx.cache.get_or_render(lang, "/tags/", lambda: render_tags(ctx, lang))
        for proposal_id in ids:
            ctx.cache.get_or_render(
                lang, proposal_url(proposal_id), lambda: render_detail(ctx, lang, proposal_id)
            )
            for page in range(1, MAX_PAGE + 1):
                html = ctx.cache.get_or_render(
                    lang,
                    comment_page_url(proposal_id, page),
                    lambda: render_comments_page(ctx, lang, proposal_id, page),
                )
                if html is None:
                    break
                count += 1
        count += 1 + len(ids)
    return count
