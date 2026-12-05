"""Integration test for both delivery workers and real publishers.

Only the external Telegram/MAX APIs and VK media HTTP response are faked.
The workers, publishers, SQLite database and MediaDownloader are real.
"""

import asyncio
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from pydantic import SecretStr

from crosspost.max.publisher import MaxPublisher
from crosspost.max.worker import MaxWorker
from crosspost.storage.database import Database
from crosspost.telegram.publisher import TelegramPublisher
from crosspost.telegram.worker import TelegramWorker
from crosspost.vk.media import MediaDownloader

VK_GROUP_ID = 227892646
OWNER_ID = -VK_GROUP_ID
VK_VIDEO_URL = "https://vk.com/video-227892646_456239081"
ARTICLE_URL = "https://example.com/article"


class FakeTelegramBot:
    """Small fake of the Bot API boundary used by TelegramPublisher."""

    def __init__(self) -> None:
        self.album_calls: list[dict] = []
        self._next_message_id = 7000

    def _message(self) -> SimpleNamespace:
        self._next_message_id += 1
        return SimpleNamespace(message_id=self._next_message_id)

    async def send_message(self, *, chat_id, text, parse_mode=None):
        return self._message()

    async def send_photo(self, *, chat_id, photo, caption=None, parse_mode=None):
        return self._message()

    async def send_media_group(self, *, chat_id, media):
        self.album_calls.append({"chat_id": chat_id, "media": list(media)})
        return [self._message() for _ in media]


@pytest_asyncio.fixture
async def database(tmp_path: Path):
    db = Database(tmp_path / "integration.db")
    await db.connect()
    await db.initialize()
    yield db
    await db.close()


async def add_post(db: Database) -> None:
    await db.save_post(
        {
            "vk_group_id": VK_GROUP_ID,
            "vk_post_id": 9001,
            "owner_id": OWNER_ID,
            "post_date": 1_800_000_000,
            "text": "Интеграционный тест",
            "source_url": f"https://vk.com/wall{OWNER_ID}_9001",
            "raw_json": {"id": 9001},
            "media": [
                {
                    "media_type": "photo",
                    "original_url": "https://cdn.example/first.jpg",
                    "raw_json": {"type": "photo", "position": 0},
                },
                {
                    "media_type": "photo",
                    "original_url": "https://cdn.example/second.jpg",
                    "raw_json": {"type": "photo", "position": 1},
                },
                {
                    "media_type": "video",
                    "original_url": VK_VIDEO_URL,
                    "raw_json": {"type": "video"},
                },
                {
                    "media_type": "link",
                    "original_url": ARTICLE_URL,
                    "raw_json": {"type": "link"},
                },
            ],
        }
    )


async def get_delivery(db: Database, platform: str) -> dict:
    cursor = await db._require_connection().execute(
        """
        SELECT d.*
        FROM deliveries AS d
        JOIN posts AS p ON p.id = d.post_id
        WHERE p.vk_post_id = 9001 AND d.platform = ?
        """,
        (platform,),
    )
    row = await cursor.fetchone()
    await cursor.close()
    return dict(row)


@pytest.mark.asyncio
async def test_both_workers_publish_same_post_concurrently(
    database: Database,
    tmp_path: Path,
) -> None:
    await add_post(database)

    downloaded_urls: list[str] = []
    max_upload_count = 0
    max_messages: list[dict] = []

    def media_api(request: httpx.Request) -> httpx.Response:
        downloaded_urls.append(str(request.url))
        return httpx.Response(200, content=b"test-image-bytes")

    def max_api(request: httpx.Request) -> httpx.Response:
        nonlocal max_upload_count

        if request.method == "POST" and request.url.path == "/uploads":
            return httpx.Response(
                200,
                json={"url": "https://upload.example/image"},
            )

        if request.method == "POST" and request.url.host == "upload.example":
            max_upload_count += 1
            return httpx.Response(
                200,
                json={"photos": {"0": {"token": f"image-token-{max_upload_count}"}}},
            )

        if request.method == "POST" and request.url.path == "/messages":
            max_messages.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={"message": {"body": {"mid": "max-message-9001"}}},
            )

        return httpx.Response(404, json={"error": "unexpected request"})

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(media_api)) as media_client,
        httpx.AsyncClient(transport=httpx.MockTransport(max_api)) as max_client,
    ):
        downloader = MediaDownloader(media_client)

        telegram_bot = FakeTelegramBot()
        telegram_publisher = TelegramPublisher(
            bot=telegram_bot,
            chat_id=-1004449971245,
        )
        telegram_worker = TelegramWorker(
            database=database,
            publisher=telegram_publisher,
            downloader=downloader,
            work_dir=tmp_path / "telegram-work",
        )

        max_settings = SimpleNamespace(
            max_api_url="https://platform-api2.max.ru",
            max_chat_id=-72551466963518,
            max_bot_token=SecretStr("test-max-token"),
            http_timeout_seconds=20.0,
            upload_timeout_seconds=300.0,
        )
        max_publisher = MaxPublisher(max_client, max_settings)
        max_worker = MaxWorker(
            database=database,
            publisher=max_publisher,
            downloader=downloader,
            work_dir=tmp_path / "max-work",
        )

        # Deliberately use the same Database connection from both workers.
        results = await asyncio.gather(
            telegram_worker.process_next(),
            max_worker.process_next(),
        )

    assert results == [True, True]

    telegram_delivery = await get_delivery(database, "telegram")
    max_delivery = await get_delivery(database, "max")

    assert telegram_delivery["status"] == "published"
    assert json.loads(telegram_delivery["remote_message_id"]) == [7001, 7002]
    assert max_delivery["status"] == "published"
    assert max_delivery["remote_message_id"] == "max-message-9001"

    # The real TelegramPublisher passed the two ordered photos to sendMediaGroup.
    assert len(telegram_bot.album_calls) == 1
    telegram_album = telegram_bot.album_calls[0]["media"]
    assert len(telegram_album) == 2
    assert telegram_album[0].caption.startswith("Интеграционный тест")
    assert VK_VIDEO_URL in telegram_album[0].caption
    assert ARTICLE_URL in telegram_album[0].caption
    assert telegram_album[1].caption is None

    # The real MaxPublisher uploaded both files and published one album message.
    assert max_upload_count == 2
    assert len(max_messages) == 1
    max_message = max_messages[0]
    assert max_message["text"].startswith("Интеграционный тест")
    assert VK_VIDEO_URL in max_message["text"]
    assert ARTICLE_URL in max_message["text"]
    assert [item["payload"]["token"] for item in max_message["attachments"]] == [
        "image-token-1",
        "image-token-2",
    ]

    assert Counter(downloaded_urls) == Counter(
        [
            "https://cdn.example/first.jpg",
            "https://cdn.example/second.jpg",
            "https://cdn.example/first.jpg",
            "https://cdn.example/second.jpg",
        ]
    )
    assert not list((tmp_path / "telegram-work").glob("*"))
    assert not list((tmp_path / "max-work").glob("*"))
