"""設定。すべて環境変数 LVB_* で上書きできる。"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path("data")
    database_url: str = ""  # 空なら data_dir/litevoteboard.db (SQLite)
    site_dir: Path | None = None  # 静的HTMLの出力先。空なら data_dir/site
    site_name: str = "LiteVoteBoard"
    default_lang: str = "ja"  # 言語を選んでいない閲覧者に見せる言語
    # 公開URLのオリジン (例: https://vote.example.com)。パスキーはこれに紐付く。
    # 空のときは http://localhost でアクセスした場合だけパスキーが使える
    origin: str = ""
    secret_key: str = field(default="", repr=False)  # 空なら data_dir/secret_key を自動生成
    cookie_secure: bool = False  # HTTPS で公開するときは True
    static_cache: bool = True
    list_purge_interval: float = 5.0  # 一覧ページを作り直す最短間隔(秒)。0 で即時
    page_size: int = 20
    open_registration: bool = True
    # アップロードの上限(MB)。動画の上限を上げるときは deploy/nginx.conf の /upload も合わせる
    max_image_mb: int = 10
    max_video_mb: int = 100
    max_file_mb: int = 25
    upload_quota_mb: int = 500  # 1人が24時間にアップロードできる合計
    plugins: tuple[str, ...] = ()
    # 初期管理者。管理者が1人もいないときに限り、起動時にこの名前とパスワードで作る。
    # 既にいる場合は何もしない(パスワードを上書きしない)
    admin_username: str = "admin"
    admin_password: str = field(default="", repr=False)  # ログ等に出ないように

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ.get
        site_dir = env("LVB_SITE_DIR")
        return cls(
            data_dir=Path(env("LVB_DATA_DIR", "data")),
            database_url=env("LVB_DATABASE_URL", ""),
            site_dir=Path(site_dir) if site_dir else None,
            site_name=env("LVB_SITE_NAME") or "LiteVoteBoard",
            default_lang=env("LVB_DEFAULT_LANG") or "ja",
            origin=env("LVB_ORIGIN", ""),
            secret_key=env("LVB_SECRET_KEY", ""),
            cookie_secure=_bool(env("LVB_COOKIE_SECURE"), False),
            static_cache=_bool(env("LVB_STATIC_CACHE"), True),
            list_purge_interval=float(env("LVB_LIST_PURGE_INTERVAL") or 5.0),
            page_size=int(env("LVB_PAGE_SIZE") or 20),
            open_registration=_bool(env("LVB_OPEN_REGISTRATION"), True),
            max_image_mb=int(env("LVB_MAX_IMAGE_MB") or 10),
            max_video_mb=int(env("LVB_MAX_VIDEO_MB") or 100),
            max_file_mb=int(env("LVB_MAX_FILE_MB") or 25),
            upload_quota_mb=int(env("LVB_UPLOAD_QUOTA_MB") or 500),
            plugins=tuple(
                p.strip() for p in env("LVB_PLUGINS", "").split(",") if p.strip()
            ),
            admin_username=env("LVB_ADMIN_USERNAME") or "admin",
            admin_password=env("LVB_ADMIN_PASSWORD", ""),
        )

    def resolved(self) -> "Settings":
        """既定値を埋め、必要なディレクトリと秘密鍵を用意した設定を返す。"""
        data_dir = self.data_dir.resolve()
        data_dir.mkdir(parents=True, exist_ok=True)
        site_dir = (self.site_dir or data_dir / "site").resolve()
        site_dir.mkdir(parents=True, exist_ok=True)
        return replace(
            self,
            origin=_check_origin(self.origin),
            data_dir=data_dir,
            site_dir=site_dir,
            database_url=self.database_url
            or f"sqlite:///{(data_dir / 'litevoteboard.db').as_posix()}",
            secret_key=self.secret_key or _load_secret(data_dir / "secret_key"),
        )


def _check_origin(origin: str) -> str:
    origin = origin.strip().rstrip("/")
    if not origin:
        return ""
    parts = urlsplit(origin)
    secure = parts.scheme == "https" or (parts.scheme == "http" and parts.hostname == "localhost")
    if not secure or not parts.hostname or parts.path or parts.query or parts.fragment:
        raise RuntimeError(
            "LVB_ORIGIN は https://example.com の形式で指定してください"
            "(http は localhost のみ。パスは付けない)"
        )
    return origin


def _load_secret(path: Path) -> str:
    try:
        with open(path, "x", encoding="ascii") as f:
            os.chmod(path, 0o600)
            key = secrets.token_urlsafe(48)
            f.write(key)
            return key
    except FileExistsError:
        key = path.read_text(encoding="ascii").strip()
        if len(key) < 32:
            raise RuntimeError(f"{path} の秘密鍵が短すぎます。削除して再起動してください")
        return key
