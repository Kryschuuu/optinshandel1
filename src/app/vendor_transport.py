"""Injectable HTTP transport for real vendor adapters.

Vendor access is always behind :class:`HttpTransport` so unit tests can use
recorded JSON fixtures or fakes without any network access.  The default
implementation uses only the Python standard library (``urllib``); no extra
runtime dependency is added for alpha.

Credentials are passed in headers/query parameters by the adapter and are never
logged, included in exception messages, or written to audit events.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol


class HttpError(RuntimeError):
    """Non-retryable HTTP/vendor error (the message never contains secrets).

    ``vendor_code`` is the numeric error code some vendors put in the JSON body
    (Alpaca: ``{"code": 40310000, ...}``).  Only that integer is kept; the free-text
    vendor message is never copied into errors, logs or audit events.

    ``vendor_status`` is the machine status token some vendors use instead of a
    number (Massive: ``{"status": "NOT_AUTHORIZED"}``); callers validate it before use.
    """

    def __init__(
        self,
        status_code: int,
        message: str,
        vendor_code: int | None = None,
        vendor_status: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.vendor_code = vendor_code
        self.vendor_status = vendor_status
        super().__init__(message)


class HttpRetryableError(RuntimeError):
    """Transient HTTP/transport error suitable for exponential backoff."""


@dataclass(frozen=True)
class HttpResponse:
    status_code: int
    text: str

    def json(self) -> Any:
        try:
            return json.loads(self.text)
        except json.JSONDecodeError as exc:
            raise HttpError(self.status_code, "Vendor returned invalid JSON") from exc


class HttpTransport(Protocol):
    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        body: str | None = None,
        timeout: float = 5.0,
    ) -> HttpResponse: ...


class _SameHostRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects to a different host (protects paper-endpoint guards)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old_host = urllib.parse.urlsplit(req.full_url).hostname
        new_host = urllib.parse.urlsplit(newurl).hostname
        if old_host != new_host:
            raise HttpError(code, "Vendor redirect to another host refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class UrllibHttpTransport:
    """Stdlib HTTP transport with a strict timeout; never follows cross-host redirects."""

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        body: str | None = None,
        timeout: float = 5.0,
    ) -> HttpResponse:
        full_url = url
        if params:
            separator = "&" if urllib.parse.urlsplit(url).query else "?"
            full_url = url + separator + urllib.parse.urlencode(params)
        request = urllib.request.Request(  # noqa: S310 - URL host is validated by the adapter.
            full_url,
            data=body.encode("utf-8") if body is not None else None,
            method=method,
            headers=dict(headers or {}),
        )
        opener = urllib.request.build_opener(_SameHostRedirectHandler())
        try:
            with opener.open(request, timeout=timeout) as response:
                return HttpResponse(
                    status_code=response.status,
                    text=response.read().decode("utf-8"),
                )
        except urllib.error.HTTPError as exc:
            # The body is read only to extract a numeric vendor error code in
            # request_with_retry; it is bounded in size and never logged.
            try:
                text = exc.read(4096).decode("utf-8", errors="replace")
            except OSError:
                text = ""
            return HttpResponse(status_code=exc.code, text=text)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise HttpRetryableError(f"Vendor transport failure: {type(exc).__name__}") from exc


def _vendor_status(text: str) -> str | None:
    """Extract only a short upper-case ``status`` token from a JSON error body."""
    if not text:
        return None
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        return None
    status = payload.get("status") if isinstance(payload, Mapping) else None
    if isinstance(status, str) and len(status) <= 41 and status.replace("_", "").isalpha() and status.isupper():
        return status
    return None


def _vendor_code(text: str) -> int | None:
    """Extract only an integer ``code`` from a JSON error body; ignore everything else."""
    if not text:
        return None
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        return None
    code = payload.get("code") if isinstance(payload, Mapping) else None
    if isinstance(code, bool) or not isinstance(code, int):
        return None
    return code


def request_with_retry(
    transport: HttpTransport,
    method: str,
    url: str,
    *,
    params: Mapping[str, str] | None = None,
    headers: Mapping[str, str] | None = None,
    body: str | None = None,
    timeout: float = 5.0,
    max_retries: int = 3,
    backoff_seconds: float = 0.25,
    sleep: Callable[[float], None] = time.sleep,
    retry_statuses: tuple[int, ...] = (429, 500, 502, 503, 504),
) -> HttpResponse:
    """Retry transient failures only; 4xx (except 429) fails immediately."""
    attempts = max(1, max_retries)
    for attempt in range(attempts):
        try:
            response = transport.request(
                method, url, params=params, headers=headers, body=body, timeout=timeout
            )
        except HttpRetryableError:
            if attempt + 1 >= attempts:
                raise
            sleep(backoff_seconds * (2**attempt))
            continue
        if response.status_code in retry_statuses:
            if attempt + 1 >= attempts:
                raise HttpError(response.status_code, "Vendor rate limit or server error")
            sleep(backoff_seconds * (2**attempt))
            continue
        if response.status_code >= 400:
            raise HttpError(
                response.status_code,
                "Vendor rejected the request",
                _vendor_code(response.text),
                _vendor_status(response.text),
            )
        return response
    raise HttpRetryableError("Exhausted vendor retries")
