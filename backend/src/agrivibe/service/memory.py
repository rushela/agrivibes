from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.store.base import BaseStore

PAGE_SIZE = 100


async def delete_farmer_memory(
    store: BaseStore,
    user_id: str,
    checkpointer: BaseCheckpointSaver | None = None,
    keep_thread_id: str | None = None,
) -> int:
    """Deletes everything the store holds for one farmer, and the farmer's threads.

    Args:
        store: The long-term memory store.
        user_id: The farmer whose items under ("farmers", user_id) are deleted.
        checkpointer: Where the threads are saved. None leaves the thread checkpoints alone.
        keep_thread_id: A thread to keep, checkpoint and index entry both (the one the farmer is typing in).

    Returns:
        How many saved facts were deleted. Threads are not counted.

    Raises:
        ValueError: If `user_id` is empty, longer than 100 characters or contains whitespace.
    """
    if not user_id or len(user_id) > 100 or any(char.isspace() for char in user_id):
        raise ValueError("user_id must be 1-100 characters with no whitespace")
    deleted = 0
    while items := await store.asearch(("farmers", user_id), limit=PAGE_SIZE):
        for item in items:
            await store.adelete(item.namespace, item.key)
        deleted += len(items)
    # The thread index ("threads", user_id) -> thread ids. Read it all first, because a kept thread stays in it.
    thread_ids: list[str] = []
    while items := await store.asearch(("threads", user_id), limit=PAGE_SIZE, offset=len(thread_ids)):
        thread_ids.extend(item.key for item in items)
    for thread_id in thread_ids:
        if thread_id == keep_thread_id:
            continue
        if checkpointer is not None:
            await checkpointer.adelete_thread(thread_id)
        await store.adelete(("threads", user_id), thread_id)
    return deleted
