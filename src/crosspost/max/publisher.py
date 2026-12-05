from __future__ import annotations

import asyncio
import mimetypes
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from crosspost.config import Settings

IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".gif", ".tiff", ".bmp", ".heic"})
MAX_IMAGE_SIZE = 50 * 1024 * 1024


class MaxPublisher:
    """Публикация текста и изображений через MAX Bot API.

    AsyncClient и его TLS-конфигурация внедряются извне.
    Неопределённый результат запроса не повторяется автоматически.
    """

    def __init__(self, client: httpx.AsyncClient, settings: Settings) -> None:
        self._client = client
        self._api_url = str(settings.max_api_url).rstrip("/")
        self._chat_id = settings.max_chat_id
        self._token = settings.max_bot_token.get_secret_value()
        self._http_timeout = settings.http_timeout_seconds
        self._upload_timeout = settings.upload_timeout_seconds

    async def publish_text(
        self,
        text: str,
        *,
        parse_mode: str | None = "html",
    ) -> str:
        payload: dict[str, Any] = {"text": text}
        if parse_mode is not None:
            payload["format"] = parse_mode

        return await self._publish(payload)

    async def publish_photo(
        self,
        photo: str | Path,
        *,
        caption: str | None = None,
        parse_mode: str | None = "html",
    ) -> str:
        path = Path(photo)
        await self._validate_photo(path)
        token = await self._upload_photo(path)

        payload: dict[str, Any] = {
            "text": caption or "",
            "attachments": [
                {"type": "image", "payload": {"token": token}}
            ],
        }
        if parse_mode is not None:
            payload["format"] = parse_mode

        return await self._publish(payload)

    async def publish_video(
        self,
        video_url: str,
        *,
        caption: str | None = None,
        parse_mode: str | None = "html",
    ) -> str:
        """Публикует ссылку на видео обычным текстовым сообщением."""
        parts = [part for part in (caption, f"Видео: {video_url}") if part]
        return await self.publish_text(
            "\n\n".join(parts),
            parse_mode=parse_mode,
        )

    async def publish_album(
        self,
        photos: Sequence[str | Path],
        *,
        caption: str | None = None,
        parse_mode: str | None = "html",
    ) -> str:
        """Публикует 2–12 фотографий одним сообщением MAX."""
        if not 2 <= len(photos) <= 12:
            raise ValueError("MAX album must contain 2 to 12 photos")

        paths = [Path(photo) for photo in photos]

        # Проверяем весь список до первого сетевого запроса: ошибка в одном
        # файле не должна оставлять частично загруженный альбом.
        for path in paths:
            await self._validate_photo(path)

        uploaded: dict[str, dict[str, str]] = {}
        for index, path in enumerate(paths):
            token = await self._upload_photo(path)
            uploaded[str(index)] = {"token": token}

        payload: dict[str, Any] = {
            "text": caption or "",
            "attachments": [
                {
                    "type": "image",
                    "payload": {"photos": uploaded},
                }
            ],
        }
        if parse_mode is not None:
            payload["format"] = parse_mode

        return await self._publish(payload)

    async def _upload_photo(self, path: Path) -> str:
        upload_response = await self._client.post(
            f"{self._api_url}/uploads",
            params={"type": "image"},
            headers=self._headers,
            timeout=self._http_timeout,
        )
        upload_response.raise_for_status()
        upload_data = self._json_object(upload_response, "upload URL response")

        upload_url = upload_data.get("url")
        if not isinstance(upload_url, str) or not upload_url:
            raise RuntimeError("MAX API did not return an image upload URL")

        file_data = await asyncio.to_thread(path.read_bytes)
        mime_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"

        media_response = await self._client.post(
            upload_url,
            files={"data": (path.name, file_data, mime_type)},
            timeout=self._upload_timeout,
            follow_redirects=True,
        )
        media_response.raise_for_status()
        media_data = self._json_object(media_response, "image upload response")

        photos = media_data.get("photos")
        if not isinstance(photos, dict) or not photos:
            raise RuntimeError("MAX image upload response does not contain photos")

        first_photo = next(iter(photos.values()))
        if not isinstance(first_photo, dict):
            raise RuntimeError("MAX returned an invalid image token structure")

        token = first_photo.get("token")
        if not isinstance(token, str) or not token:
            raise RuntimeError("MAX image upload response does not contain a token")

        return token

    async def _publish(self, payload: dict[str, Any]) -> str:
        response = await self._client.post(
            f"{self._api_url}/messages",
            params={"chat_id": self._chat_id},
            headers=self._headers,
            json=payload,
            timeout=self._http_timeout,
        )
        response.raise_for_status()
        data = self._json_object(response, "message response")

        message = data.get("message")
        if not isinstance(message, dict):
            raise RuntimeError("MAX response does not contain message")

        body = message.get("body")
        if not isinstance(body, dict):
            raise RuntimeError("MAX response does not contain message.body")

        mid = body.get("mid")
        if not isinstance(mid, str) or not mid:
            raise RuntimeError("MAX response does not contain message.body.mid")

        return mid

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": self._token}

    @staticmethod
    def _json_object(response: httpx.Response, context: str) -> dict[str, Any]:
        try:
            data = response.json()
        except ValueError as error:
            raise RuntimeError(f"MAX returned invalid JSON in {context}") from error

        if not isinstance(data, dict):
            raise RuntimeError(f"MAX returned an invalid JSON object in {context}")

        return data

    @staticmethod
    async def _validate_photo(path: Path) -> None:
        await asyncio.to_thread(_validate_photo_file, path)


def _validate_photo_file(path: Path) -> None:
    if not path.is_file():
        raise FileNotFoundError(f"Photo not found: {path.resolve()}")

    if path.suffix.lower() not in IMAGE_EXTENSIONS:
        raise ValueError(f"Unsupported image extension: {path.suffix}")

    size = path.stat().st_size
    if size > MAX_IMAGE_SIZE:
        raise ValueError(
            f"Image is too large: {size} bytes; MAX limit is {MAX_IMAGE_SIZE} bytes"
        )
