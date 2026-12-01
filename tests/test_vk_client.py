import httpx
import pytest
import respx

from crosspost.vk.client import VKClient


@pytest.mark.asyncio
async def test_get_wall_posts():
    token = "test-token"
    api_version = "5.199"

    with respx.mock(base_url="https://api.vk.com") as router:
        route = router.get("/method/wall.get").mock(
            return_value=httpx.Response(
                200,
                json={
                    "response": {
                        "count": 1,
                        "items": [
                            {
                                "id": 123,
                                "text": "Тестовая запись",
                                "date": 1700000000,
                            }
                        ],
                    }
                },
            )
        )

        async with VKClient(token=token, api_version=api_version) as vk:
            posts = await vk.get_wall_posts(owner_id=-123456, count=10)

        assert route.called

        request = route.calls.last.request
        assert request.url.params["owner_id"] == "-123456"
        assert request.url.params["count"] == "10"
        assert request.url.params["offset"] == "0"
        assert request.url.params["access_token"] == token
        assert request.url.params["v"] == api_version

        assert len(posts) == 1
        assert posts[0]["id"] == 123
        assert posts[0]["text"] == "Тестовая запись"


@pytest.mark.asyncio
async def test_get_wall_posts_since_paginates_and_stops_before_older_posts():
    token = "test-token"
    api_version = "5.199"

    def wall_get(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["offset"])
        pages = {
            0: [
                {"id": 138, "date": 100, "is_pinned": 1, "text": "pinned"},
                {"id": 4, "date": 400, "text": "newest"},
                {"id": 3, "date": 300, "text": "new"},
            ],
            3: [
                {"id": 2, "date": 200, "text": "on boundary"},
                {"id": 1, "date": 199, "text": "older"},
            ],
        }
        return httpx.Response(
            200,
            json={"response": {"count": 3, "items": pages[offset]}},
        )

    with respx.mock(base_url="https://api.vk.com") as router:
        route = router.get("/method/wall.get").mock(side_effect=wall_get)

        async with VKClient(token=token, api_version=api_version) as vk:
            posts = await vk.get_wall_posts_since(
                owner_id=-123456,
                since_timestamp=200,
                count=3,
            )

        assert [post["id"] for post in posts] == [4, 3, 2]
        assert all(call.request.url.params["count"] == "3" for call in route.calls)
        assert [int(call.request.url.params["offset"]) for call in route.calls] == [
            0,
            3,
        ]



@pytest.mark.asyncio
async def test_get_wall_posts_rejects_count_over_vk_limit():
    async with VKClient(token="test-token", api_version="5.199") as vk:
        with pytest.raises(ValueError, match="count must be between 1 and 100"):
            await vk.get_wall_posts(owner_id=-123456, count=101)
