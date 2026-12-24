"""Send new alerts to Slack (or anything accepting the same webhook format).

Enabled by ``LLMOBS_SLACK_WEBHOOK_URL``.  Delivery happens in the background
and never holds up ingestion.
"""

import asyncio
import json
import logging
import os
import urllib.request

logger = logging.getLogger(__name__)

_pending: set[asyncio.Task] = set()


def _escape(text: str) -> str:
    """Keep span data (session ids, model names) from pinging @channel."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _post(url: str, text: str) -> None:
    request = urllib.request.Request(
        url,
        data=json.dumps({"text": text}).encode(),
        headers={"Content-Type": "application/json"},
    )
    urllib.request.urlopen(request, timeout=5).close()


async def _send(url: str, text: str) -> None:
    try:
        await asyncio.to_thread(_post, url, text)
    except Exception as error:  # the URL is a secret, so don't log it
        logger.warning("Could not deliver alert to Slack: %s", type(error).__name__)


def notify(messages: list[str]) -> None:
    """Queue one Slack message for the given alert messages."""
    url = os.getenv("LLMOBS_SLACK_WEBHOOK_URL", "").strip()
    if not url or not messages:
        return
    text = "\n".join(f":rotating_light: {_escape(message)}" for message in messages)
    task = asyncio.create_task(_send(url, text))
    _pending.add(task)  # otherwise the task can be garbage collected
    task.add_done_callback(_pending.discard)
