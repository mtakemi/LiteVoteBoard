"""Starlette アプリ本体。起動: uvicorn litevoteboard.app:create_app --factory"""

from __future__ import annotations

import asyncio
import contextlib
import json
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit

from sqlalchemy import select
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import admin_users, media, pages, passkeys, richtext, search, services
from .config import Settings
from .core import PACKAGE_DIR, AppContext, build_context
from .hooks import Invalid
from .models import Category, Comment, Proposal, User
from .security import OriginCheckMiddleware, SecurityHeadersMiddleware, safe_next

SESSION_COOKIE = "lvb_session"
MARKER_COOKIE = "lvb_auth"  # JSから見える目印。これが無い閲覧者は /api/me を呼ばない
LANG_COOKIE = "lvb_lang"  # 表示言語。nginx もこれを見て返すファイルを選ぶ
SESSION_MAX_AGE = 14 * 24 * 3600
LANG_MAX_AGE = 365 * 24 * 3600
MAX_FORM_BYTES = 64 * 1024


def ctx_of(request: Request) -> AppContext:
    return request.app.state.ctx


def lang_of(request: Request) -> str:
    """閲覧者の表示言語。Cookie が無い・未対応の値なら既定言語。"""
    return ctx_of(request).i18n.pick(request.cookies.get(LANG_COOKIE))


def translate(request: Request, key: str, **params: object) -> str:
    return ctx_of(request).i18n.translate(lang_of(request), key, **params)


def invalid_message(request: Request, exc: Invalid) -> str:
    return translate(request, exc.key, **exc.params)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def html(request: Request, template: str, status: int = 200, **values) -> HTMLResponse:
    """閲覧者ごとに内容が変わる動的ページ。キャッシュさせない。"""
    body = ctx_of(request).render(template, lang_of(request), **values)
    return HTMLResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


def error(request: Request, status: int, message: str) -> HTMLResponse:
    return html(request, "error.html", status=status, status_code=status, message=message)


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def login_redirect(next_url: str) -> RedirectResponse:
    return redirect(f"/login?next={quote(next_url, safe='/')}")


def set_lang_cookie(request: Request, response: Response, lang: str) -> None:
    response.set_cookie(
        LANG_COOKIE,
        lang,
        max_age=LANG_MAX_AGE,
        samesite="lax",
        httponly=True,
        secure=ctx_of(request).settings.cookie_secure,
    )


async def read_form(request: Request) -> dict[str, str]:
    """application/x-www-form-urlencoded だけを受け付ける(ファイルアップロードは扱わない)。"""
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/x-www-form-urlencoded":
        raise HTTPException(415)
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_FORM_BYTES:
            raise HTTPException(413)
    try:
        return dict(
            parse_qsl(body.decode("utf-8"), keep_blank_values=True, max_num_fields=50)
        )
    except ValueError:
        raise HTTPException(400) from None


def to_int(value: str | None) -> int | None:
    if value and value.isascii() and value.isdigit() and len(value) <= 12:
        return int(value)
    return None


# --- ログイン中の利用者 ---------------------------------------------------
#
# セッションCookieには利用者IDと session_epoch だけを入れ、名前や権限は毎回DBから読む。
# 管理者が利用者を停止・削除したりパスワードを再設定したりすると epoch が変わり、
# その利用者の既存のセッションはすべて無効になる(静的ページの閲覧はDBに触れない)。

_USER_KEY = "litevoteboard.user"


def current_user(request: Request) -> services.Identity | None:
    if _USER_KEY in request.scope:
        return request.scope[_USER_KEY]
    user = None
    uid = request.session.get("uid")
    if isinstance(uid, int):
        epoch = request.session.get("epoch", 0)
        user = services.session_user(ctx_of(request), uid, epoch if isinstance(epoch, int) else -1)
        if user is None:
            request.session.clear()
    request.scope[_USER_KEY] = user
    return user


async def current_user_async(request: Request) -> services.Identity | None:
    return await run_in_threadpool(current_user, request)


def require_admin(request: Request) -> services.Identity:
    user = current_user(request)
    if user is None or not user.is_admin:
        raise HTTPException(404)
    return user


# --- 静的HTMLになる公開ページ ---------------------------------------------


def cached(request: Request, url_path: str, render) -> Response:  # noqa: ANN001
    """render は言語コードを受け取ってHTMLを返す。言語ごとに別ファイルとして保存される。"""
    lang = lang_of(request)
    body = ctx_of(request).cache.get_or_render(lang, url_path, lambda: render(lang))
    if body is None:
        raise HTTPException(404)
    return Response(
        body,
        media_type="text/html",
        headers={
            # no-cache = 毎回再検証する(保存はしてよい)。投票結果がすぐ見えるように
            "Cache-Control": "no-cache",
            "Vary": "Cookie",  # 同じURLでも言語Cookieで内容が変わる
        },
    )


def list_endpoint(scope: str, state: str, sort: str):
    def endpoint(request: Request) -> Response:
        ctx = ctx_of(request)
        key = request.path_params.get("key")
        page = request.path_params.get("n", 1)
        if not 1 <= page <= pages.MAX_PAGE or not pages.valid_key(scope, key):
            raise HTTPException(404)
        return cached(
            request,
            pages.list_url(scope, key, page, state, sort),
            lambda lang: pages.render_list(ctx, lang, scope, key, page, state, sort),
        )

    return endpoint


def tags_page(request: Request) -> Response:
    ctx = ctx_of(request)
    return cached(request, "/tags/", lambda lang: pages.render_tags(ctx, lang))


