"""多言語対応。locales/<言語コード>.json が1言語ぶんの翻訳カタログ。

ファイルを1つ足せば言語が増える。翻訳が無いキーは既定言語、それも無ければキーそのものを返す
(プラグインが翻訳キーではなく文章をそのまま渡しても表示できる)。
翻訳文はHTMLではなく普通の文字列で、テンプレート側で自動エスケープされる。
"""

from __future__ import annotations

import json
import re
from functools import partial
from pathlib import Path
from typing import Callable

LANG_RE = re.compile(r"[a-z]{2,3}(-[a-z0-9]{2,8})?")  # ディレクトリ名にも使うので厳しめに
Translator = Callable[..., str]


class I18n:
    def __init__(self, directory: Path, default: str) -> None:
        self.catalogs: dict[str, dict[str, str]] = {}
        for path in sorted(directory.glob("*.json")):
            if LANG_RE.fullmatch(path.stem):
                self.catalogs[path.stem] = json.loads(path.read_text(encoding="utf-8"))
        if default not in self.catalogs:
            raise RuntimeError(f"既定言語 {default!r} の翻訳ファイルがありません")
        self.default = default
        # 既定言語を先頭に
        self.languages = [default] + [c for c in self.catalogs if c != default]

    def names(self) -> list[tuple[str, str]]:
        return [(code, self.catalogs[code].get("_name", code)) for code in self.languages]

    def pick(self, code: str | None) -> str:
        return code if code in self.catalogs else self.default

    def add(self, lang: str, messages: dict[str, str]) -> None:
        """プラグインが自分の翻訳を足すための入口。未対応の言語は無視する。"""
        if lang in self.catalogs:
            self.catalogs[lang].update(messages)

    def translate(self, lang: str, key: str, **params: object) -> str:
        text = (
            self.catalogs.get(lang, {}).get(key)
            or self.catalogs[self.default].get(key)
            or key
        )
        if not params:
            return text
        try:
            return text.format(**params)
        except (KeyError, IndexError, ValueError):
            return text

    def translator(self, lang: str) -> Translator:
        return partial(self.translate, lang)
