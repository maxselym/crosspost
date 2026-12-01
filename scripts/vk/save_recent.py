import argparse
import asyncio
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from crosspost.config import settings
from crosspost.storage.database import Database
from crosspost.vk.client import VKClient
from crosspost.vk.normalize import normalize_post

DEFAULT_START_DATE = date(2026, 11, 15)
VK_TIMEZONE = timezone(timedelta(hours=3), name="MSK")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Загрузить записи стены VK начиная с указанной даты."
    )
    parser.add_argument(
        "--since",
        type=date.fromisoformat,
        default=DEFAULT_START_DATE,
        metavar="YYYY-MM-DD",
        help="начальная дата включительно; по умолчанию 2026-11-15",
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=VKClient.MAX_WALL_COUNT,
        help="размер страницы wall.get (1–100; по умолчанию 100)",
    )
    args = parser.parse_args()

    if not 1 <= args.page_size <= VKClient.MAX_WALL_COUNT:
        parser.error(f"--page-size должен быть от 1 до {VKClient.MAX_WALL_COUNT}")

    return args


async def main() -> None:
    args = parse_args()
    since_timestamp = int(
        datetime.combine(args.since, time.min, tzinfo=VK_TIMEZONE).timestamp()
    )

    print(
        f"Загрузка VK с {args.since:%d.%m.%Y} включительно "
        "(00:00 MSK, UTC+3)"
    )

    async with VKClient(
        token=settings.vk_access_token.get_secret_value(),
        api_version=settings.vk_api_version,
        timeout=settings.http_timeout_seconds,
    ) as vk:
        posts = await vk.get_wall_posts_since(
            owner_id=-settings.vk_group_id,
            since_timestamp=since_timestamp,
            count=args.page_size,
        )

    saved_count = 0
    existing_count = 0

    async with Database(Path("data/crosspost.db")) as db:
        await db.initialize()

        for raw_post in posts:
            post = normalize_post(raw_post, settings.vk_group_id)
            saved = await db.save_post(post)

            if saved:
                saved_count += 1
                status = "СОХРАНЁН"
            else:
                existing_count += 1
                status = "УЖЕ ЕСТЬ"

            print(
                f"{status}: VK post {post['vk_post_id']}, "
                f"date={post['post_date']}, attachments={len(post['media'])}"
            )

    print(
        f"Готово: получено {len(posts)}, "
        f"новых {saved_count}, уже существовало {existing_count}."
    )


if __name__ == "__main__":
    asyncio.run(main())
