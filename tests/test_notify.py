"""Tests for portfolio_balancer.notify (fake transport, no network)."""

import urllib.error

import pytest

from portfolio_balancer.notify import (
    DEFAULT_NTFY_BASE_URL,
    DEFAULT_PRIORITY,
    NotifyError,
    send_ntfy_message,
)


class FakeResponse:
    """Minimal response stand-in with a status attribute and context manager."""

    def __init__(self, status=200):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class RecordingOpener:
    """Opener seam that records the request and replays a canned result."""

    def __init__(self, response=None, raises=None):
        self.response = response if response is not None else FakeResponse()
        self.raises = raises
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        if self.raises is not None:
            raise self.raises
        return self.response


def test_posts_body_to_topic_url_with_title_header():
    opener = RecordingOpener()
    send_ntfy_message("my-topic", "Portfolio check", "Drift: all OK", opener=opener)

    assert len(opener.requests) == 1
    request = opener.requests[0]
    assert request.full_url == f"{DEFAULT_NTFY_BASE_URL}/my-topic"
    assert request.get_method() == "POST"
    assert request.data == b"Drift: all OK"
    assert request.get_header("Title") == "Portfolio check"


def test_priority_defaults_to_three_and_is_sent_as_header():
    opener = RecordingOpener()
    send_ntfy_message("t", "Title", "body", opener=opener)
    assert opener.requests[0].get_header("Priority") == str(DEFAULT_PRIORITY)
    assert DEFAULT_PRIORITY == 3

    opener = RecordingOpener()
    send_ntfy_message("t", "Title", "body", priority=5, opener=opener)
    assert opener.requests[0].get_header("Priority") == "5"


def test_custom_base_url_is_used():
    opener = RecordingOpener()
    send_ntfy_message(
        "topic", "Title", "body", base_url="https://ntfy.example.com/", opener=opener
    )
    assert opener.requests[0].full_url == "https://ntfy.example.com/topic"


def test_non_2xx_status_raises_notify_error():
    opener = RecordingOpener(response=FakeResponse(status=503))
    with pytest.raises(NotifyError, match="HTTP status 503"):
        send_ntfy_message("topic", "Title", "body", opener=opener)


def test_http_error_raises_notify_error_with_detail():
    http_error = urllib.error.HTTPError(
        url="https://ntfy.sh/topic",
        code=403,
        msg="Forbidden",
        hdrs=None,
        fp=None,
    )
    opener = RecordingOpener(raises=http_error)
    with pytest.raises(NotifyError, match="HTTP 403"):
        send_ntfy_message("topic", "Title", "body", opener=opener)


def test_network_error_raises_notify_error_with_url():
    opener = RecordingOpener(raises=urllib.error.URLError("name or service not known"))
    with pytest.raises(NotifyError, match="ntfy.sh/topic.*name or service not known"):
        send_ntfy_message("topic", "Title", "body", opener=opener)


def test_invalid_url_error_raises_notify_error():
    # urllib raises InvalidURL (a ValueError) for control characters in the URL.
    opener = RecordingOpener(raises=ValueError("URL can't contain control characters"))
    with pytest.raises(NotifyError, match="control characters"):
        send_ntfy_message("topic", "Title", "body", opener=opener)
