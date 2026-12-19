import asyncio

import pytest
from langgraph.store.memory import InMemoryStore
from pydantic import SecretStr

from agrivibe.dependencies import get_memory_store, get_settings
from agrivibe.main import app
from agrivibe.service.memory import delete_farmer_memory


@pytest.fixture
def store(client):
    store = InMemoryStore()
    asyncio.run(store.aput(("farmers", "farmer-101"), "farm", {"field_id": "SL-PADDY-MINNERIYA"}))
    asyncio.run(store.aput(("farmers", "farmer-102"), "farm", {"field_id": "SL-PADDY-POOR"}))
    app.dependency_overrides[get_memory_store] = lambda: store
    return store


def with_admin_key(key):
    settings = get_settings().model_copy(update={"admin_api_key": SecretStr(key) if key else None})
    app.dependency_overrides[get_settings] = lambda: settings


def test_delete_removes_only_that_farmer(client, store):
    with_admin_key(None)

    response = client.delete("/memory/farmer-101")

    assert response.status_code == 204
    assert store.get(("farmers", "farmer-101"), "farm") is None
    assert store.get(("farmers", "farmer-102"), "farm") is not None


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}])
def test_the_guard_refuses_a_missing_or_wrong_key(client, store, headers):
    with_admin_key("secret")

    response = client.delete("/memory/farmer-101", headers=headers)

    assert response.status_code == 401
    assert store.get(("farmers", "farmer-101"), "farm") is not None


def test_the_guard_accepts_the_right_key(client, store):
    with_admin_key("secret")

    response = client.delete("/memory/farmer-101", headers={"X-API-Key": "secret"})

    assert response.status_code == 204
    assert store.get(("farmers", "farmer-101"), "farm") is None


def test_an_invalid_user_id_is_rejected():
    with pytest.raises(ValueError):
        asyncio.run(delete_farmer_memory(InMemoryStore(), "bad id"))


def test_delete_empty_farmer_succeeds_with_204(client, store):
    with_admin_key(None)

    response = client.delete("/memory/farmer-never-seen")

    assert response.status_code == 204
    assert store.get(("farmers", "farmer-101"), "farm") is not None