def detail_page(request: Request) -> Response:
    ctx = ctx_of(request)
    proposal_id = request.path_params["pid"]
    return cached(
        request,
        services.proposal_url(proposal_id),
        lambda lang: pages.render_detail(ctx, lang, proposal_id),
    )


def comments_page(request: Request) -> Response:
    """コメントが多い提案の、古い順に区切ったコメントのページ。"""
    ctx = ctx_of(request)
    proposal_id = request.path_params["pid"]
    page = request.path_params["n"]
    if not 1 <= page <= pages.MAX_PAGE:
        raise HTTPException(404)
    return cached(
        request,
        pages.comment_page_url(proposal_id, page),
        lambda lang: pages.render_comments_page(ctx, lang, proposal_id, page),
    )


def comment_link(request: Request) -> Response:
    """/comments/<id> をそのコメントが載っているページへ転送する(ページの区切りはコメント数で変わるため)。"""
    location = pages.comment_location(ctx_of(request), request.path_params["cid"])
    if location is None:
        raise HTTPException(404)
    return redirect(location)


# --- アカウント -----------------------------------------------------------


def _sign_in(request: Request, user: services.Identity, response: Response) -> Response:
    """セッションを作り直し、ログイン済みを示すCookieを response に付ける。"""
    request.session.clear()
    request.session.update(uid=user.id, epoch=user.epoch)
    request.scope[_USER_KEY] = user
    response.set_cookie(
        MARKER_COOKIE,
        "1",
        max_age=SESSION_MAX_AGE,
        samesite="lax",
        secure=ctx_of(request).settings.cookie_secure,
    )
    if user.lang:  # アカウントに保存した言語をこの端末にも反映する
        set_lang_cookie(request, response, user.lang)
    return response


def login_form(request: Request) -> Response:
    return html(
        request,
        "login.html",
        next=safe_next(request.query_params.get("next")),
        passkeys_enabled=passkey_server(request) is not None,
    )


async def login(request: Request) -> Response:
    ctx = ctx_of(request)
    form = await read_form(request)
    next_url = safe_next(form.get("next"))
    username = form.get("username", "")
    if not ctx.limiter.allow(f"login:{client_ip(request)}", 10, 300):
        key, status = "login.too_many", 429
    else:
        user = await run_in_threadpool(
            services.authenticate, ctx, username, form.get("password", "")
        )
        if user:
            return _sign_in(request, user, redirect(next_url))
        key, status = "login.failed", 400
    return html(
        request,
        "login.html",
        status=status,
        error=translate(request, key),
        next=next_url,
        username=username,
        passkeys_enabled=passkey_server(request) is not None,
    )


def register_form(request: Request) -> Response:
    return html(
        request,
        "register.html",
        next=safe_next(request.query_params.get("next")),
        open=ctx_of(request).settings.open_registration,
        passkeys_enabled=passkey_server(request) is not None,
    )


async def register(request: Request) -> Response:
    ctx = ctx_of(request)
    if not ctx.settings.open_registration:
        raise HTTPException(403)
    form = await read_form(request)
    next_url = safe_next(form.get("next"))
    username = form.get("username", "")
    try:
        if not ctx.limiter.allow(f"register:{client_ip(request)}", 5, 3600):
            raise Invalid("register.too_many")
        # 登録前に言語を選んでいたら、それをアカウントの設定として引き継ぐ
        chosen = request.cookies.get(LANG_COOKIE)
        user = await run_in_threadpool(
            services.register, ctx, username, form.get("password", ""), chosen
        )
    except Invalid as exc:
        return html(
            request,
            "register.html",
            status=400,
            error=invalid_message(request, exc),
            next=next_url,
            username=username,
            open=True,
            passkeys_enabled=passkey_server(request) is not None,
        )
    return _sign_in(request, user, redirect(next_url))


def _account_view(
    request: Request, user: services.Identity, error: str | None = None, status: int = 200
) -> Response:
    ctx = ctx_of(request)
    with ctx.Session() as s:
        has_password = s.get(User, user.id).has_password
    return html(
        request,
        "account.html",
        status=status,
        username=user.username,
        has_password=has_password,
        passkeys_enabled=passkey_server(request) is not None,
        passkeys=passkeys.list_for_user(ctx, user.id),
        error=error,
        saved=request.query_params.get("saved") == "1",
    )


def my_posts(request: Request) -> Response:
    """自分の提案・コメントの一覧(本人だけ。静的HTMLにはしない)。"""
    tab = request.path_params["tab"]
    if tab not in ("proposals", "comments"):
        raise HTTPException(404)
    base = f"/my/{tab}"
    user = current_user(request)
    if user is None:
        return login_redirect(base)
    page = to_int(request.query_params.get("page")) or 1
    if not 1 <= page <= 5000:
        raise HTTPException(404)
    ctx = ctx_of(request)
    if tab == "proposals":
        items, has_next = services.my_proposals(ctx, user.id, page)
    else:
        items, has_next = services.my_comments(ctx, user.id, page)
    if page > 1 and not items:
        raise HTTPException(404)
    counts = services.my_counts(ctx, user.id)
    return html(
        request,
        "my_posts.html",
        tab=tab,
        items=items,
        counts=counts,
        excerpt=richtext.excerpt,
        page=page,
        prev_url=(base if page == 2 else f"{base}?page={page - 1}") if page > 1 else None,
        next_url=f"{base}?page={page + 1}" if has_next else None,
    )


