"""
Bot configuration.

Create a `.env` file (see `.env.example`) or set environment variables before running bot.py.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

# Load W:\jordanKicker\.env when present (does not override existing env vars)
load_dotenv(Path(__file__).resolve().parent / ".env")


def _clean_env(value: str | None) -> str:
    """Strip whitespace and optional quotes from .env values."""
    if not value:
        return ""
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1].strip()
    return value


# Discord bot token: Developer Portal → your app → Bot → Reset/Copy Token (not Client Secret)
DISCORD_TOKEN: str = _clean_env(os.getenv("DISCORD_TOKEN"))

# User to disconnect when alone in a voice channel for too long
TARGET_USER_ID: int = int(os.getenv("TARGET_USER_ID", "0"))

# How long the target may be alone before disconnect (minutes)
ALONE_THRESHOLD_MINUTES: int = 60

# How often the background task re-checks tracked channels (seconds)
CHECK_INTERVAL_SECONDS: int = 60
