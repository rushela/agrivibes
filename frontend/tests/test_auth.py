"""Offline tests for Cognito Hosted UI OAuth 2.0 + PKCE, session isolation, expiry and logout."""

import base64
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import gradio as gr
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth
import settings
from api import client
from api.client import AgriVibeClient, AuthenticationRequired
from api.models import ChatReply, ThreadSummary
from handlers import chat, conversations


def make_id_token(claims: dict) -> str:
    """Builds an unsigned JWT-shaped string for mocked Cognito token endpoint responses."""
    header = base64.urlsafe_b64encode(b'{"alg":"RS256"}').rstrip(b"=").decode("ascii")
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode("utf-8")).rstrip(b"=").decode("ascii")
    return f"{header}.{payload}.sig"


@pytest.fixture
def cognito_env(monkeypatch):
    monkeypatch.setattr(settings, "COGNITO_DOMAIN", "https://agrivibe.auth.ap-southeast-1.amazoncognito.com")
    monkeypatch.setattr(settings, "COGNITO_APP_CLIENT_ID", "client-123")
    monkeypatch.setattr(settings, "COGNITO_APP_CLIENT_SECRET", None)
    monkeypatch.setattr(settings, "COGNITO_REDIRECT_URI", "https://agrivibe.example.com/auth/callback")
    monkeypatch.setattr(settings, "COGNITO_LOGOUT_URI", "https://agrivibe.example.com/")
    store = auth.SessionStore()
    monkeypatch.setattr(auth, "sessions", store)
    return store


def make_request(session_id: str | None = None, query_params: dict | None = None):
    cookies = {settings.SESSION_COOKIE_NAME: session_id} if session_id else {}
    return SimpleNamespace(cookies=cookies, query_params=query_params or {})


def test_oauth_login_callback_pkce_state_nonce_and_logout(cognito_env):
    captured = {}

    def token_handler(request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.read().decode("utf-8"))
        captured["form"] = {k: v[0] for k, v in form.items()}
        return httpx.Response(200, json={
            "access_token": "access-token-a",
            "id_token": make_id_token({
                "sub": "sub-farmer-a",
                "name": "Farmer A",
                "email": "a@example.com",
                "nonce": captured["nonce"],
            }),
            "expires_in": 3600,
        })

    web = FastAPI()
    auth.register_auth_routes(web, cognito_env, transport=httpx.MockTransport(token_handler))
    tc = TestClient(web, follow_redirects=False)

    # 1. Login redirects to Cognito Hosted UI with PKCE S256, state, and nonce.
    login_res = tc.get("/auth/login")
    assert login_res.status_code == 302
    loc = urlparse(login_res.headers["location"])
    params = {k: v[0] for k, v in parse_qs(loc.query).items()}
    assert loc.path == "/oauth2/authorize"
    assert params["response_type"] == "code"
    assert params["code_challenge_method"] == "S256"
    assert params["client_id"] == "client-123"
    assert params["redirect_uri"] == "https://agrivibe.example.com/auth/callback"
    captured["nonce"] = params["nonce"]
    state = params["state"]
    assert "httponly" in login_res.headers["set-cookie"].lower()

    # 2. Mismatched state is rejected (CSRF protection).
    tc.cookies.set(auth.OAUTH_STATE_COOKIE, state)
    bad_state = tc.get("/auth/callback?code=abc&state=wrong-state")
    assert bad_state.status_code == 400

    # 3. Valid callback exchanges code + PKCE verifier and sets HttpOnly Secure session cookie.
    cb = tc.get(f"/auth/callback?code=auth-code-1&state={state}")
    assert cb.status_code == 302
    assert cb.headers["location"] == "/"
    assert auth.pkce_s256(captured["form"]["code_verifier"]) == params["code_challenge"]
    assert captured["form"]["grant_type"] == "authorization_code"
    cookie_header = cb.headers["set-cookie"].lower()
    assert "httponly" in cookie_header and "secure" in cookie_header
    sid = cb.cookies[settings.SESSION_COOKIE_NAME]
    session = cognito_env.get_session(sid)
    assert session is not None and session.sub == "sub-farmer-a" and session.display_name == "Farmer A"

    # 4. Replaying the same callback state fails.
    tc.cookies.set(auth.OAUTH_STATE_COOKIE, state)
    replay = tc.get(f"/auth/callback?code=auth-code-1&state={state}")
    assert replay.status_code == 400

    # 5. Logout invalidates the server-side session and redirects to Cognito logout.
    tc.cookies.set(settings.SESSION_COOKIE_NAME, sid)
    logout = tc.get("/auth/logout")
    assert logout.status_code == 302
    assert "/logout?" in logout.headers["location"]
    assert cognito_env.get_session(sid) is None


def test_unauthenticated_user_sees_login_prompt_and_cannot_chat(cognito_env, monkeypatch):
    alert, msgs, tid, turns, header, threads, profile, composer = conversations.on_load(make_request())

    assert alert.visible is True
    assert "/auth/login" in alert.value
    assert msgs == [] and tid is None and turns == []
    assert profile.visible is False
    assert composer.interactive is False

    with pytest.raises(gr.Error, match="sign in"):
        chat.ask("Is my field stressed?", [], make_request())


