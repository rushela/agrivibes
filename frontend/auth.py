"""Amazon Cognito Hosted UI OAuth 2.0 (Authorization Code + PKCE S256) and server-side sessions."""

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse

import settings

OAUTH_STATE_COOKIE = "agrivibe_oauth_state"
PENDING_TTL_SECONDS = 300.0
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


@dataclass
class PendingAuth:
    """Short-lived server-side OAuth state, nonce and PKCE verifier for one login attempt."""

    state: str
    nonce: str
    code_verifier: str
    expires_at: float


@dataclass
class UserSession:
    """Server-side authenticated session for one farmer."""

    session_id: str
    sub: str
    display_name: str
    email: str | None
    access_token: str
    expires_at: float
    refresh_token: str | None = None

    def is_expired(self, now: float | None = None) -> bool:
        """True once the access token's expiry time has passed."""
        return (time.time() if now is None else now) >= self.expires_at


class SessionStore:
    """Thread-safe in-memory store for OAuth login states and authenticated user sessions."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, PendingAuth] = {}
        self._sessions: dict[str, UserSession] = {}

    def create_pending(self, ttl_seconds: float = PENDING_TTL_SECONDS) -> PendingAuth:
        """Creates a fresh state, nonce and PKCE verifier for one Cognito login redirect."""
        now = time.time()
        pending = PendingAuth(
            state=secrets.token_urlsafe(32),
            nonce=secrets.token_urlsafe(32),
            code_verifier=secrets.token_urlsafe(64),
            expires_at=now + ttl_seconds,
        )
        with self._lock:
            self._prune_locked(now)
            self._pending[pending.state] = pending
        return pending

    def consume_pending(self, state: str | None) -> PendingAuth | None:
        """Validates and consumes a pending OAuth state exactly once."""
        if not state:
            return None
        now = time.time()
        with self._lock:
            self._prune_locked(now)
            pending = self._pending.pop(state, None)
        if pending is None or pending.expires_at <= now:
            return None
        return pending

    def create_session(
        self,
        *,
        sub: str,
        display_name: str,
        email: str | None,
        access_token: str,
        expires_in: int,
        refresh_token: str | None = None,
    ) -> UserSession:
        """Creates a new unpredictable server-side session for an authenticated farmer."""
        now = time.time()
        session = UserSession(
            session_id=secrets.token_urlsafe(32),
            sub=sub,
            display_name=display_name,
            email=email,
            access_token=access_token,
            expires_at=now + max(int(expires_in), 1),
            refresh_token=refresh_token,
        )
        with self._lock:
            self._prune_locked(now)
            self._sessions[session.session_id] = session
        return session

    def get_session(self, session_id: str | None) -> UserSession | None:
        """Returns the session if it exists and is not expired; deletes expired sessions."""
        if not session_id:
            return None
        now = time.time()
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return None
            if session.is_expired(now):
                self._sessions.pop(session_id, None)
                return None
            return session

    def delete_session(self, session_id: str | None) -> None:
        """Invalidates one session on logout or token rejection."""
        if not session_id:
            return
        with self._lock:
            self._sessions.pop(session_id, None)

    def _prune_locked(self, now: float) -> None:
        self._pending = {k: v for k, v in self._pending.items() if v.expires_at > now}
        self._sessions = {k: v for k, v in self._sessions.items() if not v.is_expired(now)}


def pkce_s256(verifier: str) -> str:
    """Computes the RFC 7636 S256 PKCE code challenge from a code verifier."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def decode_id_token_claims(id_token: str) -> dict[str, Any]:
    """Reads claims from the OIDC ID token returned directly by Cognito's token endpoint."""
    parts = id_token.split(".")
    if len(parts) != 3:
        raise ValueError("Invalid ID token format.")
    padded = parts[1] + "=" * (-len(parts[1]) % 4)
    payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Invalid ID token payload.")
    return payload


def build_authorize_url(pending: PendingAuth) -> str:
    """Builds the Amazon Cognito Hosted UI /oauth2/authorize URL with PKCE S256, state and nonce."""
    params = {
        "response_type": "code",
        "client_id": settings.COGNITO_APP_CLIENT_ID,
        "redirect_uri": settings.COGNITO_REDIRECT_URI,
        "scope": settings.COGNITO_SCOPES,
        "state": pending.state,
        "nonce": pending.nonce,
        "code_challenge": pkce_s256(pending.code_verifier),
        "code_challenge_method": "S256",
    }
    return f"{settings.COGNITO_DOMAIN}/oauth2/authorize?{urlencode(params)}"


def build_logout_url() -> str:
    """Builds the Amazon Cognito Hosted UI /logout URL."""
    if not settings.cognito_configured() or not settings.COGNITO_LOGOUT_URI:
        return "/"
    params = {
        "client_id": settings.COGNITO_APP_CLIENT_ID,
        "logout_uri": settings.COGNITO_LOGOUT_URI,
    }
    return f"{settings.COGNITO_DOMAIN}/logout?{urlencode(params)}"


