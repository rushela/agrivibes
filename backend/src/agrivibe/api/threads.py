"""Endpoints for listing, reading and deleting individual farmer conversations."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from langgraph.store.base import BaseStore

from agrivibe.dependencies import get_memory_store
from agrivibe.models.threads import Thread, ThreadSummary
from agrivibe.service.threads import delete_thread, get_thread, list_threads

router = APIRouter(tags=["threads"])


@router.get("/threads/{user_id}")
async def list_user_threads(
    user_id: str,
    store: Annotated[BaseStore, Depends(get_memory_store)],
) -> list[ThreadSummary]:
    """Lists a farmer's conversations, most recently updated first."""
    try:
        return await list_threads(store, user_id)
    except ValueError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error)) from error


@router.get("/threads/{user_id}/{thread_id}")
async def get_user_thread(
    user_id: str,
    thread_id: str,
    request: Request,
    store: Annotated[BaseStore, Depends(get_memory_store)],
) -> Thread:
    """Returns one conversation and its message history for this farmer."""
    checkpointer = getattr(request.app.state, "checkpointer", None)
    try:
        thread = await get_thread(store, checkpointer, user_id, thread_id)
    except ValueError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error)) from error
    if thread is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
    return thread


@router.delete("/threads/{user_id}/{thread_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user_thread(
    user_id: str,
    thread_id: str,
    request: Request,
    store: Annotated[BaseStore, Depends(get_memory_store)],
) -> None:
    """Deletes one conversation belonging to this farmer without touching their saved farm facts."""
    checkpointer = getattr(request.app.state, "checkpointer", None)
    try:
        deleted = await delete_thread(store, checkpointer, user_id, thread_id)
    except ValueError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error)) from error
    if not deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found.")
