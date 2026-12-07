"""Interactive CLI script to initialize the Telethon .session file over SSH on the VPS.

Usage:
    python scripts/auth_telethon.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# Allow running directly without editable install
ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from telethon import TelegramClient  # noqa: E402

from urfu_assistant.config import get_settings  # noqa: E402


async def main() -> None:
    settings = get_settings()
    if not settings.tg_api_id or not settings.tg_api_hash:
        raise RuntimeError("TG_API_ID and TG_API_HASH must be set in .env")

    client = TelegramClient(
        settings.tg_session_name,
        settings.tg_api_id,
        settings.tg_api_hash,
    )
    print(f"Starting interactive Telethon login for session '{settings.tg_session_name}'...")
    await client.start()
    me = await client.get_me()
    print(f"Authenticated successfully as {me.first_name} (id={me.id}).")
    print("Remember to secure the session file: chmod 600 .env *.session urfu_auth.json")
    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
