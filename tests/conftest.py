import pytest
from starlette.testclient import TestClient

from litevoteboard import services
from litevoteboard.app import create_app
from litevoteboard.config import Settings


def make_app(tmp_path, **overrides):
    settings = Settings(
        data_dir=tmp_path,
        secret_key="test-secret-key-test-secret-key-test",
        list_purge_interval=0,  # テストでは一覧も即時に作り直す
        **overrides,
    )
    return create_app(settings)


@pytest.fixture
def app(tmp_path):
    return make_app(tmp_path)


@pytest.fixture
def ctx(app):
    return app.state.ctx


@pytest.fixture
def client(app):
    with TestClient(app, follow_redirects=False) as c:
        yield c


def post(client, url, **data):
    return client.post(url, data=data)


@pytest.fixture
def alice(client):
    """登録済み・ログイン済みのクライアント。"""
    res = post(client, "/register", username="alice", password="correct horse")
    assert res.status_code == 303
    return client


@pytest.fixture
def proposal(alice):
    res = post(alice, "/submit", title="ダークモード対応", body="夜でも見やすく", tags="ui, 改善")
    assert res.status_code == 303
    return res.headers["location"]  # /p/1/


@pytest.fixture
def admin(alice, ctx):
    services.promote(ctx, "alice")
    return alice
