"""本文・コメントの Markdown を安全なHTMLにする。

* 生のHTMLは書けない(すべてエスケープされる)。サニタイザーで後から削るのではなく、最初から出力しない
* リンクは http / https / mailto とサイト内のパスだけ。javascript: や data: は使えない
* 画像として埋め込めるのは、このサイトにアップロードしたものだけ。外部の画像はリンクにする
  (閲覧者のIPアドレスなどが外部サイトに送られないように。CSP でも外部画像は禁止している)
* アップロードした動画は ![名前](/media/v/...) と書くと <video> になる
"""

from __future__ import annotations

import re

from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml
from markupsafe import Markup

MEDIA_IMAGE = re.compile(r"/media/i/[A-Za-z0-9_-]{22}\.(?:png|jpg|gif|webp)")
MEDIA_VIDEO = re.compile(r"/media/v/[A-Za-z0-9_-]{22}\.(?:mp4|webm)")
MEDIA_FILE = re.compile(r"/media/f/[A-Za-z0-9_-]{22}/")
LINK_REL = "nofollow ugc noopener"


def _allowed_url(url: str) -> bool:
    lowered = url.strip().lower()
    if lowered.startswith("/") and not lowered.startswith("//"):
        return "\\" not in lowered  # サイト内のパス
    return lowered.startswith(("http://", "https://", "mailto:", "#"))


def _shift_headings(state) -> None:  # noqa: ANN001
    # ページの見出し(h1/h2)より下になるよう、本文の # は h3 から始める
    for token in state.tokens:
        if token.type in ("heading_open", "heading_close"):
            token.tag = f"h{min(int(token.tag[1]) + 2, 6)}"


def _link_open(self, tokens, idx, options, env):  # noqa: ANN001, ANN202
    token = tokens[idx]
    token.attrSet("rel", LINK_REL)
    if MEDIA_FILE.match(token.attrGet("href") or ""):
        token.attrSet("class", "attachment")
    return self.renderToken(tokens, idx, options, env)


def _image(self, tokens, idx, options, env):  # noqa: ANN001, ANN202
    token = tokens[idx]
    src = token.attrGet("src") or ""
    alt = self.renderInlineAsText(token.children or [], options, env)
    if MEDIA_IMAGE.fullmatch(src):
        return f'<img src="{escapeHtml(src)}" alt="{escapeHtml(alt)}" loading="lazy">'
    if MEDIA_VIDEO.fullmatch(src):
        label = escapeHtml(alt or src)
        return (
            f'<video src="{escapeHtml(src)}" controls preload="metadata">'
            f'<a href="{escapeHtml(src)}">{label}</a></video>'
        )
    # 外部の画像は埋め込まずにリンクにする
    return f'<a href="{escapeHtml(src)}" rel="{LINK_REL}">{escapeHtml(alt or src)}</a>'


def _build() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False, "linkify": True, "breaks": True})
    md.enable(["table", "strikethrough", "linkify"])
    md.validateLink = _allowed_url
    md.core.ruler.push("shift_headings", _shift_headings)
    md.add_render_rule("link_open", _link_open)
    md.add_render_rule("image", _image)
    return md


_md = _build()


def render(text: str) -> Markup:
    return Markup(_md.render(text))


_LINK_RE = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_MARK_RE = re.compile(r"[#*_`>~|]+")


def excerpt(text: str, length: int = 120) -> str:
    """一覧に出す短い抜き出し(Markdown の記号を落とした素の文字列。表示時はエスケープされる)。"""
    plain = _MARK_RE.sub("", _LINK_RE.sub(r"\1", text))
    plain = " ".join(plain.split())
    return plain if len(plain) <= length else plain[: length - 1] + "…"
