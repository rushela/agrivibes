import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from langgraph.store.base import BaseStore

from agrivibe.config import Settings
from agrivibe.core.auth import AuthenticatedUser, AuthError
from agrivibe.dependencies import get_cognito_verifier, get_current_user, get_memory_store, get_settings
from agrivibe.service.memory import delete_farmer_memory

router = APIRouter(tags=["memory"])


@router.delete("/memory", status_code=status.HTTP_204_NO_CONTENT)
async def delete_my_memory(
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[BaseStore, Depends(get_memory_store)],
) -> None:
    """Deletes everything AgriVibe remembers about the authenticated farmer: saved facts and all threads."""
    try:
        await delete_farmer_memory(store, user.sub, getattr(request.app.state, "checkpointer", None))
    except ValueError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error)) from error


@router.delete("/memory/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_memory(
    user_id: str,
    request: Request,
    store: Annotated[BaseStore, Depends(get_memory_store)],
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
    x_api_key: Annotated[str | None, Header()] = None,
) -> None:
    """Deletes everything AgriVibe remembers about one farmer: their saved facts and their threads.

    Allows either (a) an admin call with a valid `X-API-Key` when `ADMIN_API_KEY` is configured, or
    (b) an authenticated farmer deleting their own memory (`Authorization: Bearer <token>` whose `sub`
    matches `user_id`). Unauthenticated or cross-user calls are refused with 401 or 403.
    """
    admin_authorized = settings.admin_api_key is not None and hmac.compare_digest(
        (x_api_key or "").encode(), settings.admin_api_key.get_secret_value().encode()
    )
    if not admin_authorized:
        # Check whether get_current_user was overridden (e.g. tests) or verify the Cognito Bearer token.
        override = request.app.dependency_overrides.get(get_current_user)
        if override is not None:
            user = override()
            if hasattr(user, "__await__"):
                user = await user
        else:
            if not authorization:
                raise HTTPException(
                    status.HTTP_401_UNAUTHORIZED,
                    "Authentication required.",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            scheme, _, token = authorization.partition(" ")
            if scheme.lower() != "bearer" or not token.strip():
                raise HTTPException(
                    status.HTTP_401_UNAUTHORIZED,
                    "Invalid Authorization header.",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            verifier_override = request.app.dependency_overrides.get(get_cognito_verifier)
            verifier = verifier_override() if verifier_override is not None else get_cognito_verifier(settings)
            try:
                user = await verifier.verify_token(token.strip())
            except AuthError as error:
                headers = {"WWW-Authenticate": "Bearer"} if error.status_code == 401 else None
                raise HTTPException(error.status_code, error.detail, headers=headers) from error
        if user.sub != user_id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Cannot delete another user's memory.")

    try:
        await delete_farmer_memory(store, user_id, getattr(request.app.state, "checkpointer", None))
    except ValueError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error)) from error
