"""Reusable strictly read-only HTTP JSON client for telemetry & control-plane APIs.

Shared by Loki, Prometheus, and future read-only HTTP integrations (e.g. Semaphore UI
dry-runs or a read-only Docker socket proxy) so timeout, auth, and error handling live
in one place.
"""

from __future__ import annotations

from typing import Any

import httpx


class HttpClientError(Exception):
    """Raised when a read-only HTTP API call fails."""


class ReadOnlyHttpClient:
    """Thin GET-only wrapper around ``httpx.Client`` with unified error handling."""

    def __init__(
        self,
        base_url: str,
        *,
        service_label: str = "http",
        timeout_sec: float = 10.0,
        bearer_token: str | None = None,
        headers: dict[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.service_label = service_label
        self.timeout_sec = timeout_sec

        merged_headers: dict[str, str] = {"Accept": "application/json"}
        if headers:
            merged_headers.update(headers)
        if bearer_token:
            merged_headers["Authorization"] = f"Bearer {bearer_token}"

        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout_sec,
            headers=merged_headers,
            transport=transport,
        )

    def get_json(
        self,
        endpoint: str,
        *,
        params: dict[str, str | int | float] | None = None,
    ) -> dict[str, Any]:
        """Perform a strictly read-only HTTP GET and return the parsed JSON object."""
        path = endpoint if endpoint.startswith("/") else f"/{endpoint}"
        try:
            response = self._client.get(path, params=params)
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            raise HttpClientError(
                f"{self.service_label} request timed out after {self.timeout_sec}s "
                f"({self.base_url}{path})."
            ) from exc
        except httpx.ConnectError as exc:
            raise HttpClientError(
                f"Could not connect to {self.service_label} at {self.base_url}{path}."
            ) from exc
        except httpx.HTTPStatusError as exc:
            body_preview = exc.response.text[:300].strip()
            raise HttpClientError(
                f"{self.service_label} returned HTTP {exc.response.status_code} "
                f"for {path}: {body_preview}"
            ) from exc
        except httpx.HTTPError as exc:
            raise HttpClientError(
                f"{self.service_label} HTTP error for {path}: {exc}"
            ) from exc

        try:
            payload: Any = response.json()
        except ValueError as exc:
            raise HttpClientError(
                f"{self.service_label} returned non-JSON payload for {path}."
            ) from exc

        if not isinstance(payload, dict):
            raise HttpClientError(
                f"{self.service_label} returned unexpected JSON type "
                f"{type(payload).__name__} (expected object)."
            )
        return payload

    def close(self) -> None:
        self._client.close()
