"""Post messages to Discord channels as the Life ERP bot.

The bot token is read from ~/life_erp_discord.txt (bare token). The bot must be a member of the channel's server.
"""

import contextlib
import functools
import re
import sys
import time
import traceback
from pathlib import Path

import requests

TOKEN_FILE = Path.home() / "life_erp_discord.txt"
API_URL = "https://discord.com/api/v10"
MAX_MESSAGE_LENGTH = 2000
MAX_ATTEMPTS = 5
MIN_MESSAGE_INTERVAL = 1.0  # Seconds
REQUEST_TIMEOUT = 30

_last_message_time = float("-inf")


def escape_markdown(text):
    return re.sub(r"([\\*_~`|\[\]<>])", r"\\\1", text)


def link(text, url):
    """Return a masked link: [text](url)."""
    return f"[{escape_markdown(text)}]({url})"


@functools.cache
def _headers():
    token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    return {
        "Authorization": f"Bot {token}",
        "User-Agent": "DiscordBot (life-erp, 1.0)",  # Format required by Discord for bots
    }


def send_message(channel_id, content):
    """Post `content` to the channel, at most one message per second and waiting out rate limits. Return the created message."""
    global _last_message_time
    if len(content) > MAX_MESSAGE_LENGTH:
        raise ValueError(f"Discord message is {len(content)} characters, the limit is {MAX_MESSAGE_LENGTH}: {content}")

    for _ in range(MAX_ATTEMPTS):
        time.sleep(max(0.0, _last_message_time + MIN_MESSAGE_INTERVAL - time.monotonic()))
        response = requests.post(f"{API_URL}/channels/{channel_id}/messages", headers=_headers(), json={
            "content": content,
            "allowed_mentions": {"parse": []},  # Never ping, even if a product title contains "@everyone"
        }, timeout=REQUEST_TIMEOUT)
        _last_message_time = time.monotonic()
        if response.status_code != 429:
            break
        time.sleep(response.json()["retry_after"])

    if not response.ok:
        raise RuntimeError(f"Discord API error {response.status_code} when posting to channel {channel_id}: {response.text}")
    # Wait before the next message rather than getting a 429
    if response.headers.get("X-RateLimit-Remaining") == "0":
        time.sleep(float(response.headers["X-RateLimit-Reset-After"]))
    return response.json()


@contextlib.contextmanager
def report_crashes(channel_id):
    """Post the traceback of any exception raised in the block to the channel, then re-raise it.

    For scripts run by the task scheduler, where nobody sees the console.
    """
    try:
        yield
    except Exception:
        header = f"**{Path(sys.argv[0]).name} crashed:**\n```\n"
        footer = "\n```"
        budget = MAX_MESSAGE_LENGTH - len(header) - len(footer)
        send_message(channel_id, header + traceback.format_exc()[-budget:] + footer)
        raise
