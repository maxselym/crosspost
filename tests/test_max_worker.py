from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from crosspost.max.worker import MaxWorker
from crosspost.storage.database import Database

GROUP_ID = 227892646
OWNER_ID = -GROUP_ID


class FakePublisher:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.errors: list[BaseException | None] = []
        self.counter = 0

    def _result(self) -> str:
        if self.errors:
            error = self.errors.pop(0)
            if error is not None:
                raise error
        self.counter += 1
        return f"max-mid-{self.counter}"

    async def publish_text(self, text: str, *, parse_mode=None) -> str:
        self.calls.append(("text", text, parse_mode))
        return self._result()

    async def publish_video(self, url: str, *, caption=None, parse_mode=None) -> str:
        self.calls.append(("video", url, caption, parse_mode))
        return self._result()

    async def publish_photo(self, path, *, caption=None, parse_mode=None) -> str:
        self.calls.append(("photo", Path(path), caption, parse_mode))
        return self._result()

    async def publish_album(self, paths, *, caption=None, parse_mode=None) -> str:
        self.calls.append(("album", list(paths), caption, parse_mode))
        return self._result()


class FakeDownloader:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Path]] = []

    async def download(self, url: str, destination: Path) -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"test-photo")
        self.calls.append((url, destination))
        return destination


@pytest_asyncio.fixture
async def db(tmp_path):
    database = Database(tmp_path / "max-worker.db")
    await database.connect()
    await database.initialize()
    yield database
    await database.close()


async def add_post(db, vk_id: int, text: str = "", media: list | None = None):
    await db.save_post(
        {
            "vk_group_id": GROUP_ID,
            "vk_post_id": vk_id,
            "owner_id": OWNER_ID,
            "post_date": vk_id,
            "text": text,
            "source_url": f"https://vk.com/wall{OWNER_ID}_{vk_id}",
            "raw_json": {"id": vk_id},
            "media": media or [],
        }
    )


def item(kind: str, url: str) -> dict:
    return {"media_type": kind, "original_url": url, "raw_json": {"type": kind}}


async def get_delivery(db, vk_id: int, platform: str = "max") -> dict:
    cursor = await db._require_connection().execute(
        """
        SELECT d.* FROM deliveries d JOIN posts p ON p.id=d.post_id
        WHERE p.vk_post_id=? AND d.platform=?
        """,
        (vk_id, platform),
    )
    row = await cursor.fetchone()
    await cursor.close()
    return dict(row)


def make_worker(db, publisher, downloader, tmp_path):
    return MaxWorker(db, publisher, downloader, tmp_path / "staging")


@pytest.mark.asyncio
async def test_text_delivery_updates_max_only(db, tmp_path):
    await add_post(db, 101, "Тест из SQLite")
    publisher, downloader = FakePublisher(), FakeDownloader()
    worker = make_worker(db, publisher, downloader, tmp_path)

    assert await worker.process_next()
    assert publisher.calls == [("text", "Тест из SQLite", None)]
    assert (await get_delivery(db, 101))["status"] == "published"
    assert (await get_delivery(db, 101, "telegram"))["status"] == "pending"


@pytest.mark.asyncio
async def test_video_delivery_uses_vk_video_url(db, tmp_path):
    url = "https://vk.com/video-227892646_456239081"
    await add_post(db, 102, "Описание", [item("video", url)])
    publisher, downloader = FakePublisher(), FakeDownloader()
    worker = make_worker(db, publisher, downloader, tmp_path)

    assert await worker.process_next()
    assert publisher.calls == [("video", url, "Описание", None)]
    assert downloader.calls == []
    assert (await get_delivery(db, 102))["status"] == "published"


@pytest.mark.asyncio
async def test_photo_album_downloads_and_cleans_files(db, tmp_path):
    await add_post(
        db, 103, "Альбом",
        [item("photo", "https://cdn.example/1.jpg"),
         item("photo", "https://cdn.example/2.jpg")],
    )
    publisher, downloader = FakePublisher(), FakeDownloader()
    worker = make_worker(db, publisher, downloader, tmp_path)

    assert await worker.process_next()
    kind, paths, caption, parse_mode = publisher.calls[0]
    assert kind == "album" and len(paths) == 2
    assert caption == "Альбом" and parse_mode is None
    assert len(downloader.calls) == 2
    assert list((tmp_path / "staging").iterdir()) == []
    assert (await get_delivery(db, 103))["status"] == "published"


@pytest.mark.asyncio
async def test_specific_vk_post_can_be_selected(db, tmp_path):
    await add_post(db, 104, "Не выбран")
    await add_post(db, 105, "Выбран")
    publisher, downloader = FakePublisher(), FakeDownloader()
    worker = make_worker(db, publisher, downloader, tmp_path)

    assert await worker.process_next(vk_post_id=105)
    assert publisher.calls[0][1] == "Выбран"
    assert not await worker.process_next(vk_post_id=105)


@pytest.mark.asyncio
async def test_network_error_is_uncertain_and_not_retried(db, tmp_path):
    await add_post(db, 106, "Неизвестный результат")
    publisher, downloader = FakePublisher(), FakeDownloader()
    publisher.errors = [httpx.ConnectError("connection reset")]
    worker = make_worker(db, publisher, downloader, tmp_path)

    assert await worker.process_next()
    assert not await worker.process_next()
    row = await get_delivery(db, 106)
    assert row["status"] == "processing"
    assert row["outcome_uncertain"] == 1
    assert row["needs_review"] == 1


@pytest.mark.asyncio
async def test_http_4xx_marks_failed(db, tmp_path):
    await add_post(db, 107, "Отказ API")
    request = httpx.Request("POST", "https://platform-api.max.ru/messages")
    response = httpx.Response(400, request=request)
    publisher, downloader = FakePublisher(), FakeDownloader()
    publisher.errors = [
        httpx.HTTPStatusError("bad request", request=request, response=response)
    ]
    worker = make_worker(db, publisher, downloader, tmp_path)

    assert await worker.process_next()
    row = await get_delivery(db, 107)
    assert row["status"] == "failed"
    assert row["outcome_uncertain"] == 0


@pytest.mark.asyncio
async def test_empty_post_marks_failed(db, tmp_path):
    await add_post(db, 108)
    publisher, downloader = FakePublisher(), FakeDownloader()
    worker = make_worker(db, publisher, downloader, tmp_path)

    assert await worker.process_next()
    row = await get_delivery(db, 108)
    assert row["status"] == "failed"
    assert "nothing_to_publish" in row["error"]
    assert publisher.calls == []

@pytest.mark.asyncio
async def test_recover_interrupted_max_delivery_does_not_touch_telegram(db):
    await add_post(db, 109, "Прерванная публикация")
    claimed = await db.claim_next_max_delivery()
    assert claimed is not None

    assert await db.recover_interrupted_max_deliveries() == 1

    max_row = await get_delivery(db, 109, "max")
    telegram_row = await get_delivery(db, 109, "telegram")
    assert max_row["status"] == "processing"
    assert max_row["outcome_uncertain"] == 1
    assert max_row["needs_review"] == 1
    assert telegram_row["status"] == "pending"

