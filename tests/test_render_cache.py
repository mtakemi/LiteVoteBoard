"""描画の負荷対策: 本文の変換結果の使い回しと、同じページの同時描画をまとめる仕組み。"""

import threading
import time

from litevoteboard import pages, richtext
from litevoteboard.pagecache import PageCache


def test_rendered_text_is_reused(ctx, monkeypatch):
    calls = []
    original = richtext.render
    monkeypatch.setattr(richtext, "render", lambda text: calls.append(text) or original(text))

    first = pages.render_text(ctx, "**同じ本文**", "comment")
    assert pages.render_text(ctx, "**同じ本文**", "comment") == first
    assert calls == ["**同じ本文**"]  # 2回目は変換し直さない

    # プレビューは覚えない(入力のたびに中身が変わるため)
    pages.render_text(ctx, "下書き", "preview")
    pages.render_text(ctx, "下書き", "preview")
    assert calls.count("下書き") == 2

    # プラグインがフィルターを足したら、古い結果は使わない
    ctx.hooks.filter("render_body", lambda html, kind: str(html).replace("<p>", '<p class="x">'))
    assert 'class="x"' in pages.render_text(ctx, "**同じ本文**", "comment")


def _blocking_render(started, release, result):
    def render():
        started.set()
        release.wait(5)
        return result
    return render


def _wait_for_waiters(cache, url, count):
    """後から来た要求が、描画中の結果を待つ状態に入るまで待つ。"""
    path = cache._file("ja", url)
    for _ in range(500):
        flight = cache._flights.get(path)
        if flight is not None and flight.waiters >= count:
            return
        time.sleep(0.01)
    raise AssertionError("waiter did not join")


def _in_thread(fn):
    box = {}
    thread = threading.Thread(target=lambda: box.setdefault("value", fn()))
    thread.start()
    return thread, box


def test_concurrent_requests_share_one_render(tmp_path):
    cache = PageCache(tmp_path, ["ja"])
    started, release = threading.Event(), threading.Event()
    leader, leader_box = _in_thread(
        lambda: cache.get_or_render("ja", "/p/1/", _blocking_render(started, release, "v1"))
    )
    started.wait(5)

    # 描画中に来た要求は描画せず、先の結果を待って受け取る
    calls = []
    waiter, waiter_box = _in_thread(
        lambda: cache.get_or_render("ja", "/p/1/", lambda: calls.append(1) or "other")
    )
    _wait_for_waiters(cache, "/p/1/", 1)
    release.set()
    leader.join(5), waiter.join(5)
    assert leader_box["value"] == waiter_box["value"] == b"v1" and calls == []
    assert (tmp_path / "ja" / "p" / "1" / "index.html").read_bytes() == b"v1"


def test_request_after_invalidation_renders_fresh(tmp_path):
    cache = PageCache(tmp_path, ["ja"])
    started, release = threading.Event(), threading.Event()
    leader, leader_box = _in_thread(
        lambda: cache.get_or_render("ja", "/p/1/", _blocking_render(started, release, "古い票数"))
    )
    started.wait(5)

    # 描画中に投票が入った。その後の要求(投票した本人の再表示)は古い結果を受け取らない
    cache.invalidate("/p/1/")
    fresh = cache.get_or_render("ja", "/p/1/", lambda: "新しい票数")
    assert fresh == "新しい票数".encode()
    release.set()
    leader.join(5)
    assert leader_box["value"] == "古い票数".encode()
    # 古い結果はディスクに残さない(新しい方が保存されている)
    assert (tmp_path / "ja" / "p" / "1" / "index.html").read_bytes() == "新しい票数".encode()


def test_other_pages_invalidation_does_not_block_saving(tmp_path):
    cache = PageCache(tmp_path, ["ja"])
    started, release = threading.Event(), threading.Event()
    leader, _ = _in_thread(
        lambda: cache.get_or_render("ja", "/p/1/", _blocking_render(started, release, "v1"))
    )
    started.wait(5)
    cache.invalidate("/p/2/")  # 別の提案への投票
    release.set()
    leader.join(5)
    # 以前は、どこかで無効化が起きるたびに保存を諦めていた
    assert (tmp_path / "ja" / "p" / "1" / "index.html").exists()

    started, release = threading.Event(), threading.Event()
    leader, _ = _in_thread(
        lambda: cache.get_or_render("ja", "/p/3/", _blocking_render(started, release, "v3"))
    )
    started.wait(5)
    cache.purge_all()  # 全体に関わる変更(投稿者名の変更など)は、どのページの保存も止める
    release.set()
    leader.join(5)
    assert not (tmp_path / "ja" / "p" / "3" / "index.html").exists()


def test_render_error_reaches_waiters(tmp_path):
    cache = PageCache(tmp_path, ["ja"])
    started, release = threading.Event(), threading.Event()

    def broken():
        started.set()
        release.wait(5)
        raise RuntimeError("描画失敗")

    errors = []

    def call(render):
        try:
            cache.get_or_render("ja", "/p/1/", render)
        except RuntimeError as exc:
            errors.append(str(exc))

    leader = threading.Thread(target=call, args=(broken,))
    leader.start()
    started.wait(5)
    waiter = threading.Thread(target=call, args=(lambda: "x",))
    waiter.start()
    _wait_for_waiters(cache, "/p/1/", 1)
    release.set()
    leader.join(5), waiter.join(5)
    assert errors == ["描画失敗", "描画失敗"]
    # 失敗の後は、次の要求が描き直せる
    assert cache.get_or_render("ja", "/p/1/", lambda: "ok") == b"ok"
