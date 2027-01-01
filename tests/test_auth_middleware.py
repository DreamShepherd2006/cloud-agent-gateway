"""`ForceAuthMiddleware`（hf_staging）default-deny 回归测试。

锁定两件事：
1. `/webui/bootstrap` 不再对匿名访客放行 —— 它会签发 `nbwt_` token，
   旧版写在 `public_paths` 里属 fail-open（任何新增的 `/webui/*` 路由都会
   继承同一放行）。
2. 显式白名单（`public_paths` + `SQUAD_TOKEN_AUTH_PATHS`）与 `/assets`、`/brand`
   仍然放行，已登录会话可以正常透传到下游。

中间件只依赖 `public_paths` / `SQUAD_TOKEN_AUTH_PATHS` 两个类属性，因此用
`object.__new__` 构造平台实例，绕开 OAuth / squad_config 等重依赖。
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from starlette.applications import Starlette
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from cloud_agent_gateway.platforms.hf_staging import HFStagingPlatform

CALLS: list[str] = []


def _platform() -> HFStagingPlatform:
    return object.__new__(HFStagingPlatform)


class _TestPlatform(HFStagingPlatform):
    """子类只为测试用的会话注入路由开一个白名单口子（其余与线上一致）。"""

    @property
    def public_paths(self) -> list[str]:
        return list(super().public_paths) + ["/__test_login"]


async def _bootstrap(request):
    CALLS.append("/webui/bootstrap")
    return JSONResponse({"token": "nbwt_test", "ws_path": "/ws"})


async def _login(request):
    CALLS.append("/login")
    return JSONResponse({"ok": True})


async def _health(request):
    CALLS.append("/health")
    return JSONResponse({"status": "ok"})


async def _relay(request):
    CALLS.append("/api/squad/relay")
    return JSONResponse({"ok": True})


async def _sessions(request):
    CALLS.append("/api/squad/sessions")
    return JSONResponse({"ok": True})


async def _test_login(request):
    request.session["user"] = {"username": "DreamShepherd2006"}
    return JSONResponse({"logged_in": True})


def _client(platform: HFStagingPlatform | None = None) -> TestClient:
    platform = platform or object.__new__(_TestPlatform)
    routes = [
        Route("/webui/bootstrap", _bootstrap),
        Route("/login", _login, name="login"),
        Route("/health", _health),
        Route("/api/squad/relay", _relay, methods=["POST"]),
        Route("/api/squad/sessions", _sessions),
        Route("/__test_login", _test_login),
    ]
    app = Starlette(routes=routes)
    # 顺序与 gatekeeper_routes.py 一致：先加鉴权中间件，后加 SessionMiddleware
    # （Starlette 中后加的在外层，鉴权中间件需要先拿到 request.session）。
    app.add_middleware(platform.create_auth_middleware())
    app.add_middleware(SessionMiddleware, secret_key="test-secret")
    return TestClient(app)


def setup_function(_func):
    CALLS.clear()


def test_webui_bootstrap_not_in_public_paths():
    assert "/webui/bootstrap" not in _platform().public_paths


def test_anonymous_bootstrap_redirects_to_login():
    r = _client().get("/webui/bootstrap", follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"] == "https://testserver/login"
    assert CALLS == []  # 不得落到下游（不签发 nbwt_ token）


def test_anonymous_bootstrap_with_query_string_still_redirected():
    r = _client().get("/webui/bootstrap?force=1", follow_redirects=False)
    assert r.status_code == 307
    assert CALLS == []


def test_logged_in_bootstrap_passes_through():
    client = _client()
    assert client.get("/__test_login").status_code == 200
    r = client.get("/webui/bootstrap")
    assert r.status_code == 200
    assert r.json()["token"] == "nbwt_test"
    assert CALLS == ["/webui/bootstrap"]


def test_public_paths_stay_open():
    client = _client()
    assert client.get("/health").status_code == 200
    assert client.get("/login").status_code == 200


def test_squad_token_auth_paths_stay_open():
    r = _client().post("/api/squad/relay")
    assert r.status_code == 200
    assert CALLS == ["/api/squad/relay"]


def test_squad_sessions_require_login():
    r = _client().get("/api/squad/sessions", follow_redirects=False)
    assert r.status_code == 307
    assert CALLS == []
