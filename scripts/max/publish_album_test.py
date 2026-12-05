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


async def publish_album(
    photos: list[Path],
    caption: str,
    chat_id: int,
) -> str:
    client_settings = settings.model_copy(update={"max_chat_id": chat_id})

    async with httpx.AsyncClient(
        verify=create_ssl_context(),
        follow_redirects=True,
    ) as client:
        publisher = MaxPublisher(client, client_settings)
        return await publisher.publish_album(photos, caption=caption)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Publish a test photo album to a MAX chat or channel"
    )
    parser.add_argument(
        "photos",
        nargs="+",
        type=Path,
        help="2–12 local image files, in publication order",
    )
    parser.add_argument(
        "--chat-id",
        type=int,
        required=True,
        help="ID of the test chat or channel (required to avoid the default target)",
    )
    parser.add_argument(
        "--caption",
        default="Тест публикации альбома через MAX Bot API",
        help="Album caption",
    )
    args = parser.parse_args()

    if not 2 <= len(args.photos) <= 12:
        parser.error("An album must contain 2 to 12 images")

    photo_paths = [path.resolve() for path in args.photos]
    missing = [path for path in photo_paths if not path.is_file()]
    if missing:
        for path in missing:
            print(f"File not found: {path}")
        return 1

    try:
        mid = asyncio.run(
            publish_album(photo_paths, args.caption, args.chat_id)
        )
    except (httpx.HTTPError, RuntimeError, ValueError, OSError) as error:
        print(f"MAX album publication failed: {error}")
        return 1

    print(f"MAX album publication succeeded. mid={mid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
