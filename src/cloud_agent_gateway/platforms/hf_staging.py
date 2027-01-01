"""
HF Staging Platform — Hugging Face Spaces with OAuth proxy.

- OAuth: authlib + HF OIDC (standard flow)
- Config: environment variables only (HF Secrets)
- Routes: /login /auth /logout (standard, no /api/* prefix needed on HF Staging)

Used by: DreamShepherd2006/Nanobot-Staging
"""

from __future__ import annotations

import datetime
import json
import os
import secrets
import sys

import httpx

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.config import Config as StarletteConfig
from starlette.middleware.base import BaseHTTPMiddleware
from authlib.integrations.starlette_client import OAuth

from cloud_agent_gateway.platforms.base import CloudPlatformProtocol as PlatformProtocol
from cloud_agent_gateway.platforms._credentials import read_oauth_json
from cloud_agent_gateway.session_secret import resolve_session_secret

# ── Local logging (mirrors gatekeeper for now — will deduplicate later) ──
def _log(msg: str) -> None:
    ts = datetime.datetime.now().strftime("%H:%M:%S")
    print(f"[GATEKEEPER] [{ts}] {msg}", file=sys.stderr)
    sys.stderr.flush()


def _html_page(title: str, body_html: str) -> HTMLResponse:
    """Return a styled debug/success HTML page."""
    return HTMLResponse(
        "<!DOCTYPE html>\n"
        '<html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>" + title + "</title>"
        '<style>'
        '  *{margin:0;padding:0;box-sizing:border-box}'
        '  body{display:flex;align-items:center;justify-content:center;'
        '       min-height:100vh;font-family:-apple-system,sans-serif;'
        '       background:#0b0f19;color:#e2e8f0}'
        '  .card{text-align:center;padding:2rem;max-width:420px}'
        '  h1{font-size:1.25rem;margin-bottom:.5rem}'
        '  p{color:#94a3b8;font-size:.875rem;margin-bottom:.5rem;}'
        '  strong{color:#fbbf24}'
        '  details{text-align:left;margin-top:.75rem}'
        '  pre{white-space:pre-wrap;word-break:break-all}'
        '</style></head><body>'
        '<div class="card">'
        + body_html
        + "</div></body></html>"
    )


