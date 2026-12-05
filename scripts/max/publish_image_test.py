from __future__ import annotations

import argparse
import asyncio
import ssl
import sys
from pathlib import Path

import httpx

from crosspost.config import settings
from crosspost.max.publisher import MaxPublisher


def create_ssl_context() -> ssl.SSLContext:
    context = ssl.create_default_context()

    if settings.max_ca_file is not None:
        context.load_verify_locations(cafile=settings.max_ca_file)

    return context


async def publish_image(path: Path, caption: str, chat_id: int) -> str:
    client_settings = settings.model_copy(update={"max_chat_id": chat_id})

    async with httpx.AsyncClient(
        verify=create_ssl_context(),
        follow_redirects=True,
    ) as client:
        publisher = MaxPublisher(client, client_settings)
        return await publisher.publish_photo(path, caption=caption)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Publish one test image to a MAX chat or channel"
    )
    parser.add_argument("image", type=Path, help="Path to a local image")
    parser.add_argument(
        "--chat-id",
        type=int,
        required=True,
        help="ID of the test chat or channel (required to avoid publishing to the default target)",
    )
    parser.add_argument(
        "--caption",
        default="Тест публикации изображения через MAX Bot API",
        help="Image caption",
    )
    args = parser.parse_args()

    image_path = args.image.resolve()
    if not image_path.is_file():
        print(f"File not found: {image_path}")
        return 1

    try:
        mid = asyncio.run(publish_image(image_path, args.caption, args.chat_id))
    except (httpx.HTTPError, RuntimeError, ValueError, OSError) as error:
        print(f"MAX image publication failed: {error}")
        return 1

    print(f"MAX image publication succeeded. mid={mid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
