"""パスワードハッシュ、CSRF対策、セキュリティヘッダー、レート制限。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import PlainTextResponse

# --- パスワード (標準ライブラリの scrypt) ---------------------------------

_N_LOG2, _R, _P = 15, 8, 1
_MAXMEM = 2**26


def _scrypt(password: str, salt: bytes, n_log2: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=2**n_log2, r=r, p=p, maxmem=_MAXMEM, dklen=32
    )


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, _N_LOG2, _R, _P)
    b64 = lambda b: base64.b64encode(b).decode("ascii")  # noqa: E731
    return f"scrypt${_N_LOG2}${_R}${_P}${b64(salt)}${b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n_log2, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt" or int(n_log2) > 20:
            return False
        actual = _scrypt(password, base64.b64decode(salt), int(n_log2), int(r), int(p))
        return hmac.compare_digest(actual, base64.b64decode(digest))
    except (ValueError, TypeError):
        return False


# 存在しないユーザーでも同じ時間をかけるためのダミー
DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


# --- CSRF: リクエストの出どころを検証する ---------------------------------
#
# 静的HTMLにはセッションごとのトークンを埋め込めないので、トークン方式ではなく
# ブラウザが必ず付ける Sec-Fetch-Site / Origin ヘッダーで別サイトからの送信を拒否する。
# セッションCookieの SameSite=Lax と合わせた二重の防御。

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def is_same_origin(headers: Headers) -> bool:
    site = headers.get("sec-fetch-site")
    if site:
        return site in ("same-origin", "none")
    origin = headers.get("origin")
    if not origin:
        return True  # ブラウザ以外のクライアント(Cookieを勝手に送らされることがない)
    return urlsplit(origin).netloc == headers.get("host")


class OriginCheckMiddleware:
    def __init__(self, app) -> None:  # noqa: ANN001
        self.app = app

    async def __call__(self, scope, receive, send) -> None:  # noqa: ANN001
        if scope["type"] == "http" and scope["method"] not in _SAFE_METHODS:
            if not is_same_origin(Headers(scope=scope)):
                response = PlainTextResponse("Cross-origin request rejected", status_code=403)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


# --- セキュリティヘッダー -------------------------------------------------

SECURITY_HEADERS = {
    # インラインスクリプトと外部リソースを一切許可しない
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "media-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; "
        "frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


class SecurityHeadersMiddleware:
    def __init__(self, app) -> None:  # noqa: ANN001
        self.app = app

    async def __call__(self, scope, receive, send) -> None:  # noqa: ANN001
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message) -> None:  # noqa: ANN001
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)


# --- レート制限 (プロセス内メモリ) ----------------------------------------


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, window: float) -> bool:
        now = time.monotonic()
        with self._lock:
            if len(self._hits) > 50_000:  # メモリを食い潰されないように
                self._hits.clear()
            hits = self._hits[key]
            while hits and hits[0] <= now - window:
                hits.popleft()
            if len(hits) >= limit:
                return False
            hits.append(now)
            return True


def safe_next(target: str | None) -> str:
    """ログイン後の戻り先。サイト内のパスだけを許可する(オープンリダイレクト対策)。"""
    if (
        target
        and target.startswith("/")
        and not target.startswith("//")
        and "\\" not in target
        and all(ch.isprintable() for ch in target)
    ):
        return target
    return "/"
