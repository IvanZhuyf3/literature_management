"""Shared request pacing for Semantic Scholar Graph API calls."""

from __future__ import annotations

import time
from email.utils import parsedate_to_datetime
from threading import Lock

import requests


_MIN_INTERVAL = 1.0
_MAX_RETRY_WAIT = 4.0
_lock = Lock()
_next_request = 0.0
_limited_until = 0.0
_limit_response = None


def _retry_delay(response: requests.Response) -> float:
    value = response.headers.get("Retry-After", "").strip()
    if value.isdecimal():
        return float(value)
    if value:
        try:
            return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            pass
    return _MIN_INTERVAL


def _wait_for_turn() -> None:
    global _next_request
    with _lock:
        now = time.monotonic()
        if now < _limited_until:
            raise requests.HTTPError("Semantic Scholar asked clients to retry later.", response=_limit_response)
        wait = _next_request - now
        if wait > 0:
            time.sleep(wait)
        _next_request = time.monotonic() + _MIN_INTERVAL


def _send(transport, url: str, **options) -> requests.Response:
    global _next_request, _limited_until, _limit_response
    for attempt in range(2):
        _wait_for_turn()
        response = transport(url, **options)
        if response.status_code != 429:
            return response
        delay = _retry_delay(response)
        with _lock:
            until = time.monotonic() + delay
            if delay > _MAX_RETRY_WAIT:
                _limited_until = until
                _limit_response = response
                return response
            _next_request = max(_next_request, until)
        if attempt:
            return response
    return response


def get(url: str, **options) -> requests.Response:
    return _send(requests.get, url, **options)


def post(url: str, **options) -> requests.Response:
    return _send(requests.post, url, **options)
