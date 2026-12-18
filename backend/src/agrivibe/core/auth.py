"""Amazon Cognito JWT verification using JWKS public keys (RS256)."""

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import httpx
import jwt
from jwt.algorithms import RSAAlgorithm


@dataclass(frozen=True)
class AuthenticatedUser:
    """Verified farmer identity extracted from a Cognito JWT."""

    sub: str
    email: str | None = None
    name: str | None = None
    username: str | None = None


class AuthError(Exception):
    """Raised when a bearer token is missing, invalid, or cannot be verified."""

    def __init__(self, detail: str, status_code: int = 401):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


class CognitoVerifier:
    """Verifies Amazon Cognito RS256 access tokens against the User Pool's JWKS endpoint."""

    def __init__(
        self,
        region: str,
        user_pool_id: str,
        app_client_id: str,
        *,
        jwks_cache_seconds: int = 3600,
        min_refresh_interval_seconds: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        if not region or not user_pool_id or not app_client_id:
            raise ValueError("COGNITO_REGION, COGNITO_USER_POOL_ID, and COGNITO_APP_CLIENT_ID are required.")
        self.region = region
        self.user_pool_id = user_pool_id
        self.app_client_id = app_client_id
        self.issuer = f"https://cognito-idp.{region}.amazonaws.com/{user_pool_id}"
        self.jwks_url = f"{self.issuer}/.well-known/jwks.json"
        self.jwks_cache_seconds = jwks_cache_seconds
        self.min_refresh_interval_seconds = min_refresh_interval_seconds
        self._transport = transport
        self._keys: dict[str, Any] = {}
        self._fetched_at: float = 0.0
        self._lock = asyncio.Lock()

    async def _fetch_jwks(self) -> dict[str, Any]:
        """Fetches the User Pool's JWKS JSON and builds RSA public keys keyed by `kid`."""
        try:
            async with httpx.AsyncClient(timeout=10.0, transport=self._transport) as client:
                response = await client.get(self.jwks_url)
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise AuthError("Authentication service unavailable.", status_code=503) from error

        raw_keys = payload.get("keys") if isinstance(payload, dict) else None
        if not isinstance(raw_keys, list):
            raise AuthError("Authentication service returned an invalid JWKS response.", status_code=503)

        parsed: dict[str, Any] = {}
        for jwk in raw_keys:
            if not isinstance(jwk, dict) or not jwk.get("kid") or jwk.get("kty") != "RSA":
                continue
            try:
                parsed[jwk["kid"]] = RSAAlgorithm.from_jwk(jwk)
            except (ValueError, TypeError, jwt.PyJWTError):
                continue
        if not parsed:
            raise AuthError("Authentication service returned no usable signing keys.", status_code=503)
        return parsed

    async def _get_key(self, kid: str) -> Any:
        """Returns the RSA public key for `kid`, refreshing JWKS on expiry or key rotation."""
        now = time.monotonic()
        if kid in self._keys and (now - self._fetched_at) < self.jwks_cache_seconds:
            return self._keys[kid]

        async with self._lock:
            now = time.monotonic()
            expired = (now - self._fetched_at) >= self.jwks_cache_seconds
            can_refresh_for_rotation = kid not in self._keys and (
                self._fetched_at == 0.0 or (now - self._fetched_at) >= self.min_refresh_interval_seconds
            )
            if not self._keys or expired or can_refresh_for_rotation:
                self._keys = await self._fetch_jwks()
                self._fetched_at = time.monotonic()

        key = self._keys.get(kid)
        if key is None:
            raise AuthError("Unknown token signing key.")
        return key

    async def verify_token(self, token: str) -> AuthenticatedUser:
        """Verifies a Cognito access token and returns the authenticated user's `sub` and profile claims."""
        if not token or not token.strip():
            raise AuthError("Missing bearer token.")

        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as error:
            raise AuthError("Invalid token header.") from error

        if header.get("alg") != "RS256":
            raise AuthError("Unsupported token signing algorithm.")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise AuthError("Token header is missing key identifier.")

        public_key = await self._get_key(kid)

        try:
            claims = jwt.decode(
                token,
                key=public_key,
                algorithms=["RS256"],
                issuer=self.issuer,
                options={"require": ["exp", "sub", "iss"], "verify_aud": False},
            )
        except jwt.ExpiredSignatureError as error:
            raise AuthError("Token has expired.") from error
        except jwt.InvalidIssuerError as error:
            raise AuthError("Invalid token issuer.") from error
        except jwt.PyJWTError as error:
            raise AuthError("Invalid authentication token.") from error

        if claims.get("token_use") != "access":
            raise AuthError("Invalid token usage: access token required.")
        if claims.get("client_id") != self.app_client_id:
            raise AuthError("Invalid token client.")

        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub.strip():
            raise AuthError("Token is missing subject claim.")

        return AuthenticatedUser(
            sub=sub,
            email=claims.get("email"),
            name=claims.get("name"),
            username=claims.get("username") or claims.get("cognito:username"),
        )
