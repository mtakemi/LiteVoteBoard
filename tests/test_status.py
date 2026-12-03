"""提案の状態(受付中・検討中・対応予定・対応済み・見送り)。"""

import re

from conftest import make_app, post
from sqlalchemy import text

from litevoteboard import services
from litevoteboard.db import init_db
from litevoteboard.models import Proposal


def _titles(html):
    return re.findall(r'<a class="title" href="/p/\d+/">([^<]*)</a>', html)


def test_new_proposal_is_open(alice, proposal):
    page = alice.get("/p/1/").text
    assert 'class="status status-open">受付中<' in page
    assert "状態の履歴" not in page
    # 一覧では「受付中」の札を出さない
    assert "status-open" not in alice.get("/").text


def test_admin_changes_status_with_note(admin, proposal):
    res = post(admin, "/admin/status", id="1", status="planned", note="来月の改修で対応します")
    assert res.status_code == 303 and res.headers["location"] == "/p/1/"
    page = admin.get("/p/1/").text
    assert 'status-planned">対応予定<' in page
    assert "状態の履歴" in page and "来月の改修で対応します" in page
    assert 'status-planned">対応予定<' in admin.get("/").text


def test_only_admin_can_change_status(alice, proposal):
    assert post(alice, "/admin/status", id="1", status="done").status_code == 404
    assert 'status-open"' in alice.get("/p/1/").text


def test_invalid_or_unchanged_status(admin, proposal):
    assert post(admin, "/admin/status", id="1", status="bogus").status_code == 400
    assert post(admin, "/admin/status", id="1", status="open").status_code == 400
    assert post(admin, "/admin/status", id="1", status="done", note="x" * 1001).status_code == 400
    assert post(admin, "/admin/status", id="99", status="done").status_code == 404


def test_note_is_escaped(admin, proposal):
    post(admin, "/admin/status", id="1", status="reviewing", note="<script>alert(1)</script>")
    page = admin.get("/p/1/").text
    assert "<script>alert(1)" not in page and "&lt;script&gt;alert(1)" in page


def test_closed_proposal_moves_list_and_stops_votes(admin, proposal):
    post(admin, "/admin/status", id="1", status="done", note="")
    assert _titles(admin.get("/").text) == []
    assert _titles(admin.get("/closed/").text) == ["ダークモード対応"]
    page = admin.get("/p/1/").text
    assert "投票は締め切られています" in page and 'class="up" title="賛成" disabled' in page
    res = post(admin, "/p/1/vote", value="1")
    assert res.status_code == 400 and "投票は締め切られています" in res.text

    # 戻せば投票できる
    post(admin, "/admin/status", id="1", status="open")
    assert post(admin, "/p/1/vote", value="1").status_code == 303
    assert _titles(admin.get("/").text) == ["ダークモード対応"]


def test_history_keeps_order_and_event(admin, proposal, ctx):
    seen = []
    ctx.hooks.on("status_changed")(lambda **kw: seen.append((kw["old_status"], kw["new_status"])))
    post(admin, "/admin/status", id="1", status="reviewing")
    post(admin, "/admin/status", id="1", status="declined", note="予算が足りません")
    page = admin.get("/p/1/").text
    history = page[page.index("状態の履歴"):]
    assert history.index("検討中") < history.index("見送り") < history.index("予算が足りません")
    assert seen == [("open", "reviewing"), ("reviewing", "declined")]


def test_old_database_gets_columns(tmp_path):
    app = make_app(tmp_path)
    ctx = app.state.ctx
    uid = services.register(ctx, "alice", "correct horse").id
    pid = services.create_proposal(ctx, uid, "古い提案", "本文", None, "")
    services.add_comment(ctx, uid, pid, "コメント")
    # 列を足す前のDBを再現する
    with ctx.engine.begin() as conn:
        for name in ("ix_proposals_status", "ix_proposals_activity", "ix_proposals_comments"):
            conn.execute(text(f"DROP INDEX {name}"))
        conn.execute(text("ALTER TABLE proposals DROP COLUMN status"))
        conn.execute(text("ALTER TABLE proposals DROP COLUMN last_activity_at"))
    init_db(ctx.engine)
    with ctx.Session() as s:
        p = s.get(Proposal, pid)
        assert p.status == "open"
        last_comment = s.execute(text("SELECT MAX(created_at) FROM comments")).scalar()
        assert str(p.last_activity_at) == str(last_comment)
    with ctx.engine.connect() as conn:
        names = {r[1] for r in conn.execute(text("PRAGMA index_list(proposals)"))}
    assert {"ix_proposals_status", "ix_proposals_activity"} <= names
