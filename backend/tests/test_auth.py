"""Offline security tests for Cognito RS256 JWT verification and multi-farmer API isolation."""

import asyncio
import json
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from langchain_core.messages import AIMessage

from agrivibe.core.auth import AuthError, CognitoVerifier
from agrivibe.dependencies import get_cognito_verifier, get_memory_store, get_settings
from agrivibe.main import app
from tests.test_chat import use_orchestrator

REGION = "ap-southeast-1"
POOL_ID = "ap-southeast-1_testPool"
CLIENT_ID = "test-app-client-id"
ISSUER = f"https://cognito-idp.{REGION}.amazonaws.com/{POOL_ID}"


def make_rsa_keypair(kid: str):
    """Generates a test RSA keypair and its public JWK representation."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk["kid"] = kid
    jwk["use"] = "sig"
    jwk["alg"] = "RS256"
    return private_key, jwk


def mint_token(private_key, kid: str, **overrides) -> str:
    """Signs a Cognito-shaped RS256 JWT for offline tests."""
    now = int(time.time())
    claims = {
        "sub": "sub-farmer-a",
        "iss": ISSUER,
        "client_id": CLIENT_ID,
        "token_use": "access",
        "exp": now + 300,
        "iat": now,
        "username": "farmer_a",
    }
    claims.update(overrides)
    return jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": kid})


def jwks_transport(keys_provider):
    """Creates an httpx.MockTransport serving a dynamic JWKS response."""
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        result = keys_provider(calls["count"])
        if isinstance(result, Exception):
            raise result
        if isinstance(result, httpx.Response):
            return result
        return httpx.Response(200, json={"keys": result})

    return httpx.MockTransport(handler), calls


# --- Unit tests for CognitoVerifier (JWT & JWKS) ---


def test_valid_cognito_access_token_is_accepted():
    priv, jwk = make_rsa_keypair("key-1")
    transport, calls = jwks_transport(lambda _: [jwk])
    verifier = CognitoVerifier(REGION, POOL_ID, CLIENT_ID, transport=transport)
    token = mint_token(priv, "key-1", sub="sub-123", username="nimal")

    user = asyncio.run(verifier.verify_token(token))
    user_cached = asyncio.run(verifier.verify_token(token))

    assert user.sub == "sub-123"
    assert user_cached.sub == "sub-123"
    assert calls["count"] == 1  # JWKS was cached


def test_invalid_signature_is_rejected():
    priv_good, jwk_good = make_rsa_keypair("key-1")
    priv_bad, _ = make_rsa_keypair("key-1")
    transport, _ = jwks_transport(lambda _: [jwk_good])
    verifier = CognitoVerifier(REGION, POOL_ID, CLIENT_ID, transport=transport)
    forged = mint_token(priv_bad, "key-1")

    with pytest.raises(AuthError) as exc:
        asyncio.run(verifier.verify_token(forged))
    assert exc.value.status_code == 401


def test_expired_token_is_rejected():
    priv, jwk = make_rsa_keypair("key-1")
    transport, _ = jwks_transport(lambda _: [jwk])
    verifier = CognitoVerifier(REGION, POOL_ID, CLIENT_ID, transport=transport)
    expired = mint_token(priv, "key-1", exp=int(time.time()) - 10)

    with pytest.raises(AuthError, match="expired"):
        asyncio.run(verifier.verify_token(expired))


def test_invalid_issuer_is_rejected():
    priv, jwk = make_rsa_keypair("key-1")
    transport, _ = jwks_transport(lambda _: [jwk])
    verifier = CognitoVerifier(REGION, POOL_ID, CLIENT_ID, transport=transport)
    bad = mint_token(priv, "key-1", iss="https://cognito-idp.us-east-1.amazonaws.com/wrong")

    with pytest.raises(AuthError, match="issuer"):
        asyncio.run(verifier.verify_token(bad))


def test_invalid_client_id_is_rejected():
    priv, jwk = make_rsa_keypair("key-1")
    transport, _ = jwks_transport(lambda _: [jwk])
    verifier = CognitoVerifier(REGION, POOL_ID, CLIENT_ID, transport=transport)
    bad = mint_token(priv, "key-1", client_id="other-client")

    with pytest.raises(AuthError, match="client"):
        asyncio.run(verifier.verify_token(bad))


def test_id_token_rejected_where_access_token_is_required():
    priv, jwk = make_rsa_keypair("key-1")
    transport, _ = jwks_transport(lambda _: [jwk])
    verifier = CognitoVerifier(REGION, POOL_ID, CLIENT_ID, transport=transport)
    id_token = mint_token(priv, "key-1", token_use="id", aud=CLIENT_ID)

    with pytest.raises(AuthError, match="token usage"):
        asyncio.run(verifier.verify_token(id_token))


def test_unknown_signing_key_is_rejected():
    priv, jwk = make_rsa_keypair("key-1")
    transport, _ = jwks_transport(lambda _: [jwk])
    verifier = CognitoVerifier(REGION, POOL_ID, CLIENT_ID, min_refresh_interval_seconds=0, transport=transport)
    token = mint_token(priv, "unknown-kid")

    with pytest.raises(AuthError, match="Unknown"):
        asyncio.run(verifier.verify_token(token))


def test_jwks_unavailable_fails_closed():
    priv, _ = make_rsa_keypair("key-1")
    transport, _ = jwks_transport(lambda _: httpx.ConnectError("unreachable"))
    verifier = CognitoVerifier(REGION, POOL_ID, CLIENT_ID, transport=transport)
    token = mint_token(priv, "key-1")

    with pytest.raises(AuthError) as exc:
        asyncio.run(verifier.verify_token(token))
    assert exc.value.status_code == 503


def test_key_rotation_refreshes_jwks_and_accepts_new_key():
    priv1, jwk1 = make_rsa_keypair("key-1")
    priv2, jwk2 = make_rsa_keypair("key-2")
    transport, calls = jwks_transport(lambda n: [jwk1] if n == 1 else [jwk1, jwk2])
    verifier = CognitoVerifier(REGION, POOL_ID, CLIENT_ID, min_refresh_interval_seconds=0, transport=transport)

    assert asyncio.run(verifier.verify_token(mint_token(priv1, "key-1"))).sub == "sub-farmer-a"
    assert asyncio.run(verifier.verify_token(mint_token(priv2, "key-2", sub="sub-farmer-b"))).sub == "sub-farmer-b"
    assert calls["count"] == 2


# --- End-to-end API authentication & multi-farmer isolation ---


def test_endpoints_reject_missing_and_invalid_tokens(client, vector_store):
    priv, jwk = make_rsa_keypair("key-1")
    transport, _ = jwks_transport(lambda _: [jwk])
    verifier = CognitoVerifier(REGION, POOL_ID, CLIENT_ID, transport=transport)
    agent, _ = use_orchestrator(vector_store)
    app.dependency_overrides[get_cognito_verifier] = lambda: verifier
    app.dependency_overrides[get_memory_store] = lambda: agent.store
    app.dependency_overrides[get_settings] = lambda: get_settings().model_copy(update={"admin_api_key": None})

    assert client.post("/chat", json={"message": "Hi"}).status_code == 401
    assert client.get("/threads").status_code == 401
    assert client.delete("/threads/any-thread").status_code == 401
    assert client.delete("/memory").status_code == 401
    assert client.delete("/memory/sub-farmer-a").status_code == 401
    assert client.get("/threads", headers={"Authorization": "Bearer not-a-jwt"}).status_code == 401
    assert client.get("/health").status_code == 200  # health check stays public


def test_two_farmers_are_strictly_isolated_across_chat_threads_and_memory(client, vector_store):
    priv, jwk = make_rsa_keypair("key-1")
    transport, _ = jwks_transport(lambda _: [jwk])
    verifier = CognitoVerifier(REGION, POOL_ID, CLIENT_ID, transport=transport)
    agent, _ = use_orchestrator(
        vector_store,
        orchestrator=[
            AIMessage(content="Hello Farmer A."),
            AIMessage(content="Hello Farmer B."),
        ],
    )
    app.dependency_overrides[get_cognito_verifier] = lambda: verifier
    app.dependency_overrides[get_memory_store] = lambda: agent.store
    app.dependency_overrides[get_settings] = lambda: get_settings().model_copy(update={"admin_api_key": None})
    app.state.checkpointer = agent.checkpointer

    headers_a = {"Authorization": f"Bearer {mint_token(priv, 'key-1', sub='sub-farmer-a')}"}
    headers_b = {"Authorization": f"Bearer {mint_token(priv, 'key-1', sub='sub-farmer-b')}"}

    try:
        # Both farmers chat and save facts under their own Cognito sub.
        res_a = client.post("/chat", json={"message": "Farmer A question"}, headers=headers_a)
        res_b = client.post("/chat", json={"message": "Farmer B question"}, headers=headers_b)
        assert res_a.status_code == 200 and res_b.status_code == 200
        thread_a = res_a.json()["thread_id"]
        thread_b = res_b.json()["thread_id"]
        assert res_a.json()["user_id"] == "sub-farmer-a"
        assert res_b.json()["user_id"] == "sub-farmer-b"

        asyncio.run(agent.store.aput(("farmers", "sub-farmer-a"), "farm", {"variety": "Bg 300"}))
        asyncio.run(agent.store.aput(("farmers", "sub-farmer-b"), "farm", {"variety": "Bg 352"}))

        # Forged user_id in POST /chat body is rejected.
        forged_chat = client.post(
            "/chat", json={"message": "Spoof", "user_id": "sub-farmer-a"}, headers=headers_b
        )
        assert forged_chat.status_code == 403

        # Farmer B cannot continue Farmer A's thread_id.
        hijack = client.post(
            "/chat", json={"message": "Hijack", "thread_id": thread_a}, headers=headers_b
        )
        assert hijack.status_code == 403

        # Listing threads returns only each farmer's own threads.
        assert [t["thread_id"] for t in client.get("/threads", headers=headers_a).json()] == [thread_a]
        assert [t["thread_id"] for t in client.get("/threads", headers=headers_b).json()] == [thread_b]

        # Farmer B cannot read or delete Farmer A's thread.
        assert client.get(f"/threads/{thread_a}", headers=headers_b).status_code == 404
        assert client.delete(f"/threads/{thread_a}", headers=headers_b).status_code == 404
        assert client.get(f"/threads/sub-farmer-a/{thread_a}", headers=headers_b).status_code == 403
        assert client.delete(f"/threads/sub-farmer-a/{thread_a}", headers=headers_b).status_code == 403

        # Farmer B cannot delete Farmer A's memory.
        assert client.delete("/memory/sub-farmer-a", headers=headers_b).status_code == 403
        assert agent.store.get(("farmers", "sub-farmer-a"), "farm").value == {"variety": "Bg 300"}

        # Farmer B deleting their own memory leaves Farmer A completely untouched.
        assert client.delete("/memory", headers=headers_b).status_code == 204
        assert agent.store.get(("farmers", "sub-farmer-b"), "farm") is None
        assert agent.store.get(("farmers", "sub-farmer-a"), "farm").value == {"variety": "Bg 300"}
        assert [t["thread_id"] for t in client.get("/threads", headers=headers_a).json()] == [thread_a]
    finally:
        del app.state.checkpointer