def exchange_code_for_tokens(
    code: str,
    code_verifier: str,
    *,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Exchanges an authorization code and PKCE verifier for tokens on the server side."""
    data = {
        "grant_type": "authorization_code",
        "client_id": settings.COGNITO_APP_CLIENT_ID,
        "code": code,
        "redirect_uri": settings.COGNITO_REDIRECT_URI,
        "code_verifier": code_verifier,
    }
    auth = (
        (settings.COGNITO_APP_CLIENT_ID, settings.COGNITO_APP_CLIENT_SECRET)
        if settings.COGNITO_APP_CLIENT_SECRET
        else None
    )
    with httpx.Client(timeout=15.0, transport=transport) as http:
        response = http.post(f"{settings.COGNITO_DOMAIN}/oauth2/token", data=data, auth=auth)
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, dict) or not payload.get("access_token") or not payload.get("id_token"):
        raise ValueError("Cognito token response is missing required tokens.")
    return payload


def session_from_request(request: Any, store: SessionStore | None = None) -> UserSession | None:
    """Looks up the active server-side session from the HttpOnly cookie on a Gradio or FastAPI request."""
    if request is None:
        return None
    cookies = getattr(request, "cookies", None)
    if not cookies:
        return None
    active_store = sessions if store is None else store
    return active_store.get_session(cookies.get(settings.SESSION_COOKIE_NAME))


def canonical_login_redirect(request: Request) -> str | None:
    """Returns the canonical /auth/login URL if a loopback host alias mismatches COGNITO_REDIRECT_URI.

    Browsers do not share cookies between `localhost` and `127.0.0.1`. Redirecting `/auth/login`
    to the exact loopback host in `COGNITO_REDIRECT_URI` ensures the OAuth state cookie is set on
    the same host that receives `/auth/callback`.
    """
    target = urlparse(settings.COGNITO_REDIRECT_URI)
    incoming = request.url
    if (
        incoming.hostname in LOOPBACK_HOSTS
        and target.hostname in LOOPBACK_HOSTS
        and incoming.hostname != target.hostname
    ):
        return f"{target.scheme}://{target.netloc}/auth/login"
    return None


def register_auth_routes(
    web_app: FastAPI,
    store: SessionStore,
    *,
    transport: httpx.BaseTransport | None = None,
) -> None:
    """Mounts /auth/login, /auth/callback and /auth/logout onto the frontend FastAPI app."""

    @web_app.get("/auth/login")
    def login(request: Request) -> RedirectResponse:
        if not settings.cognito_configured():
            raise HTTPException(
                503,
                "Cognito authentication is not configured. Set COGNITO_DOMAIN, COGNITO_APP_CLIENT_ID, "
                "and COGNITO_REDIRECT_URI.",
            )
        canonical_url = canonical_login_redirect(request)
        if canonical_url is not None:
            return RedirectResponse(canonical_url, status_code=302)
        pending = store.create_pending()
        response = RedirectResponse(build_authorize_url(pending), status_code=302)
        response.set_cookie(
            key=OAUTH_STATE_COOKIE,
            value=pending.state,
            max_age=int(PENDING_TTL_SECONDS),
            httponly=True,
            secure=settings.cookie_secure(),
            samesite="lax",
            path="/",
        )
        return response

    @web_app.get("/auth/callback")
    def callback(
        request: Request,
        code: str | None = None,
        state: str | None = None,
        error: str | None = None,
    ) -> RedirectResponse:
        if not settings.cognito_configured():
            raise HTTPException(503, "Cognito authentication is not configured.")
        if error:
            raise HTTPException(400, f"Authentication failed: {error}")
        if not code or not state:
            raise HTTPException(400, "Missing authorization code or state.")

        cookie_state = request.cookies.get(OAUTH_STATE_COOKIE) or ""
        if not cookie_state:
            raise HTTPException(
                400,
                "Missing authentication state cookie. Please start sign-in again from the configured app URL.",
            )
        if not hmac.compare_digest(cookie_state, state):
            raise HTTPException(400, "Invalid authentication state.")

        pending = store.consume_pending(state)
        if pending is None:
            raise HTTPException(400, "Authentication state is invalid or expired. Please sign in again.")

        try:
            tokens = exchange_code_for_tokens(code, pending.code_verifier, transport=transport)
            claims = decode_id_token_claims(tokens["id_token"])
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(502, "Could not complete sign-in with Cognito. Please try again.") from exc

        token_nonce = claims.get("nonce")
        if not isinstance(token_nonce, str) or not hmac.compare_digest(token_nonce, pending.nonce):
            raise HTTPException(400, "Invalid authentication nonce.")

        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub.strip():
            raise HTTPException(400, "ID token is missing subject claim.")

        email = claims.get("email") if isinstance(claims.get("email"), str) else None
        display_name = (
            claims.get("name")
            or claims.get("given_name")
            or email
            or claims.get("cognito:username")
            or "Farmer"
        )
        expires_in = int(tokens.get("expires_in", 3600))
        session = store.create_session(
            sub=sub,
            display_name=str(display_name),
            email=email,
            access_token=tokens["access_token"],
            expires_in=expires_in,
            refresh_token=tokens.get("refresh_token"),
        )

        response = RedirectResponse("/", status_code=302)
        response.delete_cookie(OAUTH_STATE_COOKIE, path="/")
        response.set_cookie(
            key=settings.SESSION_COOKIE_NAME,
            value=session.session_id,
            max_age=expires_in,
            httponly=True,
            secure=settings.cookie_secure(),
            samesite="lax",
            path="/",
        )
        return response

    @web_app.api_route("/auth/logout", methods=["GET", "POST"])
    def logout(request: Request) -> RedirectResponse:
        store.delete_session(request.cookies.get(settings.SESSION_COOKIE_NAME))
        response = RedirectResponse(build_logout_url(), status_code=302)
        response.delete_cookie(settings.SESSION_COOKIE_NAME, path="/")
        response.delete_cookie(OAUTH_STATE_COOKIE, path="/")
        return response


# Server-side session store shared across requests on this frontend instance.
sessions = SessionStore()
