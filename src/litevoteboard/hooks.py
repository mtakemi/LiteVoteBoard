"""プラグイン用のフック。

プラグインは ``setup(ctx)`` を持つ普通の Python モジュールで、``LVB_PLUGINS`` に
モジュール名を並べると起動時に読み込まれる。フックは3種類:

* イベント (``hooks.on``)      … 何かが起きた後に呼ばれる。戻り値は使わない。失敗してもログだけ。
* フィルター (``hooks.filter``) … 値を受け取り、加工して返す。``Invalid`` を投げると入力を拒否できる。
* スロット (``hooks.slot``)     … テンプレートの決まった位置にHTML片を差し込む。

組み込みの名前は docs/plugins.md の一覧を参照。
"""

from __future__ import annotations

import importlib
import logging
from collections import defaultdict
from typing import Any, Callable

from markupsafe import Markup, escape

log = logging.getLogger("litevoteboard.hooks")


class Invalid(Exception):
    """利用者に見せてよい入力エラー。

    message は翻訳キー(例: "invalid.title")。表示時に閲覧者の言語へ翻訳される。
    カタログに無い文字列を渡した場合は、その文字列がそのまま表示される。
    """

    def __init__(self, message: str, **params: object) -> None:
        super().__init__(message)
        self.key = message
        self.params = params


class Hooks:
    def __init__(self) -> None:
        self._events: dict[str, list[Callable[..., Any]]] = defaultdict(list)
        self._filters: dict[str, list[Callable[..., Any]]] = defaultdict(list)
        self._slots: dict[str, list[Callable[..., Any]]] = defaultdict(list)
        # フックが登録されるたびに増える。フィルターを通した結果を覚えておく側が、
        # 登録の前に作った古い結果を使わないための目印
        self.version = 0

    def _register(self, table: dict, name: str, fn: Callable | None):
        if fn is None:  # デコレーターとして使われた
            def decorator(f: Callable) -> Callable:
                table[name].append(f)
                self.version += 1
                return f

            return decorator
        table[name].append(fn)
        self.version += 1
        return fn

    def on(self, event: str, fn: Callable | None = None):
        return self._register(self._events, event, fn)

    def filter(self, name: str, fn: Callable | None = None):
        return self._register(self._filters, name, fn)

    def slot(self, name: str, fn: Callable | None = None):
        return self._register(self._slots, name, fn)

    def emit(self, event: str, **kwargs: Any) -> None:
        for fn in self._events.get(event, ()):
            try:
                fn(**kwargs)
            except Exception:  # プラグインの失敗で本体の処理を止めない
                log.exception("event handler failed: %s", event)

    def apply(self, name: str, value: Any, **kwargs: Any) -> Any:
        for fn in self._filters.get(name, ()):
            value = fn(value, **kwargs)
        return value

    def render_slot(self, name: str, **kwargs: Any) -> Markup:
        parts = []
        for fn in self._slots.get(name, ()):
            try:
                # Markup でない文字列はエスケープされる(プラグインの出し忘れ対策)
                parts.append(escape(fn(**kwargs) or ""))
            except Exception:
                log.exception("slot failed: %s", name)
        return Markup("").join(parts)


def load_plugins(ctx: Any) -> None:
    for name in ctx.settings.plugins:
        module = importlib.import_module(name)
        module.setup(ctx)
        log.info("plugin loaded: %s", name)