async def search_page(request: Request) -> Response:
    """提案の検索。結果は検索語ごとに変わるので静的HTMLにはしない(DBに届くので回数を制限する)。"""
    ctx = ctx_of(request)
    q = " ".join(search.parse_query(request.query_params.get("q", "")))
    page = to_int(request.query_params.get("page")) or 1
    sort = request.query_params.get("sort", "popular")
    if not 1 <= page <= pages.MAX_PAGE or sort not in pages.LIST_SORTS:
        raise HTTPException(404)
    proposals, has_next = [], False
    if q:
        if not ctx.limiter.allow(f"search:{client_ip(request)}", 30, 60):
            raise HTTPException(429)
        try:
            proposals, has_next = await request.app.state.search_gate.run(
                search.search, ctx, q, page, sort
            )
        except search.Busy:
            raise HTTPException(503) from None
        if page > 1 and not proposals:
            raise HTTPException(404)

    def url(n: int = 1, sort: str = sort) -> str:
        query: dict = {"q": q}
        if sort != "popular":
            query["sort"] = sort
        if n > 1:
            query["page"] = n
        return f"/search?{urlencode(query)}"

    t = ctx.i18n.translator(lang_of(request))
    return html(
        request,
        "search.html",
        q=q,
        sort=sort,
        sort_links=[(name, t(f"sort.{name}"), url(sort=name)) for name in pages.LIST_SORTS],
        proposals=proposals,
        max_length=search.MAX_QUERY_LENGTH,
        max_terms=search.MAX_TERMS,
        page=page,
        prev_url=url(page - 1) if page > 1 else None,
        next_url=url(page + 1) if has_next else None,
    )


def account(request: Request) -> Response:
    user = current_user(request)
    if user is None:
        return login_redirect("/account")
    return _account_view(request, user)


async def account_password(request: Request) -> Response:
    user = await current_user_async(request)
    if user is None:
        return login_redirect("/account")
    form = await read_form(request)
    try:
        # 乗っ取ったセッションから現在のパスワードを総当たりされないように
        if not ctx_of(request).limiter.allow(f"password:{user.id}", 10, 300):
            raise Invalid("error.429")
        updated = await run_in_threadpool(
            services.change_own_password,
            ctx_of(request),
            user.id,
            form.get("current_password", ""),
            form.get("new_password", ""),
        )
    except Invalid as exc:
        return await run_in_threadpool(
            _account_view, request, user, invalid_message(request, exc), 400
        )
    # 他の端末はログアウトされるが、この端末は新しい epoch でログインし直す
    return _sign_in(request, updated, redirect("/account?saved=1"))


async def logout(request: Request) -> Response:
    request.session.clear()
    response = redirect("/")
    response.delete_cookie(MARKER_COOKIE)
    return response


async def set_language(request: Request) -> Response:
    """表示言語を切り替える。未ログインでも使える(その場合はCookieだけ)。"""
    ctx = ctx_of(request)
    form = await read_form(request)
    lang = form.get("lang", "")
    if lang not in ctx.i18n.catalogs:
        raise Invalid("invalid.language")
    user = await current_user_async(request)
    if user is not None:
        await run_in_threadpool(services.set_language, ctx, user.id, lang)

    # 元いたページへ戻す(静的HTMLには現在のURLを埋め込めないので Referer を使う)
    referer = urlsplit(request.headers.get("referer", ""))
    same_site = referer.netloc == request.headers.get("host")
    response = redirect(safe_next(referer.path) if same_site else "/")
    set_lang_cookie(request, response, lang)
    return response


# --- パスキー -------------------------------------------------------------
#
# WebAuthn はブラウザのJS APIなので、ここだけJSONでやり取りする(static/passkey.js)。
# チャレンジは署名付きセッションCookieに入れ、検証時に取り出して使い捨てる。


def passkey_server(request: Request):  # noqa: ANN201
    """このリクエストでパスキーが使えるなら検証用のサーバーオブジェクト、使えないなら None。"""
    settings = ctx_of(request).settings
    origin = passkeys.site_origin(
        settings.origin, request.url.scheme, request.headers.get("host")
    )
    return passkeys.make_server(settings.site_name, origin) if origin else None


def _require_passkey_server(request: Request):  # noqa: ANN201
    server = passkey_server(request)
    if server is None:
        raise HTTPException(404)
    return server


