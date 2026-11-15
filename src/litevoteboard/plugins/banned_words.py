"""禁止語を含む提案・コメントを拒否するサンプルプラグイン(入力フィルターの例)。

    LVB_PLUGINS=litevoteboard.plugins.banned_words
    LVB_BANNED_WORDS=spam,casino
"""

from __future__ import annotations

import os

from litevoteboard.hooks import Invalid


def setup(ctx) -> None:  # noqa: ANN001
    # プラグイン独自のメッセージも翻訳カタログに足せる
    ctx.i18n.add("ja", {"banned_words.rejected": "投稿できない語句が含まれています"})
    ctx.i18n.add("en", {"banned_words.rejected": "Your post contains a word that is not allowed"})

    words = [w.strip().lower() for w in os.environ.get("LVB_BANNED_WORDS", "").split(",")]
    words = [w for w in words if w]

    def check(text: str) -> None:
        lowered = text.lower()
        if any(word in lowered for word in words):
            raise Invalid("banned_words.rejected")

    @ctx.hooks.filter("proposal_input")
    def proposal_input(data: dict, **_) -> dict:
        check(data["title"] + "\n" + data["body"])
        return data

    @ctx.hooks.filter("comment_input")
    def comment_input(body: str, **_) -> str:
        check(body)
        return body