def test_two_concurrent_farmer_sessions_are_isolated(cognito_env, monkeypatch):
    seen_tokens = []

    def handler(request: httpx.Request) -> httpx.Response:
        token = request.headers.get("authorization")
        seen_tokens.append((request.method, request.url.path, token))
        if request.url.path == "/chat":
            body = json.loads(request.read())
            assert "user_id" not in body  # authenticated mode never sends user_id
            owner = "A" if token == "Bearer token-a" else "B"
            return httpx.Response(200, json={
                "message": body["message"],
                "answer": f"Reply for {owner}",
                "tools_called": [],
                "thread_id": f"thread-{owner}",
            })
        if request.url.path == "/threads":
            owner = "A" if token == "Bearer token-a" else "B"
            return httpx.Response(200, json=[{
                "thread_id": f"thread-{owner}",
                "title": f"Chat {owner}",
                "updated_at": "2026-11-01T10:00:00Z",
                "turns": 1,
            }])
        return httpx.Response(200, json={"status": "ok"})

    monkeypatch.setattr(
        client, "agrivibe",
        AgriVibeClient("http://agrivibe.test", transport=httpx.MockTransport(handler), lesson2_user_id="farmer-001"),
    )

    sess_a = cognito_env.create_session(
        sub="sub-a", display_name="Farmer A", email="a@test", access_token="token-a", expires_in=300
    )
    sess_b = cognito_env.create_session(
        sub="sub-b", display_name="b@test.com", email="b@test.com", access_token="token-b", expires_in=300
    )

    _, chat_a, _, _, _, threads_a, profile_a, _ = conversations.on_load(make_request(sess_a.session_id))
    _, chat_b, _, _, _, threads_b, profile_b, _ = conversations.on_load(make_request(sess_b.session_id))
    assert "## Hello, Farmer" in chat_a["placeholder"]
    assert "## Hello, b&#64;test.com" in chat_b["placeholder"]
    assert "Farmer A" in profile_a.value and "sub-a" not in profile_a.value and "/auth/logout" in profile_a.value
    assert "b&#64;test.com" in profile_b.value and "sub-b" not in profile_b.value and "/auth/logout" in profile_b.value
    assert threads_a.choices == [("Chat A", "thread-A")]
    assert threads_b.choices == [("Chat B", "thread-B")]

    chat.answer("Hello from A", None, [], make_request(sess_a.session_id))
    chat.answer("Hello from B", None, [], make_request(sess_b.session_id))
    assert ("POST", "/chat", "Bearer token-a") in seen_tokens
    assert ("POST", "/chat", "Bearer token-b") in seen_tokens


def test_expired_session_and_backend_401_invalidate_session(cognito_env, monkeypatch):
    # 1. Expired session is rejected immediately without calling backend.
    expired = cognito_env.create_session(
        sub="sub-a", display_name="Farmer A", email=None, access_token="old", expires_in=1
    )
    expired.expires_at = 0.0
    assert cognito_env.get_session(expired.session_id) is None

    # 2. Backend 401 invalidates an active session and shows re-login error.
    active = cognito_env.create_session(
        sub="sub-a", display_name="Farmer A", email=None, access_token="revoked", expires_in=300
    )
    monkeypatch.setattr(
        client, "agrivibe",
        AgriVibeClient("http://agrivibe.test", transport=httpx.MockTransport(lambda req: httpx.Response(401))),
    )
    msgs, tid, *_ = chat.answer("Hi", "t-1", [], make_request(active.session_id))

    assert "sign in again" in msgs[-1]["content"].lower()
    assert tid is None
    assert cognito_env.get_session(active.session_id) is None


def test_loopback_host_mismatch_redirects_to_canonical_login_host(cognito_env, monkeypatch):
    monkeypatch.setattr(settings, "COGNITO_REDIRECT_URI", "http://127.0.0.1:7860/auth/callback")
    monkeypatch.setattr(settings, "COGNITO_LOGOUT_URI", "http://127.0.0.1:7860/")
    web = FastAPI()
    auth.register_auth_routes(web, cognito_env)

    # Visiting via localhost redirects to 127.0.0.1 before setting the state cookie.
    tc_local = TestClient(web, base_url="http://localhost:7860", follow_redirects=False)
    res = tc_local.get("/auth/login")
    assert res.status_code == 302
    assert res.headers["location"] == "http://127.0.0.1:7860/auth/login"
    assert auth.OAUTH_STATE_COOKIE not in res.cookies

    # Visiting on the canonical 127.0.0.1 host sets the non-Secure HttpOnly cookie and redirects to Cognito.
    tc_canonical = TestClient(web, base_url="http://127.0.0.1:7860", follow_redirects=False)
    res2 = tc_canonical.get("/auth/login")
    assert res2.status_code == 302
    assert "/oauth2/authorize?" in res2.headers["location"]
    cookie_header = res2.headers["set-cookie"].lower()
    assert "httponly" in cookie_header and "secure" not in cookie_header


def test_missing_cookie_and_expired_oauth_transaction_are_rejected(cognito_env):
    web = FastAPI()
    auth.register_auth_routes(web, cognito_env)
    tc = TestClient(web, follow_redirects=False)

    # 1. Missing state cookie is rejected clearly.
    missing = tc.get("/auth/callback?code=abc&state=some-state")
    assert missing.status_code == 400
    assert "missing authentication state cookie" in missing.json()["detail"].lower()

    # 2. Expired pending OAuth transaction is rejected even with matching cookie.
    pending = cognito_env.create_pending(ttl_seconds=1)
    pending.expires_at = 0.0
    tc.cookies.set(auth.OAUTH_STATE_COOKIE, pending.state)
    expired = tc.get(f"/auth/callback?code=abc&state={pending.state}")
    assert expired.status_code == 400
    assert "expired" in expired.json()["detail"].lower()
