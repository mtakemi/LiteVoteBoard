"""アプリ全体で共有するオブジェクトをまとめた AppContext。プラグインの setup(ctx) にも渡される。"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings
from .db import init_db, make_engine, make_session_factory
from .hooks import Hooks, load_plugins
from .i18n import I18n
from .pagecache import PageCache
from .security import RateLimiter

PACKAGE_DIR = Path(__file__).parent


@dataclass
class AppContext:
    settings: Settings
    engine: Engine
    Session: sessionmaker[Session]
    hooks: Hooks
    i18n: I18n
    cache: PageCache
    jinja: Environment
    limiter: RateLimiter = field(default_factory=RateLimiter)
    routes: list[Any] = field(default_factory=list)  # プラグインが追加する Starlette の Route
    text_cache: Any = None  # 本文の Markdown → HTML の変換結果(pages.render_text が使う)

    def render(self, template: str, lang: str, **values: Any) -> str:
        """テンプレートを指定の言語で描画する。テンプレート内では _("キー") で翻訳を引く。"""
        return self.jinja.get_template(template).render(
            lang=lang, _=self.i18n.translator(lang), **values
        )


def _datetime(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M")


def _asset_versions() -> dict[str, str]:
    """static/ の各ファイルの内容ハッシュ。URLに付けて、更新時にブラウザのキャッシュを確実に外す。"""
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()[:10]
        for path in sorted((PACKAGE_DIR / "static").iterdir())
        if path.is_file()
    }


def _static_url(versions: dict[str, str]):  # noqa: ANN202
    def static(name: str) -> str:
        version = versions.get(name)
        return f"/static/{name}?v={version}" if version else f"/static/{name}"

    return static


def _purge_if_assets_changed(cache: PageCache, versions: dict[str, str]) -> None:
    """書き出し済みの静的HTMLは古いアセットURLを含むので、アセットが変わったら作り直させる。"""
    stamp = hashlib.sha256(repr(sorted(versions.items())).encode()).hexdigest()
    marker = cache.root / ".assets"
    try:
        if marker.read_text(encoding="ascii") == stamp:
            return
    except OSError:
        pass
    cache.purge_all()
    try:
        marker.write_text(stamp, encoding="ascii")
    except OSError:
        pass


def build_context(settings: Settings | None = None) -> AppContext:
    settings = (settings or Settings.from_env()).resolved()
    engine = make_engine(settings.database_url)
    init_db(engine)
    hooks = Hooks()
    i18n = I18n(PACKAGE_DIR / "locales", settings.default_lang)
    jinja = Environment(
        loader=FileSystemLoader(PACKAGE_DIR / "templates"),
        autoescape=True,  # 既定ですべての出力をエスケープする
    )
    jinja.filters["datetime"] = _datetime
    jinja.globals["site_name"] = settings.site_name
    jinja.globals["slot"] = hooks.render_slot
    jinja.globals["languages"] = i18n.names()
    versions = _asset_versions()
    jinja.globals["static"] = _static_url(versions)
    ctx = AppContext(
        settings=settings,
        engine=engine,
        Session=make_session_factory(engine),
        hooks=hooks,
        i18n=i18n,
        cache=PageCache(
            settings.site_dir,
            languages=i18n.languages,
            enabled=settings.static_cache,
            immediate=settings.list_purge_interval <= 0,
        ),
        jinja=jinja,
    )
    if ctx.cache.enabled:
        _purge_if_assets_changed(ctx.cache, versions)
    load_plugins(ctx)
    return ctx
