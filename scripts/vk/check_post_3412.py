import asyncio
import sqlite3
from datetime import datetime
from pathlib import Path

import httpx

from crosspost.config import settings

OWNER_ID = -227892646
POST_ID = 3412


def describe(post: dict) -> None:
    print(f"\nVK POST {post.get('owner_id')}_{post.get('id')}")
    print("Date:", datetime.fromtimestamp(post["date"]).astimezone())
    print("Text length:", len(post.get("text", "")))
    print("Attachments:", [item.get("type") for item in post.get("attachments", [])])

    history = post.get("copy_history", [])
    print("copy_history count:", len(history))

    for item in history:
        print(
            "  Original:",
            item.get("owner_id"),
            item.get("id"),
            "text length:",
            len(item.get("text", "")),
            "attachments:",
            [a.get("type") for a in item.get("attachments", [])],
        )


async def main() -> None:
    token = settings.vk_access_token.get_secret_value()
    version = settings.vk_api_version

    async with httpx.AsyncClient(timeout=30) as client:
        # 1. Последние 100 записей стены
        response = await client.get(
            "https://api.vk.com/method/wall.get",
            params={
                "owner_id": OWNER_ID,
                "count": 100,
                "offset": 0,
                "access_token": token,
                "v": version,
            },
        )
        response.raise_for_status()
        data = response.json()

        if "error" in data:
            raise RuntimeError(data["error"])

        posts = data["response"]["items"]
        ids = [p["id"] for p in posts]

        print("VK wall.get:")
        print("Received:", len(posts))
        print("First ID:", ids[0] if ids else None)
        print("Last ID:", ids[-1] if ids else None)
        print("3412 in latest 100:", POST_ID in ids)

        target = next(
            (p for p in posts if p["id"] == POST_ID),
            None,
        )

        if target:
            print("\nFOUND IN wall.get")
            describe(target)
        else:
            print("\nNOT FOUND IN latest 100")

        # 2. Прямое получение записи с историей репоста
        response = await client.get(
            "https://api.vk.com/method/wall.getById",
            params={
                "posts": f"{OWNER_ID}_{POST_ID}",
                "copy_history_depth": 1,
                "access_token": token,
                "v": version,
            },
        )
        response.raise_for_status()
        data = response.json()

        if "error" in data:
            raise RuntimeError(data["error"])

        result = data["response"]

        print("\nVK wall.getById:")
        print("Returned:", len(result))

        if result:
            describe(result[0])

        # 3. Проверка SQLite
        db_path = Path("data/crosspost.db")

        if db_path.exists():
            with sqlite3.connect(db_path) as conn:
                conn.row_factory = sqlite3.Row

                post = conn.execute(
                    """
                    SELECT id, vk_post_id, post_date,
                           length(text) AS text_length, raw_json
                    FROM posts
                    WHERE vk_group_id = ? AND vk_post_id = ?
                    """,
                    (227892646, POST_ID),
                ).fetchone()

                print("\nSQLite:")
                print("Post found:", post is not None)

                if post:
                    print(dict(post) | {"raw_json": "<omitted>"})

                    deliveries = conn.execute(
                        """
                        SELECT platform, status, error,
                               outcome_uncertain, needs_review
                        FROM deliveries
                        WHERE post_id = ?
                        ORDER BY platform
                        """,
                        (post["id"],),
                    ).fetchall()

                    for delivery in deliveries:
                        print("Delivery:", dict(delivery))
        else:
            print("\nSQLite database not found")


if __name__ == "__main__":
    asyncio.run(main())
