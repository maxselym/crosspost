from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from crosspost.max.publisher import MaxPublisher


def make_settings(*, chat_id: int = 12345) -> SimpleNamespace:
    return SimpleNamespace(
        max_api_url="https://platform-api.max.ru",
        max_bot_token=SecretStr("test-token"),
        max_chat_id=chat_id,
        http_timeout_seconds=20.0,
        upload_timeout_seconds=300.0,
    )


def make_publisher(
    handler,
    *,
    chat_id: int = 12345,
) -> tuple[MaxPublisher, httpx.AsyncClient]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return MaxPublisher(client, make_settings(chat_id=chat_id)), client


def message_response(mid: str = "max-mid-1") -> dict:
    return {"message": {"body": {"mid": mid}}}


@pytest.mark.asyncio
async def test_publish_text_sends_authorized_message_and_returns_mid() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=message_response())

    publisher, client = make_publisher(handler)
    try:
        mid = await publisher.publish_text("Привет", parse_mode=None)
    finally:
        await client.aclose()

    assert mid == "max-mid-1"
    assert len(requests) == 1
    request = requests[0]
    assert request.url.path == "/messages"
    assert request.url.params["chat_id"] == "12345"
    assert request.headers["Authorization"] == "test-token"
    assert json.loads(request.content) == {"text": "Привет"}


@pytest.mark.asyncio
async def test_publish_photo_uploads_file_then_publishes_token(tmp_path: Path) -> None:
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(b"photo-content")
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)

        if request.url.path == "/uploads":
            assert request.url.params["type"] == "image"
            assert request.headers["Authorization"] == "test-token"
            return httpx.Response(200, json={"url": "https://upload.example/image"})

        if request.url.host == "upload.example":
            assert b"photo-content" in request.content
            return httpx.Response(
                200,
                json={"photos": {"0": {"token": "photo-token"}}},
            )

        if request.url.path == "/messages":
            return httpx.Response(200, json=message_response("photo-mid"))

        raise AssertionError(f"Unexpected request: {request.url}")

    publisher, client = make_publisher(handler)
    try:
        mid = await publisher.publish_photo(photo, caption="Подпись", parse_mode=None)
    finally:
        await client.aclose()

    assert mid == "photo-mid"
    assert [request.url.path for request in requests] == ["/uploads", "/image", "/messages"]
    message_request = requests[-1]
    assert message_request.url.params["chat_id"] == "12345"
    assert json.loads(message_request.content) == {
        "text": "Подпись",
        "attachments": [{"type": "image", "payload": {"token": "photo-token"}}],
    }


@pytest.mark.asyncio
async def test_publish_album_uploads_in_order_and_sends_one_message(
    tmp_path: Path,
) -> None:
    photos = [tmp_path / "first.jpg", tmp_path / "second.png", tmp_path / "third.jpg"]
    for index, path in enumerate(photos):
        path.write_bytes(f"photo-{index}".encode())

    upload_index = 0
    published_payload: dict | None = None

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal upload_index, published_payload

        if request.url.path == "/uploads":
            return httpx.Response(
                200,
                json={"url": f"https://upload.example/{upload_index}"},
            )

        if request.url.host == "upload.example":
            token = f"token-{upload_index}"
            upload_index += 1
            return httpx.Response(200, json={"photos": {"0": {"token": token}}})

        if request.url.path == "/messages":
            published_payload = json.loads(request.content)
            return httpx.Response(200, json=message_response("album-mid"))

        raise AssertionError(f"Unexpected request: {request.url}")

    publisher, client = make_publisher(handler)
    try:
        mid = await publisher.publish_album(photos, caption="Альбом", parse_mode=None)
    finally:
        await client.aclose()

    assert mid == "album-mid"
    assert upload_index == 3
    assert published_payload == {
        "text": "Альбом",
        "attachments": [
            {
                "type": "image",
                "payload": {
                    "photos": {
                        "0": {"token": "token-0"},
                        "1": {"token": "token-1"},
                        "2": {"token": "token-2"},
                    }
                },
            }
        ],
    }


@pytest.mark.asyncio
async def test_publish_album_validates_all_files_before_upload(tmp_path: Path) -> None:
    first = tmp_path / "first.jpg"
    first.write_bytes(b"first")
    missing = tmp_path / "missing.jpg"
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"url": "https://upload.example/image"})

    publisher, client = make_publisher(handler)
    try:
        with pytest.raises(FileNotFoundError):
            await publisher.publish_album([first, missing])
    finally:
        await client.aclose()

    assert requests == []


@pytest.mark.asyncio
async def test_publish_video_sends_link_as_text_without_upload() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=message_response("video-mid"))

    publisher, client = make_publisher(handler)
    try:
        mid = await publisher.publish_video(
            "https://vk.com/video-1_2",
            caption="Описание",
            parse_mode=None,
        )
    finally:
        await client.aclose()

    assert mid == "video-mid"
    assert len(requests) == 1
    assert requests[0].url.path == "/messages"
    assert json.loads(requests[0].content) == {
        "text": "Описание\n\nВидео: https://vk.com/video-1_2"
    }


@pytest.mark.asyncio
async def test_http_error_is_not_retried() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(403, json={"code": "forbidden"})

    publisher, client = make_publisher(handler)
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await publisher.publish_text("Текст")
    finally:
        await client.aclose()

    assert calls == 1


@pytest.mark.asyncio
async def test_invalid_json_response_raises_runtime_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not-json")

    publisher, client = make_publisher(handler)
    try:
        with pytest.raises(RuntimeError, match="invalid JSON"):
            await publisher.publish_text("Текст")
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_image_upload_without_token_raises_runtime_error(tmp_path: Path) -> None:
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(b"photo")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/uploads":
            return httpx.Response(200, json={"url": "https://upload.example/image"})
        if request.url.host == "upload.example":
            return httpx.Response(200, json={"photos": {"0": {}}})
        raise AssertionError(f"Unexpected request: {request.url}")

    publisher, client = make_publisher(handler)
    try:
        with pytest.raises(RuntimeError, match="does not contain a token"):
            await publisher.publish_photo(photo)
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_missing_mid_raises_runtime_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"message": {"body": {}}})

    publisher, client = make_publisher(handler)
    try:
        with pytest.raises(RuntimeError, match="message.body.mid"):
            await publisher.publish_text("Текст")
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_missing_photo_raises_before_network_request(tmp_path: Path) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={})

    publisher, client = make_publisher(handler)
    try:
        with pytest.raises(FileNotFoundError):
            await publisher.publish_photo(tmp_path / "missing.jpg")
    finally:
        await client.aclose()

    assert requests == []
