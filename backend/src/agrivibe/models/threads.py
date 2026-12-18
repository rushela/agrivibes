"""Bodies for GET /threads and GET /threads/{user_id}/{thread_id}."""

from datetime import datetime

from pydantic import BaseModel, Field

from agrivibe.models.chat import Finding


class ThreadSummary(BaseModel):
    """One conversation belonging to a farmer, shown in the sidebar list."""

    thread_id: str
    title: str
    created_at: datetime
    updated_at: datetime
    turns: int = 0


class ThreadTurn(BaseModel):
    """One question and answer restored from a conversation's checkpoint."""

    message: str
    answer: str
    tools_called: list[str] = Field(default_factory=list)
    requirements: dict[str, str] | None = None
    findings: dict[str, Finding] = Field(default_factory=dict)


class Thread(ThreadSummary):
    """One conversation with its message history, oldest turn first."""

    history: list[ThreadTurn] = Field(default_factory=list)
