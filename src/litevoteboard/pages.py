"""静的HTMLとして書き出される公開ページの描画。

ここのページは閲覧者によらず同じ内容でなければならない(ログイン状態などは app.js が後から反映する)。
"""

from __future__ import annotations

from urllib.parse import quote

from markupsafe import Markup
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload, selectinload

from . import media, richtext
from .core import AppContext
from .models import Category, Comment, Proposal, Tag, proposal_tags
from .services import SLUG_RE, TAG_RE, proposal_url

MAX_PAGE = 5000
LIST_KINDS = ("top", "latest", "category", "tag")


def valid_key(kind: str, key: str | None) -> bool:
    if kind == "category":
        return bool(key and SLUG_RE.fullmatch(key))
    if kind == "tag":
        return bool(key and TAG_RE.fullmatch(key))
    return key is None


def list_base(kind: str, key: str | None) -> str:
    return {
        "top": "/",
        "latest": "/latest/",
        "category": f"/c/{key}/",
        "tag": f"/t/{key}/",
    }[kind]


def list_url(kind: str, key: str | None, page: int) -> str:
    base = list_base(kind, key)
    return base if page <= 1 else f"{base}page/{page}/"


def _href(url: str) -> str:
    return quote(url, safe="/")


def submit_url_for(slug: str) -> str:
    """そのカテゴリを選んだ状態の提案フォーム。"""
    return f"/submit?category={quote(slug)}"


def _categories(s) -> list[Category]:  # noqa: ANN001
    return list(s.scalars(select(Category).order_by(Category.position, Category.name)))


def render_list(
    ctx: AppContext, lang: str, kind: str, key: str | None, page: int
) -> str | None:
    t = ctx.i18n.translator(lang)
    size = ctx.settings.page_size
    with ctx.Session() as s:
        query = (
            select(Proposal)
            .where(Proposal.hidden.is_(False))
            .options(
                joinedload(Proposal.author),
                joinedload(Proposal.category),
                selectinload(Proposal.tags),
            )
        )
        by_score = (Proposal.score.desc(), Proposal.id.desc())
        submit_url = None
        if kind == "top":
            heading, query = t("list.top"), query.order_by(*by_score)
        elif kind == "latest":
            heading, query = t("list.latest"), query.order_by(Proposal.id.desc())
        elif kind == "category":
            category = s.scalar(select(Category).where(Category.slug == key))
            if category is None:
                return None
            heading = t("list.category", name=category.name)
            submit_url = submit_url_for(category.slug)
            query = query.where(Proposal.category_id == category.id).order_by(*by_score)
        elif kind == "tag":
            tag = s.scalar(select(Tag).where(Tag.name == key))
            if tag is None:
                return None
            heading = t("list.tag", name=tag.name)
            query = query.where(Proposal.tags.any(Tag.id == tag.id)).order_by(*by_score)
        else:
            return None

        # 1件多く取って「次のページ」の有無を知る(COUNT を発行しない)
        rows = list(s.scalars(query.limit(size + 1).offset((page - 1) * size)))
        if page > 1 and not rows:
            return None
        has_next = len(rows) > size
        return ctx.render(
            "list.html",
            lang,
            heading=heading,
            kind=kind,
            key=key,
            submit_url=submit_url,
            proposals=rows[:size],
            categories=_categories(s),
            page=page,
            prev_url=_href(list_url(kind, key, page - 1)) if page > 1 else None,
            next_url=_href(list_url(kind, key, page + 1)) if has_next and page < MAX_PAGE else None,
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


def render_text(ctx: AppContext, text: str, kind: str) -> Markup:
    """本文・コメントの Markdown をHTMLにする。プラグインは render_body で加工できる。"""
    return Markup(ctx.hooks.apply("render_body", richtext.render(text), kind=kind))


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
        comments = list(
            s.scalars(
                select(Comment)
                .where(Comment.proposal_id == proposal_id, Comment.hidden.is_(False))
                .options(joinedload(Comment.author))
                .order_by(Comment.id)
                .limit(1000)
            )
        )
        # 本文に挿入していない添付は、本文の下に一覧で出す
        atts = media.attachments_of(s, proposal_id=proposal_id, comment_ids=[c.id for c in comments])
        return ctx.render(
            "detail.html",
            lang,
            p=proposal,
            submit_url=submit_url_for(proposal.category.slug) if proposal.category else None,
            body_html=render_text(ctx, proposal.body, "proposal"),
            attachments=media.listed(atts.get(None, []), proposal.body),
            comments=[
                (c, render_text(ctx, c.body, "comment"), media.listed(atts.get(c.id, []), c.body))
                for c in comments
            ],
        )


def build_all(ctx: AppContext) -> int:
    """全ページを静的HTMLとして書き出す(CLI の build)。書き出したページ数を返す。"""
    ctx.cache.purge_all()
    with ctx.Session() as s:
        ids = list(s.scalars(select(Proposal.id).where(Proposal.hidden.is_(False))))
        lists = [("top", None), ("latest", None)]
        lists += [("category", slug) for slug in s.scalars(select(Category.slug))]
        lists += [("tag", name) for name in s.scalars(select(Tag.name))]

    count = 0
    for lang in ctx.cache.languages:
        for kind, key in lists:
            for page in range(1, MAX_PAGE + 1):
                html = ctx.cache.get_or_render(
                    lang,
                    list_url(kind, key, page),
                    lambda: render_list(ctx, lang, kind, key, page),
                )
                if html is None:
                    break
                count += 1
        ctx.cache.get_or_render(lang, "/tags/", lambda: render_tags(ctx, lang))
        for proposal_id in ids:
            ctx.cache.get_or_render(
                lang, proposal_url(proposal_id), lambda: render_detail(ctx, lang, proposal_id)
            )
        count += 1 + len(ids)
    return count