class HFStagingPlatform(PlatformProtocol):
    """HF Spaces Staging platform — standard HF OIDC, env-var config."""

    name = "hf-staging"

    # ── Internal state ──
    _oauth: OAuth | None = None
    _commander_whitelist: list[str] = []
    _user_agent_map: dict[str, str] = {}
    _webui_agent: str = "neo"
    _squad_roster: dict = {}

    def __init__(self) -> None:
        self.refresh_config()

    # ═══════════════════════════════════════════════════════════
    # Config refresh (called by gatekeeper when roster changes)
    # ═══════════════════════════════════════════════════════════

    def refresh_config(self, *, webui_agent: str = "", squad_roster: dict | None = None) -> None:
        """Reload config.  File-first via squad_config_loader, env-var fallback."""
        if webui_agent:
            self._webui_agent = webui_agent
        if squad_roster is not None:
            self._squad_roster = squad_roster

        from nanobot_legion.squad_config_loader import get_commander_whitelist, get_user_agent_map
        self._commander_whitelist = get_commander_whitelist()
        self._user_agent_map = get_user_agent_map()

    # ═══════════════════════════════════════════════════════════
    # OAuth
    # ═══════════════════════════════════════════════════════════

    def register_oauth(self) -> OAuth:
        starlette_config = StarletteConfig(environ=os.environ)
        self._oauth = OAuth(starlette_config)
        cid, cs = read_oauth_json()
        _log(f"🔑 OAuth CLIENT_ID prefix: {cid[:4]}... (len={len(cid)}), SECRET={'SET' if cs else 'MISSING'}")
        try:
            self._oauth.register(
                name="huggingface",
                client_id=cid,
                client_secret=cs,
                server_metadata_url="https://huggingface.co/.well-known/openid-configuration",
                client_kwargs={"scope": "openid profile"},
            )
            _log(f"✅ OAuth registered — hasattr huggingface: {hasattr(self._oauth, 'huggingface')}")
        except Exception as e:
            _log(f"❌ OAuth register FAILED: {type(e).__name__}: {e}")
        return self._oauth

    @property
    def login_route_path(self) -> str:
        return "/login"

    @property
    def callback_route_path(self) -> str:
        return "/auth/callback"

    async def exchange_token(self, request: Request) -> dict | None:
        """Manual OAuth token exchange — bypasses authlib state-based CSRF.

        authlib's ``authorize_access_token`` relies on a session cookie to
        store/verify the ``state`` parameter.  This cookie is dropped or
        corrupted by the HF reverse-proxy chain, causing 100 % CSRF mismatches.

        Using manual ``httpx`` HTTP calls (mirroring the proven ModelScope
        implementation) eliminates the cookie dependency entirely.
        """
        code = request.query_params.get("code")
        if not code:
            _log("⚠️ No authorisation code in callback")
            return None

        client_id, client_secret = read_oauth_json()
        redirect_uri = str(request.url_for("auth")).replace("http://", "https://")

        async with httpx.AsyncClient(timeout=15) as http:
            # Step 1 — exchange code for access token
            token_resp = await http.post(
                "https://huggingface.co/oauth/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "redirect_uri": redirect_uri,
                },
                headers={"Accept": "application/json"},
            )
            if token_resp.status_code != 200:
                _log(f"⚠️ Token exchange failed: {token_resp.text[:200]}")
                return None

            token_data = token_resp.json()
            access_token = token_data.get("access_token")
            if not access_token:
                _log(f"⚠️ No access_token in response: {token_data}")
                return None

            # Step 2 — fetch userinfo
            user_resp = await http.get(
                "https://huggingface.co/oauth/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if user_resp.status_code != 200:
                _log(f"⚠️ Userinfo failed: {user_resp.text[:200]}")
                return None

            return {"userinfo": user_resp.json(), "access_token": access_token}



    # ═══════════════════════════════════════════════════════════
    # Authorisation
    # ═══════════════════════════════════════════════════════════

    def get_commander_whitelist(self) -> list[str]:
        return self._commander_whitelist

    def get_user_agent_map(self) -> dict[str, str]:
        return self._user_agent_map

    def get_agent_for_user(self, username: str) -> str:
        """Resolve which agent a user should be routed to.

        Commander → WEBUI_AGENT
        Mapped user  → their assigned agent (via USER_AGENT_MAP)
        Unauthorised  → "" (caller must reject)
        """
        if not username or username == "Unknown":
            return ""
        if username in self._commander_whitelist:
            return self._webui_agent
        agent = self._user_agent_map.get(username, "").lower()
        if agent and agent in self._squad_roster:
            return agent
        return ""

    def is_commander(self, session_user) -> bool:
        if not session_user:
            return False
        username = "Unknown"
        if isinstance(session_user, dict):
            username = self.extract_username(session_user)
        elif isinstance(session_user, str):
            username = session_user
        return username in self._commander_whitelist



    def check_relay_permission(self, sender: str, target: str) -> bool:
        """Validate relay authorisation.

        Commander → always allowed.
        Member → allowed only if target is their own mapped agent.
        """
        effective = sender.lower()
        # Reverse lookup: agent name → username
        agent_to_user: dict[str, str] = {}
        for uname, agent in self._user_agent_map.items():
            if isinstance(agent, str):
                agent_to_user[agent.lower()] = uname.lower()
        if effective in agent_to_user:
            effective = agent_to_user[effective]

        whitelist_lower = [w.lower() for w in self._commander_whitelist]
        if effective in whitelist_lower:
            return True

        if effective in self._user_agent_map:
            agent = self._user_agent_map.get(effective)
            if isinstance(agent, str):
                return agent.lower() == target.lower()
        return False

    # ═══════════════════════════════════════════════════════════
    # Routing
    # ═══════════════════════════════════════════════════════════

    @property
    def public_paths(self) -> list[str]:
        # 注意：`/webui/bootstrap` 不在白名单里——它会签发 `nbwt_` token，
        # 必须要求已登录会话（匿名访问会被重定向到 /login）。遗留的放行会
        # 让将来新增的 /webui/* 路由默认对外可见（fail-open）。
        return ["/login", "/auth/callback", "/health", "/logout"]

    # 匿名可访问但**自带鉴权**的 /api/squad 端点（default-deny 的显式白名单）。
    # 这些 handler 自己校验 X-Squad-Token（缺失/不匹配即 401），调用方是
    # 跨空间 relay（squad_bridge_cross）或本地 push_tasks，没有浏览器会话。
    # 其余 /api/squad/*（sessions 等）一律走 session 登录检查。
    SQUAD_TOKEN_AUTH_PATHS: tuple[str, ...] = (
        "/api/squad/relay",
        "/api/squad/tasks",
    )

    def create_auth_middleware(self) -> BaseHTTPMiddleware:
        platform = self  # capture for closure

        class ForceAuthMiddleware(BaseHTTPMiddleware):
            async def dispatch(self, request: Request, call_next):
                path = request.url.path
                if not request.session.get("user"):
                    # default-deny：不再整段放行 /api/squad 前缀，
                    # 只放行显式列举的 public_paths 与自带 token 鉴权的端点。
                    is_public = (
                        any(path == p for p in platform.public_paths)
                        or path in platform.SQUAD_TOKEN_AUTH_PATHS
                        or path.startswith("/assets")
                        or path.startswith("/brand")
                    )
                    if not is_public:
                        login_url = str(request.url_for("login")).replace("http://", "https://")
                        return RedirectResponse(url=login_url)
                return await call_next(request)

        return ForceAuthMiddleware

    def register_routes(self, app: FastAPI) -> None:

        @app.get(self.login_route_path)
        async def login(request: Request):
            request.session.clear()
            redirect_uri = str(request.url_for("auth")).replace("http://", "https://")
            client_id, _ = read_oauth_json()
            state = secrets.token_urlsafe(32)
            request.session["oauth_state"] = state
            auth_url = (
                f"https://huggingface.co/oauth/authorize"
                f"?response_type=code"
                f"&client_id={client_id}"
                f"&state={state}"
                f"&redirect_uri={redirect_uri}"
                f"&scope=openid+profile"
            )
            return _html_page(
                "Sign in to Legion Commander",
                '<style>'
                '  a{display:inline-block;padding:.75rem 2rem;'
                '    background:#3b82f6;color:#fff;text-decoration:none;'
                '    border-radius:8px;font-weight:600;font-size:.875rem}'
                '  a:hover{background:#2563eb}'
                '</style>'
                '<h1>Sign in to Legion Commander</h1>'
                '<p style="margin-bottom:1.5rem">'
                'You will be redirected to Hugging Face in a new tab</p>'
                f'<a href="{auth_url}" target="_blank">'
                'Sign in with Hugging Face \u2197</a>'
            )

        @app.get(self.callback_route_path)
        async def auth(request: Request):
            # state validation: new-tab flow means session cookie may not be
            # available here.  Accept any non-empty state as basic CSRF guard.
            received_state = request.query_params.get("state", "")
            if not received_state:
                _log("OAuth callback missing state param")
                return _html_page(
                    "\u274c Missing State",
                    "<p>OAuth state parameter is missing.</p>"
                    "<p>Please try signing in again.</p>",
                )

            code = request.query_params.get("code")
            error = request.query_params.get("error", "")
            error_desc = request.query_params.get("error_description", "")
            if error:
                _log(f"OAuth callback error: {error} — {error_desc}")
                return _html_page(
                    "\u274c OAuth Error",
                    f'<p>{error}</p><p style="font-size:.75rem">{error_desc}</p>',
                )
            if not code:
                _log("No authorization code in callback")
                return _html_page(
                    "\u26a0\ufe0f No Code",
                    "<p>No authorization code was received.</p>"
                    "<p>Please try signing in again.</p>",
                )
            token = await self.exchange_token(request)
            if not token:
                _log("Token exchange returned None — redirecting to /login")
                return _html_page(
                    "\u26a0\ufe0f Token Exchange Failed",
                    "<p>Unable to exchange authorization code for a token.</p>"
                    "<p>This may be a temporary issue. Please try again.</p>"
                    "<details style='margin-top:1rem;font-size:.75rem;color:#94a3b8'>"
                    f"<summary>Debug</summary><pre>code={code[:8]}...</pre></details>",
                )
            userinfo = await self.fetch_userinfo(token)
            if not userinfo:
                _log("Userinfo fetch returned None")
                return _html_page(
                    "\u26a0\ufe0f User Info Missing",
                    "<p>Failed to retrieve account info.</p>",
                )
            request.session["user"] = userinfo
            name = userinfo.get("preferred_username") or userinfo.get("username") or "user"
            _log(f"✅ OAuth success — signed in as {name}")
            # Redirect to the space root.  The Set-Cookie from the session
            # write survives the redirect, and the user lands directly on
            # our WebUI (outside any iframe).  This avoids the third-party
            # cookie blocking that breaks auth inside the HF Spaces wrapper.
            return RedirectResponse(url="/", status_code=302)

        @app.get("/logout")
        async def logout(request: Request):
            request.session.clear()
            return RedirectResponse(url="/")

    # ═══════════════════════════════════════════════════════════
    # Lifecycle
    # ═══════════════════════════════════════════════════════════

    async def startup(self) -> None:
        """No special startup steps for HF Staging."""
        pass

    # ── WS identity injection ─────────────────────────────────



    # instance_path() inherited from base (reads data_root from squad_config.json)

    @property
    def session_kwargs(self) -> dict:
        return {
            "secret_key": resolve_session_secret(),
            "https_only": True,
            "same_site": "none",
        }

    # ═══════════════════════════════════════════════════════════
    # Entrypoint setup (called by entrypoint.sh via platform_setup.py)
    # ═══════════════════════════════════════════════════════════

    @staticmethod
    def setup() -> str:
        """Map platform-specific relay token → SQUAD_RELAY_TOKEN.

        HF Space Variables may not be inherited by all child processes.
        This ensures the relay token is available to gatekeeper.

        New convention: SQUAD_RELAY_TOKEN_HF_NanobotStaging
        Legacy fallback: SQUAD_RELAY_TOKEN
        """
        for hf_key in ("SQUAD_RELAY_TOKEN_HF_NanobotStaging",
                       "SQUAD_RELAY_TOKEN"):
            if os.environ.get(hf_key) and not os.environ.get("SQUAD_RELAY_TOKEN"):
                tok = os.environ[hf_key]
                os.environ["SQUAD_RELAY_TOKEN"] = tok
                _log(f"   🔑 SQUAD_RELAY_TOKEN mapped from {hf_key}")
                return f"export SQUAD_RELAY_TOKEN='{tok}'"
        _log("   ⚠️ No relay token found (HF keys not set)")
        return ""

    # ── Header stripping ───────────────────────────────────────

    @property
    def stripped_inbound_headers(self) -> list[str]:
        """HF Spaces does not strip Authorization; session cookies need
        ``same_site=none`` to survive cross-origin iframe embedding."""
        return []  # HF Spaces preserves headers internally


# ── PlatformSpec registration (data-driven — mirrors ProviderSpec) ──

from cloud_agent_gateway.platforms.base import PlatformSpec  # PlatformProtocol imported at top

PLATFORM_SPEC = PlatformSpec(
    name="hf-staging",
    display_name="HF Staging",
    detect_env="HF_SPACE",
    detect_env_alt="SPACE_ID",
    module=".hf_staging",
    priority=20,
)
