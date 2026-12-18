from langgraph.store.base import BaseStore

PAGE_SIZE = 100


async def delete_farmer_memory(store: BaseStore, user_id: str) -> int:
    """Deletes everything the store holds for one farmer.

    Args:
        store: The long-term memory store.
        user_id: The farmer whose items under ("farmers", user_id) are deleted.

    Returns:
        How many items were deleted.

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
    return deleted
