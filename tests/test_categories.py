"""カテゴリ: 既定カテゴリ、追加・変更・削除、カテゴリを選んだ状態での提案。"""

from sqlalchemy import select

from conftest import post
from litevoteboard.models import Category, Proposal


def _categories(app):
    with app.state.ctx.Session() as s:
        return [(c.slug, c.name, c.is_default) for c in s.scalars(select(Category).order_by(Category.id))]


def _category_of(app, proposal_id):
    with app.state.ctx.Session() as s:
        return s.get(Proposal, proposal_id).category.slug


def test_default_category_is_created(app, alice):
    assert _categories(app) == [("general", "一般", True)]
    # 何も選ばずに投稿すると既定のカテゴリに入る
    post(alice, "/submit", title="カテゴリ指定なし", body="x")
    assert _category_of(app, 1) == "general"
    assert "カテゴリ指定なし" in alice.get("/c/general/").text


def test_submit_from_category_page(app, admin):
    post(admin, "/admin/category", slug="ui", name="画面")
    page = admin.get("/c/ui/").text
    assert 'href="/submit?category=ui"' in page  # 「このカテゴリに提案する」とヘッダーのボタン

    form = admin.get("/submit?category=ui").text
    assert '<option value="2" selected>' in form
    assert '<option value="1" selected>' in admin.get("/submit").text  # 既定のカテゴリ
    assert '<option value="1" selected>' in admin.get("/submit?category=nope").text

    post(admin, "/submit", title="画面についての提案", body="x", category="2")
    assert _category_of(app, 1) == "ui"
    # 提案の詳細ページからの「提案する」も同じカテゴリになる
    assert 'href="/submit?category=ui"' in admin.get("/p/1/").text


def test_admin_manages_categories(app, admin):
    post(admin, "/admin/category", slug="ui", name="画面")
    post(admin, "/submit", title="画面についての提案", body="x", category="2")

    r = post(admin, "/admin/category", action="update", id="2", name="UI", position="0")
    assert r.status_code == 303
    assert _categories(app)[1] == ("ui", "UI", False)
    assert admin.get("/admin").text.index("UI") < admin.get("/admin").text.index("一般")

    assert post(admin, "/admin/category", action="update", id="2", name="").status_code == 400

    # 既定のカテゴリは削除できない
    assert post(admin, "/admin/category", action="delete", id="1").status_code == 400

    post(admin, "/admin/category", action="default", id="2")
    assert [c[2] for c in _categories(app)] == [False, True]
    assert '<option value="2" selected>' in admin.get("/submit").text

    # 削除すると提案は既定のカテゴリへ移る
    post(admin, "/admin/category", action="default", id="1")
    assert post(admin, "/admin/category", action="delete", id="2").status_code == 303
    assert [c[0] for c in _categories(app)] == ["general"]
    assert _category_of(app, 1) == "general"
    assert admin.get("/c/ui/").status_code == 404


def test_unknown_category_is_rejected(admin):
    assert post(admin, "/submit", title="存在しないカテゴリ", body="x", category="99").status_code == 400


def test_non_admin_cannot_manage_categories(app, alice):
    assert post(alice, "/admin/category", slug="ui", name="画面").status_code == 404
    assert post(alice, "/admin/category", action="delete", id="1").status_code == 404
    assert post(alice, "/admin/category", action="update", id="1", name="乗っ取り").status_code == 404
    assert _categories(app) == [("general", "一般", True)]
