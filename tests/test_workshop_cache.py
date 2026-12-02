import json

from app.main import LIST_CACHE


async def test_the_last_workshop_list_is_kept_for_support(client):
    r = await client.get("/api/workshops")
    assert r.status_code == 200
    assert json.loads(LIST_CACHE.read_text()) == r.json()