def json_response(data: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


def json_error(request: Request, exc: Invalid, status: int = 400) -> JSONResponse:
    return json_response({"error": invalid_message(request, exc)}, status)


async def read_json(request: Request) -> dict:
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(415)
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_FORM_BYTES:
            raise HTTPException(413)
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        raise HTTPException(400) from None
    if not isinstance(data, dict):
        raise HTTPException(400)
    return data


async def _uid_or_403(request: Request) -> int:
    user = await current_user_async(request)
    if user is None:
        raise HTTPException(403)
    return user.id


async def passkey_register_options(request: Request) -> Response:
    ctx = ctx_of(request)
    server = _require_passkey_server(request)
    uid = await _uid_or_403(request)
    await read_json(request)
    try:
        options, state = await run_in_threadpool(passkeys.begin_registration, ctx, server, uid)
    except Invalid as exc:
        return json_error(request, exc)
    request.session["pk_register"] = state
    return json_response(options)


async def passkey_register_verify(request: Request) -> Response:
    ctx = ctx_of(request)
    server = _require_passkey_server(request)
    uid = await _uid_or_403(request)
    data = await read_json(request)
    state = request.session.pop("pk_register", None)  # チャレンジは1回しか使えない
    try:
        if state is None:
            raise Invalid("passkey.failed")
        await run_in_threadpool(
            passkeys.finish_registration,
            ctx,
            server,
            uid,
            state,
            data.get("credential"),
            str(data.get("name") or ""),
            translate(request, "passkey.default_name"),
        )
    except Invalid as exc:
        return json_error(request, exc)
    return json_response({"ok": True})


async def passkey_login_options(request: Request) -> Response:
    ctx = ctx_of(request)
    server = _require_passkey_server(request)
    await read_json(request)
    if not ctx.limiter.allow(f"login:{client_ip(request)}", 10, 300):
        return json_error(request, Invalid("login.too_many"), 429)
    options, state = passkeys.begin_login(server)
    request.session["pk_login"] = state
    return json_response(options)


async def passkey_login_verify(request: Request) -> Response:
    ctx = ctx_of(request)
    server = _require_passkey_server(request)
    data = await read_json(request)
    state = request.session.pop("pk_login", None)
    try:
        if state is None:
            raise Invalid("passkey.failed")
        user = await run_in_threadpool(
            passkeys.finish_login, ctx, server, state, data.get("credential")
        )
    except Invalid as exc:
        return json_error(request, exc)
    next_url = safe_next(data.get("next") if isinstance(data.get("next"), str) else None)
    return _sign_in(request, user, json_response({"next": next_url}))


async def passkey_signup_options(request: Request) -> Response:
    """パスキーでの新規登録(1往復目)。アカウントは検証が通ってから作る。"""
    ctx = ctx_of(request)
    if not ctx.settings.open_registration:
        raise HTTPException(403)
    server = _require_passkey_server(request)
    data = await read_json(request)
    username = data.get("username")
    try:
        if not isinstance(username, str):
            raise Invalid("invalid.username")
        if not ctx.limiter.allow(f"signup:{client_ip(request)}", 20, 3600):
            raise Invalid("register.too_many")
        options, state, username, handle = await run_in_threadpool(
            passkeys.begin_signup, ctx, server, username
        )
    except Invalid as exc:
        return json_error(request, exc)
    request.session["pk_signup"] = {"state": state, "username": username, "handle": handle}
    return json_response(options)


async def passkey_signup_verify(request: Request) -> Response:
    ctx = ctx_of(request)
    if not ctx.settings.open_registration:
        raise HTTPException(403)
    server = _require_passkey_server(request)
    data = await read_json(request)
    pending = request.session.pop("pk_signup", None)  # チャレンジは1回しか使えない
    try:
        if not isinstance(pending, dict):
            raise Invalid("passkey.failed")
        if not ctx.limiter.allow(f"register:{client_ip(request)}", 5, 3600):
            raise Invalid("register.too_many")
        user = await run_in_threadpool(
            passkeys.finish_signup,
            ctx,
            server,
            pending["state"],
            pending["username"],
            pending["handle"],
            data.get("credential"),
            request.cookies.get(LANG_COOKIE),
            translate(request, "passkey.default_name"),
        )
    except Invalid as exc:
        return json_error(request, exc)
    next_url = safe_next(data.get("next") if isinstance(data.get("next"), str) else None)
    return _sign_in(request, user, json_response({"next": next_url}))


async def passkey_delete(request: Request) -> Response:
    user = await current_user_async(request)
    if user is None:
        raise HTTPException(403)
    form = await read_form(request)
    passkey_id = to_int(form.get("id"))
    if passkey_id is None:
        raise HTTPException(400)
    try:
        await run_in_threadpool(passkeys.delete, ctx_of(request), user.id, passkey_id)
    except Invalid as exc:
        return await run_in_threadpool(
            _account_view, request, user, invalid_message(request, exc), 400
        )
    return redirect("/account")


def api_me(request: Request) -> Response:
    """静的ページに「自分の状態」を後から反映するための唯一のAPI。"""
    user = current_user(request)
    data = {"user": None, "admin": False, "vote": 0}
    if user is not None:
        data.update(user=user.username, admin=user.is_admin)
        proposal_id = to_int(request.query_params.get("p"))
        if proposal_id is not None:
            data["vote"] = services.get_vote(ctx_of(request), user.id, proposal_id)
            # 編集ボタンを出してよいもの(提案自体と、自分のコメントのID)
            data["mine"] = services.own_items(ctx_of(request), user.id, proposal_id)
    response = JSONResponse(data, headers={"Cache-Control": "no-store"})
    if user is None and MARKER_COOKIE in request.cookies:
        response.delete_cookie(MARKER_COOKIE)  # セッションが切れたら、以後は問い合わせない
    return response


# --- 投稿・投票・コメント -------------------------------------------------


def _categories(ctx: AppContext) -> list[Category]:
    with ctx.Session() as s:
        return list(s.scalars(select(Category).order_by(Category.position, Category.name)))


def submit_form(request: Request) -> Response:
    """?category=<スラッグ> があれば、そのカテゴリを選んだ状態で開く(カテゴリのページから来たとき)。"""
    slug = request.query_params.get("category", "")
    if current_user(request) is None:
        return login_redirect(f"/submit?category={quote(slug)}" if slug else "/submit")
    categories = _categories(ctx_of(request))
    chosen = next((c for c in categories if c.slug == slug), None)
    chosen = chosen or next((c for c in categories if c.is_default), None)
    form = {"category": str(chosen.id)} if chosen else {}
    return html(request, "submit.html", categories=categories, form=form)


async def _uid(request: Request) -> int | None:
    user = await current_user_async(request)
    return None if user is None else user.id


async def submit(request: Request) -> Response:
    ctx = ctx_of(request)
    uid = await _uid(request)
    if uid is None:
        return login_redirect("/submit")
    form = await read_form(request)
    try:
        if not ctx.limiter.allow(f"proposal:{uid}", 5, 600):
            raise Invalid("submit.too_many")
        proposal_id = await run_in_threadpool(
            services.create_proposal,
            ctx,
            uid,
            form.get("title", ""),
            form.get("body", ""),
            to_int(form.get("category")),
            form.get("tags", ""),
            form.get("attachments", ""),
        )
    except Invalid as exc:
        categories = await run_in_threadpool(_categories, ctx)
        return html(
            request,
            "submit.html",
            status=400,
            error=invalid_message(request, exc),
            categories=categories,
            form=form,
            attachments=await _form_attachments(ctx, uid, form),
        )
    return redirect(services.proposal_url(proposal_id))


async def _form_attachments(ctx: AppContext, uid: int, form: dict) -> list[dict]:
    """入力エラーでフォームを出し直すとき、添付欄に並んでいたものを戻す。"""
    tokens = media.parse_tokens(form.get("attachments", ""))
    return await run_in_threadpool(media.own_views, ctx, uid, tokens)


async def vote(request: Request) -> Response:
    ctx = ctx_of(request)
    proposal_id = request.path_params["pid"]
    uid = await _uid(request)
    if uid is None:
        return login_redirect(services.proposal_url(proposal_id))
    form = await read_form(request)
    if form.get("value") not in ("1", "-1"):
        raise HTTPException(400)
    if not ctx.limiter.allow(f"vote:{uid}", 60, 60):
        raise HTTPException(429)
    await run_in_threadpool(services.cast_vote, ctx, uid, proposal_id, int(form["value"]))
    return redirect(services.proposal_url(proposal_id))


async def comment(request: Request) -> Response:
    ctx = ctx_of(request)
    proposal_id = request.path_params["pid"]
    uid = await _uid(request)
    if uid is None:
        return login_redirect(services.proposal_url(proposal_id))
    form = await read_form(request)
    if not ctx.limiter.allow(f"comment:{uid}", 20, 600):
        raise HTTPException(429)
    comment_id = await run_in_threadpool(
        services.add_comment, ctx, uid, proposal_id, form.get("body", ""),
        form.get("attachments", ""),
    )
    return redirect(f"{services.proposal_url(proposal_id)}#c{comment_id}")


# --- 編集(投稿した本人だけ) -----------------------------------------------


def _proposal_form(proposal) -> dict:  # noqa: ANN001
    return {
        "title": proposal.title,
        "body": proposal.body,
        "category": str(proposal.category_id or ""),
        "tags": " ".join(t.name for t in proposal.tags),
    }


async def edit_proposal(request: Request) -> Response:
    ctx = ctx_of(request)
    proposal_id = request.path_params["pid"]
    edit_url = f"{services.proposal_url(proposal_id)}edit"
    uid = await _uid(request)
    if uid is None:
        return login_redirect(edit_url)
    error, status = None, 200
    if request.method == "POST":
        form = await read_form(request)
        try:
            if not ctx.limiter.allow(f"edit:{uid}", 30, 600):
                raise Invalid("error.429")
            await run_in_threadpool(
                services.edit_proposal,
                ctx,
                uid,
                proposal_id,
                form.get("title", ""),
                form.get("body", ""),
                to_int(form.get("category")),
                form.get("tags", ""),
                form.get("attachments", ""),
            )
            return redirect(services.proposal_url(proposal_id))
        except Invalid as exc:
            error, status = invalid_message(request, exc), 400
            attachments = await _form_attachments(ctx, uid, form)
    else:
        proposal = await run_in_threadpool(services.get_own_proposal, ctx, uid, proposal_id)
        form = _proposal_form(proposal)
        attachments = await run_in_threadpool(
            services.listed_attachments, ctx, proposal.body, proposal_id=proposal_id
        )
    categories = await run_in_threadpool(_categories, ctx)
    return html(
        request,
        "submit.html",
        status=status,
        error=error,
        categories=categories,
        form=form,
        attachments=attachments,
        edit_url=edit_url,
        cancel_url=services.proposal_url(proposal_id),
    )


async def edit_comment(request: Request) -> Response:
    ctx = ctx_of(request)
    comment_id = request.path_params["cid"]
    edit_url = f"/comments/{comment_id}/edit"
    uid = await _uid(request)
    if uid is None:
        return login_redirect(edit_url)
    comment = await run_in_threadpool(services.get_own_comment, ctx, uid, comment_id)
    back = f"/comments/{comment_id}"
    error, status, body = None, 200, comment.body
    if request.method == "POST":
        form = await read_form(request)
        body = form.get("body", "")
        try:
            if not ctx.limiter.allow(f"edit:{uid}", 30, 600):
                raise Invalid("error.429")
            await run_in_threadpool(
                services.edit_comment, ctx, uid, comment_id, body, form.get("attachments", "")
            )
            return redirect(back)
        except Invalid as exc:
            error, status = invalid_message(request, exc), 400
            attachments = await _form_attachments(ctx, uid, form)
    else:
        attachments = await run_in_threadpool(
            services.listed_attachments, ctx, comment.body, comment_id=comment_id
        )
    return html(
        request,
        "edit_comment.html",
        status=status,
        error=error,
        body=body,
        attachments=attachments,
        edit_url=edit_url,
        cancel_url=back,
    )


# --- アップロード・プレビュー・配信 ---------------------------------------


async def upload(request: Request) -> Response:
    """ファイル1つを本文としてそのまま受け取る(multipart は使わない)。名前は X-Upload-Name で渡す。"""
    ctx = ctx_of(request)
    uid = await _uid(request)
    if uid is None:
        return json_error(request, Invalid("upload.login"), 403)
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/octet-stream":
        raise HTTPException(415)
    if not ctx.limiter.allow(f"upload:{uid}", 30, 600):
        return json_error(request, Invalid("upload.too_many"), 429)

    limit = media.max_upload_bytes(ctx)
    declared = to_int(request.headers.get("content-length"))
    if declared is not None and declared > limit:
        return json_error(
            request, Invalid("upload.too_large", max=limit // (1024 * 1024)), 413
        )
    name = unquote(request.headers.get("x-upload-name", ""))[:255]

    tmp_path = media.new_tmp_path(ctx)
    size = 0
    try:
        with open(tmp_path, "wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > limit:
                    raise Invalid("upload.too_large", max=limit // (1024 * 1024))
                f.write(chunk)
        att = await run_in_threadpool(media.store, ctx, uid, tmp_path, name)
    except Invalid as exc:
        tmp_path.unlink(missing_ok=True)
        return json_error(request, exc, 413 if exc.key == "upload.too_large" else 400)
    # token / url / name / kind / size / markdown(「本文に挿入」で使う)
    return json_response(media.view(att))


async def preview(request: Request) -> Response:
    ctx = ctx_of(request)
    uid = await _uid(request)
    if uid is None:
        return json_error(request, Invalid("upload.login"), 403)
    data = await read_json(request)
    text = data.get("text")
    if not isinstance(text, str):
        raise HTTPException(400)
    if not ctx.limiter.allow(f"preview:{uid}", 60, 60):
        return json_error(request, Invalid("error.429"), 429)
    text = text[:10_000]
    html_text = str(pages.render_text(ctx, text, "preview"))
    raw = data.get("attachments")
    if isinstance(raw, str):
        # 添付欄の一覧も、投稿後と同じ形で本文の下に出す
        views = await run_in_threadpool(media.own_views, ctx, uid, media.parse_tokens(raw))
        inline = media.body_tokens(text)
        views = [v for v in views if v["token"] not in inline]
        if views:
            html_text += ctx.render("attachment_list.html", lang_of(request), items=views)
    return json_response({"html": html_text})


# アップロードされたものは、万一HTMLとして解釈されても何も実行できないようにする
MEDIA_CSP = "default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; sandbox"


def serve_media(request: Request) -> Response:
    """nginx を置かない構成用。nginx があれば /media/ は nginx が直接返す(DBも見ない)。"""
    found = media.resolve(ctx_of(request), request.path_params["path"])
    if found is None:
        raise HTTPException(404)
    path, content_type, download = found
    headers = {
        "Content-Security-Policy": MEDIA_CSP,
        "Cache-Control": "public, max-age=86400",
        "Cross-Origin-Resource-Policy": "same-origin",
    }
    if download:
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(path.name)}"
    return FileResponse(path, media_type=content_type, headers=headers)


# --- 管理 -----------------------------------------------------------------


def admin_page(request: Request) -> Response:
    if current_user(request) is None:
        return login_redirect("/admin")
    require_admin(request)
    return _admin_view(request)


def admin_history(request: Request) -> Response:
    """編集履歴(管理者だけ)。投票の後に中身が変えられていないかを確かめるため。"""
    proposal_id = request.path_params["pid"]
    comment_id = request.path_params.get("cid")
    if current_user(request) is None:
        path = f"/admin/history/{proposal_id}" + (f"/{comment_id}" if comment_id else "")
        return login_redirect(path)
    admin = require_admin(request)
    item, revisions = services.history(ctx_of(request), admin.id, proposal_id, comment_id)
    ctx = ctx_of(request)
    kind = "comment" if comment_id else "proposal"
    return html(
        request,
        "history.html",
        item=item,
        kind=kind,
        proposal_id=proposal_id,
        # 新しい順に、(内容, 本文のHTML) を並べる。先頭が現在の内容
        current_html=pages.render_text(ctx, item.body, kind),
        revisions=[(r, pages.render_text(ctx, r.body, kind)) for r in reversed(revisions)],
    )


def _admin_view(request: Request, message: str | None = None, status: int = 200) -> Response:
    ctx = ctx_of(request)
    with ctx.Session() as s:
        hidden_proposals = list(
            s.scalars(
                select(Proposal).where(Proposal.hidden.is_(True)).order_by(Proposal.id.desc()).limit(100)
            )
        )
        hidden_comments = list(
            s.scalars(
                select(Comment).where(Comment.hidden.is_(True)).order_by(Comment.id.desc()).limit(100)
            )
        )
    return html(
        request,
        "admin.html",
        status=status,
        categories=services.category_rows(ctx),
        hidden_proposals=hidden_proposals,
        hidden_comments=hidden_comments,
        error=message,
    )


async def admin_hide(request: Request) -> Response:
    ctx = ctx_of(request)
    uid = await _uid(request)
    if uid is None:
        raise HTTPException(404)
    form = await read_form(request)
    item_id = to_int(form.get("id"))
    if item_id is None:
        raise HTTPException(400)
    await run_in_threadpool(
        services.set_hidden, ctx, uid, form.get("kind", ""), item_id, form.get("hidden") == "1"
    )
    return redirect("/admin")


async def admin_status(request: Request) -> Response:
    """提案の状態を変える(管理者だけ。詳細ページの管理メニューから送られる)。"""
    ctx = ctx_of(request)
    uid = await _uid(request)
    if uid is None:
        raise HTTPException(404)
    form = await read_form(request)
    proposal_id = to_int(form.get("id"))
    if proposal_id is None:
        raise HTTPException(400)
    await run_in_threadpool(
        services.set_status, ctx, uid, proposal_id, form.get("status", ""), form.get("note", "")
    )
    return redirect(services.proposal_url(proposal_id))


async def admin_category(request: Request) -> Response:
    ctx = ctx_of(request)
    uid = await _uid(request)
    if uid is None:
        raise HTTPException(404)
    form = await read_form(request)
    action = form.get("action", "add")
    category_id = to_int(form.get("id"))
    try:
        if action == "add":
            await run_in_threadpool(
                services.add_category, ctx, uid, form.get("slug", ""), form.get("name", "")
            )
        elif category_id is None:
            raise HTTPException(400)
        elif action == "update":
            position = form.get("position", "").strip()
            await run_in_threadpool(
                services.update_category,
                ctx,
                uid,
                category_id,
                form.get("name", ""),
                int(position) if position.lstrip("-").isdigit() and len(position) < 6 else None,
            )
        elif action == "default":
            await run_in_threadpool(services.set_default_category, ctx, uid, category_id)
        elif action == "delete":
            await run_in_threadpool(services.delete_category, ctx, uid, category_id)
        else:
            raise HTTPException(400)
    except Invalid as exc:
        return await run_in_threadpool(
            _admin_view, request, invalid_message(request, exc), 400
        )
    return redirect("/admin#categories")


# --- 管理: ユーザー -------------------------------------------------------


def _users_view(
    request: Request, admin: services.Identity, error: str | None = None,
    status: int = 200, form: dict | None = None,
) -> Response:
    query = request.query_params.get("q", "")
    page = to_int(request.query_params.get("page")) or 1
    if page > 10_000:
        raise HTTPException(404)
    rows, has_next = admin_users.list_users(ctx_of(request), admin.id, query, page)
    return html(
        request,
        "admin_users.html",
        status=status,
        rows=rows,
        query=query[:20],
        page=page,
        prev_url=f"/admin/users?{_qs(query, page - 1)}" if page > 1 else None,
        next_url=f"/admin/users?{_qs(query, page + 1)}" if has_next else None,
        error=error,
        form=form or {},
    )


def _qs(query: str, page: int) -> str:
    params = []
    if query:
        params.append(f"q={quote(query[:20], safe='')}")
    if page > 1:
        params.append(f"page={page}")
    return "&".join(params)


def admin_users_page(request: Request) -> Response:
    if current_user(request) is None:
        return login_redirect("/admin/users")
    return _users_view(request, require_admin(request))


async def admin_user_create(request: Request) -> Response:
    admin = await run_in_threadpool(require_admin, request)
    form = await read_form(request)
    try:
        user_id = await run_in_threadpool(
            admin_users.create_user,
            ctx_of(request),
            admin.id,
            form.get("username", ""),
            form.get("password", ""),
            form.get("is_admin") == "1",
        )
    except Invalid as exc:
        form.pop("password", None)
        return await run_in_threadpool(
            _users_view, request, admin, invalid_message(request, exc), 400, form
        )
    return redirect(f"/admin/users/{user_id}")


def _user_view(
    request: Request, admin: services.Identity, user_id: int,
    error: str | None = None, status: int = 200,
) -> Response:
    user, keys = admin_users.get_user(ctx_of(request), admin.id, user_id)
    return html(
        request,
        "admin_user.html",
        status=status,
        user=user,
        passkeys=keys,
        is_self=user.id == admin.id,
        error=error,
        saved=request.query_params.get("saved") == "1",
    )


def admin_user_page(request: Request) -> Response:
    if current_user(request) is None:
        return login_redirect(f"/admin/users/{request.path_params['uid']}")
    return _user_view(request, require_admin(request), request.path_params["uid"])


async def admin_user_action(request: Request) -> Response:
    """1つのURLで、フォームの action に応じて変更・パスワード再設定・パスキー削除・削除を行う。"""
    ctx = ctx_of(request)
    admin = await run_in_threadpool(require_admin, request)
    user_id = request.path_params["uid"]
    form = await read_form(request)
    action = form.get("action")
    try:
        if action == "update":
            await run_in_threadpool(
                admin_users.update_user,
                ctx,
                admin.id,
                user_id,
                form.get("username", ""),
                form.get("is_admin") == "1",
                form.get("is_active") == "1",
            )
        elif action == "password":
            await run_in_threadpool(
                admin_users.set_password, ctx, admin.id, user_id, form.get("password", "")
            )
        elif action == "delete_passkey":
            passkey_id = to_int(form.get("passkey_id"))
            if passkey_id is None:
                raise HTTPException(400)
            await run_in_threadpool(
                admin_users.delete_passkey, ctx, admin.id, user_id, passkey_id
            )
        elif action == "delete":
            if form.get("confirm") != "1":
                raise Invalid("users.confirm_required")
            await run_in_threadpool(
                admin_users.delete_user, ctx, admin.id, user_id, form.get("hide_content") == "1"
            )
            return redirect("/admin/users")
        else:
            raise HTTPException(400)
    except Invalid as exc:
        return await run_in_threadpool(
            _user_view, request, admin, user_id, invalid_message(request, exc), 400
        )
    return redirect(f"/admin/users/{user_id}?saved=1")


# --- エラー ---------------------------------------------------------------

_KNOWN_ERRORS = (400, 403, 404, 413, 415, 429, 503)


async def on_http_exception(request: Request, exc: HTTPException) -> Response:
    if exc.status_code in (301, 302, 303, 307, 308):
        return Response(status_code=exc.status_code, headers=exc.headers)
    key = f"error.{exc.status_code}" if exc.status_code in _KNOWN_ERRORS else "error.default"
    return error(request, exc.status_code, translate(request, key))


async def on_invalid(request: Request, exc: Invalid) -> Response:
    return error(request, 400, invalid_message(request, exc))


async def on_not_found(request: Request, exc: services.NotFound) -> Response:
    return error(request, 404, translate(request, "error.404"))


# --- 組み立て -------------------------------------------------------------


def _list_routes() -> list[Route]:
    """一覧の URL を、提案の範囲・対応中か完了か・並び順のすべての組み合わせについて作る。"""
    routes = []
    for scope, key in (("top", None), ("category", "{key}"), ("tag", "{key}")):
        for state, sort in pages.all_list_variants():
            endpoint = list_endpoint(scope, state, sort)
            prefix = pages.list_base(scope, key, state, sort)
            routes += [Route(prefix, endpoint), Route(f"{prefix}page/{{n:int}}/", endpoint)]
    return routes


def create_app(settings: Settings | None = None) -> Starlette:
    ctx = build_context(settings)
    settings = ctx.settings
    admin_users.ensure_initial_admin(ctx)  # リクエストを受け付ける前に作る(登録との取り合いを防ぐ)
    services.ensure_default_category(ctx)

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        async def purge_loop() -> None:
            while True:
                await asyncio.sleep(settings.list_purge_interval)
                await run_in_threadpool(ctx.cache.purge_lists_if_dirty)

        async def cleanup_loop() -> None:
            while True:
                await run_in_threadpool(media.cleanup, ctx)  # 投稿されなかったアップロード
                await asyncio.sleep(3600)

        tasks = [asyncio.create_task(cleanup_loop())]
        if settings.static_cache and settings.list_purge_interval > 0:
            tasks.append(asyncio.create_task(purge_loop()))
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()

    routes = [
        *_list_routes(),
        Route("/tags/", tags_page),
        Route("/p/{pid:int}/", detail_page),
        Route("/p/{pid:int}/c/{n:int}/", comments_page),
        Route("/p/{pid:int}/vote", vote, methods=["POST"]),
        Route("/p/{pid:int}/comment", comment, methods=["POST"]),
        Route("/p/{pid:int}/edit", edit_proposal, methods=["GET", "POST"]),
        Route("/comments/{cid:int}", comment_link),
        Route("/comments/{cid:int}/edit", edit_comment, methods=["GET", "POST"]),
        Route("/admin/history/{pid:int}", admin_history),
        Route("/admin/history/{pid:int}/{cid:int}", admin_history),
        Route("/submit", submit_form),
        Route("/submit", submit, methods=["POST"]),
        Route("/login", login_form),
        Route("/login", login, methods=["POST"]),
        Route("/register", register_form),
        Route("/register", register, methods=["POST"]),
        Route("/logout", logout, methods=["POST"]),
        Route("/account", account),
        Route("/my/{tab}", my_posts),
        Route("/search", search_page),
        Route("/account/password", account_password, methods=["POST"]),
        Route("/lang", set_language, methods=["POST"]),
        Route("/passkey/register/options", passkey_register_options, methods=["POST"]),
        Route("/passkey/register/verify", passkey_register_verify, methods=["POST"]),
        Route("/passkey/login/options", passkey_login_options, methods=["POST"]),
        Route("/passkey/login/verify", passkey_login_verify, methods=["POST"]),
        Route("/passkey/signup/options", passkey_signup_options, methods=["POST"]),
        Route("/passkey/signup/verify", passkey_signup_verify, methods=["POST"]),
        Route("/passkey/delete", passkey_delete, methods=["POST"]),
        Route("/api/me", api_me),
        Route("/upload", upload, methods=["POST"]),
        Route("/preview", preview, methods=["POST"]),
        Route("/media/{path:path}", serve_media),
        Route("/admin", admin_page),
        Route("/admin/hide", admin_hide, methods=["POST"]),
        Route("/admin/status", admin_status, methods=["POST"]),
        Route("/admin/category", admin_category, methods=["POST"]),
        Route("/admin/users", admin_users_page),
        Route("/admin/users", admin_user_create, methods=["POST"]),
        Route("/admin/users/{uid:int}", admin_user_page),
        Route("/admin/users/{uid:int}", admin_user_action, methods=["POST"]),
        *ctx.routes,
        Mount("/static", StaticFiles(directory=PACKAGE_DIR / "static"), name="static"),
    ]
    app = Starlette(
        routes=routes,
        lifespan=lifespan,
        middleware=[
            Middleware(SecurityHeadersMiddleware),
            Middleware(OriginCheckMiddleware),
            Middleware(
                SessionMiddleware,
                secret_key=settings.secret_key,
                session_cookie=SESSION_COOKIE,
                max_age=SESSION_MAX_AGE,
                same_site="lax",
                https_only=settings.cookie_secure,
            ),
        ],
        exception_handlers={
            HTTPException: on_http_exception,
            Invalid: on_invalid,
            services.NotFound: on_not_found,
        },
    )
    app.state.ctx = ctx
    app.state.search_gate = search.Gate()
    return app
