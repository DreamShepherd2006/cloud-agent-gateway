"""modelscope_squad 鉴权中间件 default-deny 回归测试。

锁定四件事：
1. `/api/squad/*` 前缀不再整体放行 —— 未登录访问 `/api/squad/sessions`
   与任何未来新增的 `/api/squad/*` 路由一律 307 → `/api/squad/auth/login`。
2. 显式白名单（`public_paths` + `SQUAD_TOKEN_AUTH_PATHS`）仍然放行：
   `/health`、`/`（登录卡片页，用户拍板方案 A）、`/api/squad/auth/login`、
   `/api/squad/auth/callback`、`/api/squad/relay`、`/api/squad/tasks`。
3. `_guess_username` 已删除：不再信任 `x-forwarded-user` 头，也不再给匿名
   访客写 `guest` session（旧版是 fail-open 的无签名身份伪造面）。
4. 已登录会话照常透传到下游。

中间件只依赖 `public_paths` / `SQUAD_TOKEN_AUTH_PATHS` / `login_route_path`，
因此用 `object.__new__` 构造平台实例，绕开 OAuth / squad_config 等重依赖。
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

from cloud_agent_gateway.platforms.modelscope_squad import ModelScopePlatform

CALLS: list[str] = []

LOGIN_PATH = "/api/squad/auth/login"


def _platform() -> ModelScopePlatform:
    return object.__new__(ModelScopePlatform)


async def _login(request):
    CALLS.append(LOGIN_PATH)
    return JSONResponse({"ok": True})


async def _callback(request):
    CALLS.append("/api/squad/auth/callback")
    return JSONResponse({"ok": True})


async def _health(request):
    CALLS.append("/health")
    return JSONResponse({"status": "ok"})


async def _index(request):
    CALLS.append("/")
    return JSONResponse({"card": True})


async def _relay(request):
    CALLS.append("/api/squad/relay")
    return JSONResponse({"ok": True})


async def _tasks(request):
    CALLS.append("/api/squad/tasks")
    return JSONResponse({"ok": True})


async def _sessions(request):
    CALLS.append("/api/squad/sessions")
    return JSONResponse({"ok": True})


async def _new_squad_endpoint(request):
    CALLS.append("/api/squad/newthing")
    return JSONResponse({"ok": True})


async def _other(request):
    CALLS.append("/other")
    return JSONResponse({"ok": True})


class _TestPlatform(ModelScopePlatform):
    """子类只为测试用的会话注入路由开一个白名单口子（其余与线上一致）。"""

    @property
    def public_paths(self) -> list[str]:
        return list(super().public_paths) + ["/__test_login"]


async def _test_login(request):
    request.session["user"] = {"username": "DreamShepherd2006"}
    return JSONResponse({"logged_in": True})


def _client() -> TestClient:
    platform = object.__new__(_TestPlatform)
    routes = [
        Route(LOGIN_PATH, _login),
        Route("/api/squad/auth/callback", _callback),
        Route("/health", _health),
        Route("/", _index),
        Route("/api/squad/relay", _relay, methods=["POST"]),
        Route("/api/squad/tasks", _tasks),
        Route("/api/squad/sessions", _sessions),
        Route("/api/squad/newthing", _new_squad_endpoint),
        Route("/other", _other),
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


def test_public_paths_whitelist():
    p = _platform()
    assert p.public_paths == [
        "/health",
        "/api/squad/auth/login",
        "/api/squad/auth/callback",
        "/",
    ]
    assert "/api/squad/sessions" not in p.public_paths
    assert p.SQUAD_TOKEN_AUTH_PATHS == ("/api/squad/relay", "/api/squad/tasks")


def test_anonymous_sessions_redirect_to_login():
    r = _client().get("/api/squad/sessions", follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"] == LOGIN_PATH
    assert CALLS == []  # 不得落到下游


def test_anonymous_new_squad_path_redirected():
    """default-deny：未来新增的 /api/squad/* 路由不会默认公开。"""
    r = _client().get("/api/squad/newthing", follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"] == LOGIN_PATH
    assert CALLS == []


def test_anonymous_other_path_redirected():
    r = _client().get("/other", follow_redirects=False)
    assert r.status_code == 307
    assert CALLS == []


def test_anonymous_index_keeps_login_card():
    """方案 A：`/` 放行，登录卡片页对匿名可见。"""
    r = _client().get("/", follow_redirects=False)
    assert r.status_code == 200
    assert CALLS == ["/"]


def test_public_paths_stay_open():
    client = _client()
    assert client.get("/health").status_code == 200
    assert client.get(LOGIN_PATH).status_code == 200
    assert client.get("/api/squad/auth/callback").status_code == 200


def test_squad_token_auth_paths_stay_open():
    client = _client()
    assert client.post("/api/squad/relay").status_code == 200
    assert client.get("/api/squad/tasks").status_code == 200
    assert CALLS == ["/api/squad/relay", "/api/squad/tasks"]


def test_logged_in_session_passes_through():
    client = _client()
    assert client.get("/__test_login").status_code == 200
    r = client.get("/api/squad/sessions")
    assert r.status_code == 200
    assert CALLS == ["/api/squad/sessions"]


def test_forwarded_user_header_not_trusted():
    """删掉 _guess_username 后，x-forwarded-user 不能把匿名请求变成已登录。"""
    assert not hasattr(_platform(), "_guess_username")
    client = _client()
    r = client.get(
        "/api/squad/sessions",
        headers={"x-forwarded-user": "DreamShepherd2006"},
        follow_redirects=False,
    )
    assert r.status_code == 307
    assert CALLS == []
