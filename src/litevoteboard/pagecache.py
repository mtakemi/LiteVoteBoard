"""公開ページを静的HTMLとしてディスクに書き出すキャッシュ。

言語 ``ja`` の URL ``/p/12/`` は ``<site_dir>/ja/p/12/index.html`` に対応する
(URLは全言語で共通。どの言語のファイルを返すかは言語Cookieで決まる)。

* 読み取り: ファイルがあればそのまま返す。無ければ描画して書き出す。
  前段の nginx が同じファイルを直接返せるので、ヒット時は Python にも DB にも届かない。
* 書き込み: 影響するファイルを全言語ぶん消すだけ。次のアクセスで作り直される。
* 一覧ページは投票のたびに順位が変わるため、消すのは ``list_purge_interval`` 秒に1回までに抑える。
* 同じページを同時に作り直す要求はまとめ、描画は1回だけにする(人気の提案に投票が集中したとき、
  全員が同じページを描き直して詰まらないように)。
"""

from __future__ import annotations

import os
import secrets
import shutil
import threading
from pathlib import Path
from typing import Callable, Sequence

# 一覧系のページが置かれるディレクトリ(提案の詳細は p/ 以下)
LIST_DIRS = ("page", "latest", "active", "discussed", "few-votes", "closed", "c", "t", "tags")
RENDER_CONCURRENCY = 2


class _Flight:
    """描画中の1ページ。同じページを求めて後から来た要求は、これが終わるのを待って結果を受け取る。"""

    def __init__(self, stamp: tuple[int, int, int]) -> None:
        self.stamp = stamp  # 描画を始めた時点の無効化の世代
        self.done = threading.Event()
        self.result: bytes | None = None
        self.error: BaseException | None = None
        self.waiters = 0  # 結果を待っている要求の数(テストと調査用)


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
        # 無効化の世代。全体を消したら _generation、1ページだけ消したらそのページの _page_generation を増やす。
        # 描画の前後で世代が変わっていたら、その結果は古いかもしれないので保存も使い回しもしない
        self._generation = 0
        self._page_generation: dict[Path, int] = {}
        # ディレクトリごと消したときの世代(コメントの分割ページ p/<id>/c/ など)。配下の全ページに効く
        self._tree_generation: dict[Path, int] = {}
        self._flights: dict[Path, _Flight] = {}
        # 同時に描画するページの数。Python は CPU を使う処理を並行して進められないので、
        # 増やしても速くならず、投票などの書き込み処理が CPU を待たされて詰まるだけになる
        self._render_slots = threading.BoundedSemaphore(RENDER_CONCURRENCY)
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

        with self._lock:
            stamp = self._stamp(path)
            flight = self._flights.get(path)
            # 描画中のものがあり、その後に無効化されていなければ、それを待って同じ結果を使う。
            # 無効化の後に来た要求(例: 投票した本人の再表示)は、新しい内容で描き直す
            if flight is not None and flight.stamp == stamp:
                leader = False
                flight.waiters += 1
            else:
                flight = self._flights[path] = _Flight(stamp)
                leader = True

        if not leader:
            flight.done.wait()
            if flight.error is not None:
                raise flight.error
            return flight.result

        try:
            with self._render_slots:
                html = render()
            flight.result = None if html is None else html.encode("utf-8")
        except BaseException as exc:
            flight.error = exc
            raise
        finally:
            with self._lock:
                # 描画中に無効化が入っていたら、古い内容かもしれないので保存しない
                if flight.result is not None and self._stamp(path) == stamp:
                    self._write(path, flight.result)
                if self._flights.get(path) is flight:
                    del self._flights[path]
            flight.done.set()
        return flight.result

    def _stamp(self, path: Path) -> tuple[int, int, int]:
        tree = sum(self._tree_generation.get(d, 0) for d in path.parents)
        return self._generation, self._page_generation.get(path, 0), tree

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
            for lang in self.languages:
                path = self._file(lang, url_path)
                self._page_generation[path] = self._page_generation.get(path, 0) + 1
                path.unlink(missing_ok=True)

    def invalidate_tree(self, url_path: str) -> None:
        """url_path 以下のページをまとめて消す(例: 提案のコメントの分割ページ全部)。"""
        if not self.enabled:
            return
        with self._lock:
            for lang in self.languages:
                directory = self._file(lang, url_path).parent
                self._tree_generation[directory] = self._tree_generation.get(directory, 0) + 1
                shutil.rmtree(directory, ignore_errors=True)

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
            self._next_generation()
            self._lists_dirty = False
            for lang in self.languages:
                (self.root / lang / "index.html").unlink(missing_ok=True)
                for name in LIST_DIRS:
                    shutil.rmtree(self.root / lang / name, ignore_errors=True)

    def purge_all(self) -> None:
        self.purge_lists()
        if self.enabled:
            with self._lock:
                self._next_generation()
                for lang in self.languages:
                    shutil.rmtree(self.root / lang / "p", ignore_errors=True)

    def _next_generation(self) -> None:
        """全体の世代を進める(_lock を持った状態で呼ぶ)。ページごとの世代は不要になるので捨てる。"""
        self._generation += 1
        self._page_generation.clear()
        self._tree_generation.clear()
