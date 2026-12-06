"""Send push notifications to ntfy via a plain HTTP POST (stdlib only, no SDK).

Kept dumb and swappable per PLAN.md: one function, one injectable transport,
loud failures, no logging. The CLI decides what to print.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

DEFAULT_NTFY_BASE_URL = "https://ntfy.sh"

# ntfy's default priority. Exposed as a parameter so v2 alerting can scale
# priority with breach size; nothing here builds alert logic yet.
DEFAULT_PRIORITY = 3


class NotifyError(Exception):
    """Raised when an ntfy notification cannot be delivered."""


def send_ntfy_message(
    topic: str,
    title: str,
    body: str,
    *,
    priority: int = DEFAULT_PRIORITY,
    base_url: str = DEFAULT_NTFY_BASE_URL,
    opener: Callable[[urllib.request.Request], Any] | None = None,
) -> None:
    """POST *body* to ``https://ntfy.sh/<topic>`` with *title* in the Title header.

    *opener* is the transport seam: a callable taking an urllib Request and
    returning a response context manager (defaults to ``urllib.request.urlopen``).
    Tests inject a fake; production code never does.

    Raises NotifyError with an actionable message on any HTTP or network
    failure; returns None on success.
    """
    url = f"{base_url.rstrip('/')}/{topic}"
    request = urllib.request.Request(
        url,
        data=body.encode("utf-8"),
        headers={"Title": title, "Priority": str(priority)},
        method="POST",
    )

    opener = opener if opener is not None else urllib.request.urlopen
    try:
        with opener(request) as response:
            status = response.status
    except urllib.error.HTTPError as exc:
        raise NotifyError(
            f"ntfy POST to {url} failed: HTTP {exc.code} {exc.reason}"
        ) from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        # ValueError covers urllib's InvalidURL for malformed topic characters.
        raise NotifyError(f"ntfy POST to {url} failed: {exc}") from exc

    if not 200 <= status < 300:
        raise NotifyError(
            f"ntfy POST to {url} failed: unexpected HTTP status {status}"
        )