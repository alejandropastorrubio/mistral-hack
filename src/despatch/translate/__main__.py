"""Standalone CLI entrypoint: `uv run python -m despatch.translate`."""

from __future__ import annotations

import asyncio
import logging
import os

from dotenv import load_dotenv

from .service import TranslatorService


async def main() -> None:
    load_dotenv()
    if not os.getenv("MISTRAL_API_KEY"):
        raise SystemExit("MISTRAL_API_KEY is missing")
    prewarm_all = os.getenv("DESPATCH_TRANSLATE_PREWARM", "eager").lower() in ("1", "true", "eager", "all")
    service = TranslatorService(prewarm_all=prewarm_all)
    await service.run()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(main())
