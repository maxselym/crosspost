import httpx


class VKClient:
    BASE_URL = "https://api.vk.com/method/"
    MAX_WALL_COUNT = 100

    def __init__(
        self,
        token: str,
        api_version: str,
        timeout: float = 15.0,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=self.BASE_URL,
            timeout=timeout,
        )
        self._token = token
        self._api_version = api_version

    async def get_wall_posts(
        self,
        owner_id: int,
        count: int = 10,
        offset: int = 0,
    ) -> list[dict]:
        if not 1 <= count <= self.MAX_WALL_COUNT:
            raise ValueError(f"count must be between 1 and {self.MAX_WALL_COUNT}")
        if offset < 0:
            raise ValueError("offset must not be negative")

        response = await self._client.get(
            "wall.get",
            params={
                "owner_id": owner_id,
                "count": count,
                "offset": offset,
                "access_token": self._token,
                "v": self._api_version,
            },
        )

        response.raise_for_status()
        data = response.json()

        if "error" in data:
            error = data["error"]
            code = error.get("error_code", "unknown")
            message = error.get("error_msg", "Unknown VK API error")
            raise RuntimeError(f"VK API error {code}: {message}")

        return data["response"]["items"]

    async def get_wall_posts_since(
        self,
        owner_id: int,
        since_timestamp: int,
        count: int = MAX_WALL_COUNT,
    ) -> list[dict]:
        """
        Загружает записи стены страницами от новых к старым.

        Загрузка прекращается, когда встречается запись старше since_timestamp.
        Предполагается стандартный порядок wall.get: новые записи первыми.
        """
        if not 1 <= count <= self.MAX_WALL_COUNT:
            raise ValueError(f"count must be between 1 and {self.MAX_WALL_COUNT}")

        posts: list[dict] = []
        offset = 0

        while True:
            page = await self.get_wall_posts(
                owner_id=owner_id,
                count=count,
                offset=offset,
            )

            if not page:
                break

            for post in page:
                if "date" not in post:
                    raise RuntimeError("VK wall.get returned a post without date")

                post_date = int(post["date"])

                # Закреплённая запись не участвует
                # в проверке хронологической границы.
                if post.get("is_pinned", 0):
                    if post_date >= since_timestamp:
                        posts.append(post)
                    continue

                if post_date < since_timestamp:
                    return posts

                posts.append(post)

            if len(page) < count:
                break

            offset += len(page)

        return posts

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "VKClient":
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()
