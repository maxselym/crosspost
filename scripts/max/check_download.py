"""Проверка скачивания фотографии VK для MAX без публикации."""

import argparse
import asyncio
import ssl
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import certifi
import httpx

from crosspost.config import settings
from crosspost.storage.database import Database
from crosspost.vk.media import MediaDownloader

ROOT = Path(__file__).resolve().parents[2]


def create_ssl_context() -> ssl.SSLContext:
    context = ssl.create_default_context(cafile=certifi.where())

    if settings.max_ca_file is not None:
        context.load_verify_locations(cafile=settings.max_ca_file)

    return context


async def check_download(db_path: Path, vk_post_id: int) -> None:
    database = Database(db_path)
    await database.connect()

    try:
        cursor = await database._require_connection().execute(
            """
            SELECT m.original_url, m.position
            FROM media AS m
            JOIN posts AS p ON p.id = m.post_id
            WHERE p.vk_post_id = ?
              AND m.media_type = 'photo'
              AND m.original_url IS NOT NULL
            ORDER BY m.position
            LIMIT 1
            """,
            (vk_post_id,),
        )

        row = await cursor.fetchone()
        await cursor.close()

        if row is None:
            raise RuntimeError(f"В посте VK {vk_post_id} не найдена фотография")

        url = row["original_url"]
        parsed_url = urlparse(url)

        print(f"VK post: {vk_post_id}")
        print(f"Photo position: {row['position']}")
        print(f"Host: {parsed_url.netloc}")
        print("Начинаю скачивание...")

        with tempfile.TemporaryDirectory(prefix="crosspost-max-check-") as temp_dir:
            suffix = Path(parsed_url.path).suffix.lower() or ".jpg"
            destination = Path(temp_dir) / f"photo{suffix}"

            async with httpx.AsyncClient(
                timeout=settings.upload_timeout_seconds,
                verify=True,
                follow_redirects=True,
            ) as client:
                downloader = MediaDownloader(client)
                await downloader.download(url, destination)

            if not destination.is_file():
                raise RuntimeError("Файл не создан")

            size = destination.stat().st_size

            if size == 0:
                raise RuntimeError("Скачанный файл пустой")

            print("СКАЧИВАНИЕ УСПЕШНО")
            print(f"Размер: {size:,} байт")
            print(f"Формат по расширению: {suffix}")

        print("Временный файл удалён.")

    finally:
        await database.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Проверка скачивания фотографии VK для MAX")
    parser.add_argument(
        "--vk-post-id",
        type=int,
        required=True,
        help="ID записи VK",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=ROOT / "data" / "crosspost.db",
    )

    args = parser.parse_args()
    asyncio.run(check_download(args.db, args.vk_post_id))


if __name__ == "__main__":
    main()
