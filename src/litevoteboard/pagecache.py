"""公開ページを静的HTMLとしてディスクに書き出すキャッシュ。

言語 ``ja`` の URL ``/p/12/`` は ``<site_dir>/ja/p/12/index.html`` に対応する
(URLは全言語で共通。どの言語のファイルを返すかは言語Cookieで決まる)。

* 読み取り: ファイルがあればそのまま返す。無ければ描画して書き出す。
  前段の nginx が同じファイルを直接返せるので、ヒット時は Python にも DB にも届かない。
* 書き込み: 影響するファイルを全言語ぶん消すだけ。次のアクセスで作り直される。
* 一覧ページは投票のたびに順位が変わるため、消すのは ``list_purge_interval`` 秒に1回までに抑える。
"""

from __future__ import annotations

import os
import secrets
import shutil
import threading
from pathlib import Path
from typing import Callable, Sequence

# 一覧系のページが置かれるディレクトリ(提案の詳細は p/ 以下)
LIST_DIRS = ("page", "latest", "c", "t", "tags")


class PageCache:
    def __init__(
        self,
        root: Path,
        languages: Sequence[str],
        enabled: bool = True,
        immediate: bool = False,
    ) -> None:
        self.root = root.resolve()
        self.languages = tuple(languages)
        self.enabled = enabled
        self.immediate = immediate  # True なら一覧も即時に無効化する
        self._lock = threading.Lock()
        self._generation = 0
        self._lists_dirty = False

    def _file(self, lang: str, url_path: str) -> Path:
        if lang not in self.languages:
            raise ValueError(f"unknown language: {lang!r}")
        base = self.root / lang
        path = (base / url_path.strip("/") / "index.html").resolve()
        if not path.is_relative_to(base):
            raise ValueError(f"unsafe cache path: {url_path!r}")
        return path

    def get_or_render(
        self, lang: str, url_path: str, render: Callable[[], str | None]
    ) -> bytes | None:
        """キャッシュ済みHTMLを返す。無ければ render() を呼んで保存する。None は「該当なし」。"""
        if not self.enabled:
            html = render()
            return None if html is None else html.encode("utf-8")

        path = self._file(lang, url_path)
        try:
            return path.read_bytes()
        except OSError:
            pass

        generation = self._generation
        html = render()
        if html is None:
            return None
        data = html.encode("utf-8")
        with self._lock:
            # 描画中に無効化が入っていたら、古い内容かもしれないので保存しない
            if generation == self._generation:
                self._write(path, data)
        return data

    @staticmethod
    def _write(path: Path, data: bytes) -> None:
        tmp = path.with_name(f".{secrets.token_hex(6)}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(data)
            os.replace(tmp, path)  # 途中まで書かれたファイルを見せない
        except OSError:
            tmp.unlink(missing_ok=True)

    def invalidate(self, url_path: str) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._generation += 1
            for lang in self.languages:
                self._file(lang, url_path).unlink(missing_ok=True)

    def mark_lists_dirty(self) -> None:
        if self.immediate:
            self.purge_lists()
        else:
            self._lists_dirty = True

    def purge_lists_if_dirty(self) -> None:
        if self._lists_dirty:
            self.purge_lists()

    def purge_lists(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._generation += 1
            self._lists_dirty = False
            for lang in self.languages:
                (self.root / lang / "index.html").unlink(missing_ok=True)
                for name in LIST_DIRS:
                    shutil.rmtree(self.root / lang / name, ignore_errors=True)

    def purge_all(self) -> None:
        self.purge_lists()
        if self.enabled:
            with self._lock:
                self._generation += 1
                for lang in self.languages:
                    shutil.rmtree(self.root / lang / "p", ignore_errors=True)
