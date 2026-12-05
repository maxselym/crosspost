"""MAX delivery worker backed by the existing SQLite queue."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from urllib.parse import urlparse

import httpx

from crosspost.max.publisher import MaxPublisher
from crosspost.storage.database import Database
from crosspost.vk.media import MediaDownloader

logger = logging.getLogger(__name__)
MAX_ALBUM_SIZE = 12
PHOTO_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".gif", ".tiff", ".bmp", ".heic"})
NOTHING_TO_PUBLISH = "nothing_to_publish: post has neither text nor publishable media"


class NothingToPublishError(Exception):
    """Пост не содержит текста или пригодных для публикации вложений."""


class DeliveryPreparationError(Exception):
    """Ошибка подготовки локальных файлов до обращения к MAX."""


class MaxWorker:
    """Обрабатывает только deliveries.platform='max'."""

    def __init__(
        self,
        database: Database,
        publisher: MaxPublisher,
        downloader: MediaDownloader,
        work_dir: Path,
    ) -> None:
        self._database = database
        self._publisher = publisher
        self._downloader = downloader
        self._work_dir = Path(work_dir)

    async def process_next(self, vk_post_id: int | None = None) -> bool:
        claimed = await self._database.claim_next_max_delivery(vk_post_id)
        if claimed is None:
            return False
        await self._handle(claimed)
        return True

    async def _handle(self, claimed: dict) -> None:
        delivery_id = claimed["delivery"]["id"]
        temp_paths: list[Path] = []
        sent_ids: list[str] = []
        try:
            await self._deliver(claimed["post"], claimed["media"], temp_paths, sent_ids)
        except asyncio.CancelledError:
            await self._mark_uncertain(delivery_id, "Worker cancelled during MAX publication")
            raise
        except NothingToPublishError as error:
            await self._mark_failed(delivery_id, str(error))
        except Exception as error:
            message = f"{type(error).__name__}: {error}"
            if sent_ids:
                message += f" (already published MAX message ids: {', '.join(sent_ids)})"
                await self._mark_uncertain(delivery_id, message)
            elif _is_definite_error(error):
                await self._mark_failed(delivery_id, message)
            else:
                await self._mark_uncertain(delivery_id, message)
        else:
            remote_id = (
                sent_ids[0] if len(sent_ids) == 1 else json.dumps(sent_ids, ensure_ascii=False)
            )
            await self._mark_published(delivery_id, remote_id)
        finally:
            self._remove_files(temp_paths)

    async def _deliver(
        self, post: dict, media: list[dict], temp_paths: list[Path], sent_ids: list[str]
    ) -> None:
        text = (post.get("text") or "").strip()
        photos, videos, links = _collect_media(media)
        body = _compose_body(text, videos, links)
        photo_paths = await self._download_photos(post["id"], photos, temp_paths)

        if not body and not photo_paths:
            raise NothingToPublishError(NOTHING_TO_PUBLISH)

        if photo_paths:
            for index, group in enumerate(_chunk(photo_paths, MAX_ALBUM_SIZE)):
                caption = (body or None) if index == 0 else None
                if len(group) == 1:
                    mid = await self._publisher.publish_photo(
                        group[0], caption=caption, parse_mode=None
                    )
                else:
                    mid = await self._publisher.publish_album(
                        group, caption=caption, parse_mode=None
                    )
                sent_ids.append(mid)
        elif len(videos) == 1 and not links:
            mid = await self._publisher.publish_video(
                videos[0], caption=text or None, parse_mode=None
            )
            sent_ids.append(mid)
        else:
            sent_ids.append(await self._publisher.publish_text(body, parse_mode=None))

    async def _download_photos(
        self, post_id: int, urls: list[str], temp_paths: list[Path]
    ) -> list[Path]:
        paths: list[Path] = []
        for index, url in enumerate(urls):
            suffix = Path(urlparse(url).path).suffix.lower()
            if suffix not in PHOTO_SUFFIXES:
                suffix = ".jpg"
            destination = self._work_dir / f"{post_id}_{index}{suffix}"
            try:
                await self._downloader.download(url, destination)
            except Exception as error:
                raise DeliveryPreparationError(
                    f"Failed to download MAX photo {url}: {error}"
                ) from error
            temp_paths.append(destination)
            paths.append(destination)
        return paths

    async def _mark_published(self, delivery_id: int, remote_id: str) -> None:
        try:
            await self._database.mark_max_delivery_published(delivery_id, remote_id)
        except Exception:
            logger.exception("Cannot mark MAX delivery %s as published", delivery_id)

    async def _mark_failed(self, delivery_id: int, error: str) -> None:
        try:
            await self._database.mark_max_delivery_failed(delivery_id, error)
        except Exception:
            logger.exception("Cannot mark MAX delivery %s as failed", delivery_id)

    async def _mark_uncertain(self, delivery_id: int, error: str) -> None:
        try:
            await self._database.mark_max_delivery_uncertain(delivery_id, error)
        except Exception:
            logger.exception("Cannot mark MAX delivery %s as uncertain", delivery_id)

    @staticmethod
    def _remove_files(paths: list[Path]) -> None:
        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.warning("Cannot remove temporary file %s", path)


def _collect_media(media: list[dict]) -> tuple[list[str], list[str], list[str]]:
    photos: list[str] = []
    videos: list[str] = []
    links: list[str] = []
    for item in media:
        url = item.get("original_url")
        if not url:
            continue
        kind = item.get("media_type")
        if kind == "photo":
            photos.append(url)
        elif kind == "video":
            _append_unique(videos, url)
        elif kind == "link":
            _append_unique(links, url)
    return photos, videos, links


def _append_unique(items: list[str], value: str) -> None:
    if value not in items:
        items.append(value)


def _compose_body(text: str, videos: list[str], links: list[str]) -> str:
    parts: list[str] = []
    if text:
        parts.append(text)
    if videos:
        parts.append("\n".join(f"Видео: {url}" for url in videos))
    if links:
        parts.append("\n".join(links))
    return "\n\n".join(parts)


def _chunk(items: list[Path], size: int) -> list[list[Path]]:
    return [items[index : index + size] for index in range(0, len(items), size)]


def _is_definite_error(error: BaseException) -> bool:
    if isinstance(error, (NothingToPublishError, DeliveryPreparationError, ValueError, OSError)):
        return True
    if isinstance(error, httpx.HTTPStatusError):
        return 400 <= error.response.status_code < 500
    return False
