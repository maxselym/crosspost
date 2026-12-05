"""Preview/publish MAX deliveries from the real SQLite database.

uv run python scripts/max/run_worker.py
uv run python scripts/max/run_worker.py --publish --vk-post-id 3013
uv run python scripts/max/run_worker.py --publish --retry-delivery-id 28
"""

import argparse
import asyncio
import logging
import ssl
from pathlib import Path

import certifi
import httpx

from crosspost.config import settings
from crosspost.max.publisher import MaxPublisher
from crosspost.max.worker import MaxWorker
from crosspost.storage.database import Database
from crosspost.vk.media import MediaDownloader

ROOT = Path(__file__).resolve().parents[2]
logger = logging.getLogger("crosspost.max_worker")


async def preview(database: Database, vk_post_id: int | None) -> None:
    cursor = await database._require_connection().execute(
        """
        SELECT d.id AS delivery_id, p.vk_post_id, p.post_date,
               length(p.text) AS text_length,
               (SELECT COUNT(*) FROM media m WHERE m.post_id=p.id
                AND m.media_type='photo' AND m.original_url IS NOT NULL) AS photos,
               (SELECT COUNT(*) FROM media m WHERE m.post_id=p.id
                AND m.media_type='video' AND m.original_url IS NOT NULL) AS videos,
               (SELECT COUNT(*) FROM media m WHERE m.post_id=p.id
                AND m.media_type='link' AND m.original_url IS NOT NULL) AS links
        FROM deliveries d JOIN posts p ON p.id=d.post_id
        WHERE d.platform='max' AND d.status='pending'
          AND d.outcome_uncertain=0 AND d.needs_review=0
          AND (? IS NULL OR p.vk_post_id=?)
        ORDER BY p.post_date ASC, d.id ASC
        """,
        (vk_post_id, vk_post_id),
    )
    rows = await cursor.fetchall()
    await cursor.close()
    if not rows:
        logger.info("Ожидающих MAX-доставок нет")
        return
    for row in rows:
        logger.info(
            "delivery=%s vk_post=%s date=%s text=%s photos=%s videos=%s links=%s",
            row["delivery_id"],
            row["vk_post_id"],
            row["post_date"],
            row["text_length"],
            row["photos"],
            row["videos"],
            row["links"],
        )


def create_ssl_context() -> ssl.SSLContext:
    context = ssl.create_default_context(cafile=certifi.where())

    if settings.max_ca_file is not None:
        context.load_verify_locations(cafile=settings.max_ca_file)

    return context


async def retry_failed_delivery(database: Database, delivery_id: int) -> int:
    cursor = await database._require_connection().execute(
        """
        SELECT p.vk_post_id
        FROM deliveries AS d
        JOIN posts AS p ON p.id = d.post_id
        WHERE d.id = ? AND d.platform = 'max'
        """,
        (delivery_id,),
    )
    row = await cursor.fetchone()
    await cursor.close()

    if row is None:
        raise RuntimeError(f"MAX delivery {delivery_id} was not found")

    await database.retry_failed_max_delivery(delivery_id)
    vk_post_id = row["vk_post_id"]
    logger.info(
        "MAX delivery %s for VK post %s returned to pending",
        delivery_id,
        vk_post_id,
    )
    return vk_post_id


async def publish(args, database: Database) -> None:
    async with httpx.AsyncClient(
        timeout=settings.upload_timeout_seconds,
        verify=create_ssl_context(),
        follow_redirects=True,
    ) as client:
        worker = MaxWorker(
            database, MaxPublisher(client, settings), MediaDownloader(client), args.work_dir
        )
        for index in range(args.limit):
            if not await worker.process_next(args.vk_post_id):
                logger.info("Подходящих MAX-доставок больше нет")
                break
            logger.info("Обработано доставок: %s", index + 1)


async def run(args) -> None:
    database = Database(args.db)
    await database.connect()
    try:
        if args.retry_delivery_id is not None:
            args.vk_post_id = await retry_failed_delivery(
                database,
                args.retry_delivery_id,
            )
            args.limit = 1

        if args.publish:
            await publish(args, database)
        else:
            await preview(database, args.vk_post_id)
            logger.info("Preview: публикации не выполнялись")
    finally:
        await database.close()


def parse_args():
    parser = argparse.ArgumentParser(description="Проверка MAX worker на реальной БД")
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "crosspost.db")
    parser.add_argument("--work-dir", type=Path, default=ROOT / "data" / "max_media_staging")
    parser.add_argument("--limit", type=int, default=1)
    parser.add_argument("--vk-post-id", type=int)
    parser.add_argument(
        "--retry-delivery-id",
        type=int,
        help="безопасно вернуть в очередь конкретную failed-доставку MAX и сразу обработать её",
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help="разрешить реальную публикацию; без флага только preview",
    )
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit должен быть не меньше 1")
    if args.retry_delivery_id is not None:
        if args.retry_delivery_id < 1:
            parser.error("--retry-delivery-id должен быть положительным")
        if not args.publish:
            parser.error("--retry-delivery-id требует флаг --publish")
        if args.limit != 1:
            parser.error("--retry-delivery-id можно использовать только с --limit 1")
    return args


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(run(parse_args()))


if __name__ == "__main__":
    main()
