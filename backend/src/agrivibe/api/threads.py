"""Endpoints for listing, reading and deleting individual authenticated farmer conversations."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from langgraph.store.base import BaseStore

from agrivibe.core.auth import AuthenticatedUser
from agrivibe.dependencies import get_current_user, get_memory_store
from agrivibe.models.threads import Thread, ThreadSummary
from agrivibe.service.threads import delete_thread, get_thread, list_threads

router = APIRouter(tags=["threads"])


@router.get("/threads")
async def list_my_threads(
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[BaseStore, Depends(get_memory_store)],
) -> list[ThreadSummary]:
    """Lists the authenticated farmer's conversations, most recently updated first."""
    try:
        return await list_threads(store, user.sub)
    except ValueError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error)) from error


@router.get("/threads/{thread_id}")
async def get_my_thread(
    thread_id: str,
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[BaseStore, Depends(get_memory_store)],
) -> Thread:
    """Returns one conversation and its message history belonging to the authenticated farmer."""
    checkpointer = getattr(request.app.state, "checkpointer", None)
    try:
        thread = await get_thread(store, checkpointer, user.sub, thread_id)
    except ValueError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error)) from error
    if thread is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    return thread


@router.delete("/threads/{thread_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_my_thread(
    thread_id: str,
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[BaseStore, Depends(get_memory_store)],
) -> None:
    """Deletes one conversation belonging to the authenticated farmer without touching their saved facts."""
    checkpointer = getattr(request.app.state, "checkpointer", None)
    try:
        deleted = await delete_thread(store, checkpointer, user.sub, thread_id)
    except ValueError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error)) from error
    if not deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")


@router.get("/threads/{user_id}/{thread_id}")
async def get_user_thread(
    user_id: str,
    thread_id: str,
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[BaseStore, Depends(get_memory_store)],
) -> Thread:
    """Compatibility route: requires `user_id` to match the authenticated farmer's `sub`."""
    if user_id != user.sub:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "User identity mismatch.")
    return await get_my_thread(thread_id, request, user, store)


@router.delete("/threads/{user_id}/{thread_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user_thread(
    user_id: str,
    thread_id: str,
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[BaseStore, Depends(get_memory_store)],
) -> None:
    """Compatibility route: requires `user_id` to match the authenticated farmer's `sub`."""
    if user_id != user.sub:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "User identity mismatch.")
    await delete_my_thread(thread_id, request, user, store)
