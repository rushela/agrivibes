from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from agrivibe.core.auth import AuthenticatedUser
from agrivibe.dependencies import get_chat_service, get_current_user
from agrivibe.models.chat import ChatRequest, ChatResponse
from agrivibe.service.chatting import ChatService

router = APIRouter(tags=["agents"])


@router.post("/chat")
async def chat(
    request: ChatRequest,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    service: Annotated[ChatService, Depends(get_chat_service)],
) -> ChatResponse:
    """Chat with AgriVibe. Farmer identity comes from the verified Cognito token, never the request body."""
    if request.user_id is not None and request.user_id != user.sub:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "User identity mismatch.")
    try:
        return await service.chat(request.message, user.sub, request.thread_id)
    except PermissionError as error:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(error)) from error
