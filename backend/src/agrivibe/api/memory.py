import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from langgraph.store.base import BaseStore

from agrivibe.config import Settings
from agrivibe.dependencies import get_memory_store, get_settings
from agrivibe.service.memory import delete_farmer_memory

router = APIRouter(tags=["memory"])


@router.delete("/memory/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_memory(
    user_id: str,
    request: Request,
    store: Annotated[BaseStore, Depends(get_memory_store)],
    settings: Annotated[Settings, Depends(get_settings)],
    x_api_key: Annotated[str | None, Header()] = None,
) -> None:
    """Deletes everything AgriVibe remembers about one farmer: their saved facts and their threads.

    When ADMIN_API_KEY is set, the `X-API-Key` header must match it, otherwise the call is
    refused with 401. When ADMIN_API_KEY is not set, the call is allowed without a key.
    """
    if settings.admin_api_key is not None and not hmac.compare_digest(
        (x_api_key or "").encode(), settings.admin_api_key.get_secret_value().encode()
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or missing X-API-Key")
    try:
        await delete_farmer_memory(store, user_id, getattr(request.app.state, "checkpointer", None))
    except ValueError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error)) from error
