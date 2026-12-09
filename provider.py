"""Kagi's Bearer-authenticated Search and Extract APIs for Hermes."""

import json
import re
from time import monotonic as _monotonic
from typing import Any
from urllib.parse import urlsplit

import httpx

from agent.secret_scope import UnscopedSecretError, get_secret
from agent.web_search_provider import WebSearchProvider

_API = "https://kagi.com/api/v1"
_KEY = "KAGI_API_KEY"
_QUERY_BYTES = 8192
_URL_BYTES = 8192
_SEARCH_RESPONSE_BYTES = 2 * 1024 * 1024
_EXTRACT_RESPONSE_BYTES = 8 * 1024 * 1024
_JSON_DEPTH = 64
_IO_TIMEOUT = 12.0
_RESPONSE_BUDGET = 20.0


class KagiAPIError(Exception):
    """An API failure safe to expose without request or response details."""


class KagiWebSearchProvider(WebSearchProvider):
    name = "kagi"
    display_name = "Kagi"

    def __init__(self, *, stream=None):
        self._stream = stream if stream is not None else httpx.stream

    def is_available(self) -> bool:
        try:
            return bool((get_secret(_KEY) or "").strip())
        except UnscopedSecretError:
            return False

    def get_setup_schema(self) -> dict[str, Any]:
        return {
            "name": self.display_name,
            "badge": "paid",
            "tag": "Kagi web search and markdown page extraction.",
            "env_vars": [{"key": _KEY, "prompt": "Kagi API key", "url": "https://kagi.com/api/keys"}],
        }

    def _request(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            key = (get_secret(_KEY) or "").strip()
        except UnscopedSecretError:
            raise KagiAPIError("Kagi credentials unavailable in this profile.") from None
        if not key:
            raise KagiAPIError(f"{_KEY} is not set. Create a key at https://kagi.com/api/keys.")
        limit = _SEARCH_RESPONSE_BYTES if operation == "search" else _EXTRACT_RESPONSE_BYTES
        deadline = _monotonic() + _RESPONSE_BUDGET
        raw = bytearray()
        try:
            with self._stream(
                "POST", f"{_API}/{operation}",
                headers={"Authorization": f"Bearer {key}", "Accept": "application/json",
                         "Accept-Encoding": "identity"},
                json=payload, timeout=_IO_TIMEOUT, follow_redirects=False,
            ) as response:
                _check_deadline(operation, deadline)
                if not response.is_success:
                    status = response.status_code
                    hint = {
                        401: " Check your Kagi API key.",
                        403: " Check API access and any key restrictions.",
                        429: " Rate limit or API usage limit reached.",
                    }.get(status, "")
                    raise KagiAPIError(f"Kagi {operation} failed (HTTP {status}).{hint}")
                # Do not let a compressed chunk expand before its size can be checked.
                encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
                if encoding != "identity":
                    raise KagiAPIError(f"Kagi {operation} returned an unsupported content encoding.")
                length = response.headers.get("Content-Length", "").strip().lstrip("0")
                if length.isascii() and length.isdecimal() and (
                    len(length) > len(str(limit)) or int(length) > limit
                ):
                    raise KagiAPIError(f"Kagi {operation} exceeded the response size limit.")
                for chunk in response.iter_bytes():
                    _check_deadline(operation, deadline)
                    if len(chunk) > limit - len(raw):
                        raise KagiAPIError(f"Kagi {operation} exceeded the response size limit.")
                    raw.extend(chunk)
                _check_deadline(operation, deadline)
        except httpx.TimeoutException:
            raise KagiAPIError(f"Kagi {operation} request timed out.") from None
        except httpx.RequestError:
            raise KagiAPIError(f"Kagi {operation} could not reach the API.") from None
        try:
            body = json.loads(raw.decode("utf-8"), parse_constant=_invalid_constant,
                              object_pairs_hook=_unique_object)
            _check_json_depth(body)
        except (ValueError, RecursionError):
            raise KagiAPIError(f"Kagi {operation} returned invalid JSON.") from None
        if not isinstance(body, dict) or "data" not in body:
            raise KagiAPIError(f"Kagi {operation} returned an unexpected response.")
        return body

    def search(self, query: str, limit: int = 5) -> dict[str, Any]:
        if not isinstance(query, str) or not query.strip():
            return {"success": False, "error": "Kagi query must be a non-empty string."}
        try:
            if len(query) > _QUERY_BYTES or len(query.encode("utf-8")) > _QUERY_BYTES:
                return {"success": False, "error": f"Kagi query must be at most {_QUERY_BYTES} UTF-8 bytes."}
        except UnicodeEncodeError:
            return {"success": False, "error": "Kagi query must be valid UTF-8."}
        if type(limit) is not int or not 1 <= limit <= 1024:
            return {"success": False, "error": "Kagi limit must be an integer from 1 to 1024."}
        try:
            body = self._request("search", {
                "query": query, "limit": limit, "workflow": "search", "format": "json",
            })
            if body.get("error") or body.get("errors"):
                raise KagiAPIError("Kagi search returned an API error.")
            data = body["data"]
            if not isinstance(data, dict) or not isinstance(data.get("search", []), list):
                raise KagiAPIError("Kagi search returned an unexpected response.")
        except KagiAPIError as exc:
            return {"success": False, "error": str(exc)}
        hits = []
        for row in data.get("search", []):
            if not isinstance(row, dict) or not isinstance(row.get("url"), str) or not row["url"]:
                continue
            title, snippet = row.get("title"), row.get("snippet")
            hits.append({
                "url": row["url"],
                "title": title if isinstance(title, str) else "",
                "description": snippet if isinstance(snippet, str) else "",
                "position": len(hits) + 1,
            })
            if len(hits) == limit:
                break
        return {"success": True, "data": {"web": hits}}

    def supports_extract(self) -> bool:
        return True

    def extract(self, urls: list[str], **kwargs: Any) -> list[dict[str, Any]]:
        # Kagi returns markdown in the JSON envelope; Hermes handles truncation.
        results = {}
        valid = []
        for url in dict.fromkeys(urls):
            result = {"url": url, "title": "", "content": "", "raw_content": ""}
            results[url] = result
            if _valid_extract_url(url):
                valid.append(url)
            else:
                result["error"] = f"Kagi Extract requires a valid HTTPS URL without credentials (at most {_URL_BYTES} UTF-8 bytes)."

        for start in range(0, len(valid), 10):
            batch = valid[start:start + 10]
            try:
                rows = self._request("extract", {
                    "pages": [{"url": url} for url in batch], "format": "json",
                })["data"]
                if not isinstance(rows, list):
                    raise KagiAPIError("Kagi extract returned an unexpected response.")
            except KagiAPIError as exc:
                for url in batch:
                    results[url]["error"] = str(exc)
                continue

            # Never associate content by position: the API can omit or reorder results.
            by_url = {row["url"]: row for row in rows
                      if isinstance(row, dict) and isinstance(row.get("url"), str)}
            for url in batch:
                result = results[url]
                row = by_url.get(url)
                if row is None:
                    result["error"] = "Kagi returned no result for this URL."
                    continue
                markdown = row.get("markdown")
                if row.get("error") or not isinstance(markdown, str) or not markdown.strip():
                    result["error"] = "Kagi could not extract this page."
                    continue
                heading = re.match(r"^#{1,6}[ \t]+([^\r\n]+)", markdown.lstrip())
                result.update(title=heading[1].strip() if heading else "",
                              content=markdown, raw_content=markdown)
        return [results[url].copy() for url in urls]


def _check_deadline(operation: str, deadline: float) -> None:
    if _monotonic() >= deadline:
        raise KagiAPIError(f"Kagi {operation} exceeded the response deadline.")


def _invalid_constant(value: str) -> None:
    raise ValueError(f"Non-JSON constant: {value}")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON object key")
    return obj


def _check_json_depth(value: Any, remaining: int = _JSON_DEPTH) -> None:
    if isinstance(value, (dict, list)):
        if remaining == 0:
            raise ValueError("JSON nesting limit exceeded")
        for child in value.values() if isinstance(value, dict) else value:
            _check_json_depth(child, remaining - 1)


def _valid_extract_url(url: str) -> bool:
    try:
        if len(url) > _URL_BYTES or len(url.encode("utf-8")) > _URL_BYTES:
            return False
        if any(c.isspace() or ord(c) < 32 or c in "\\\x7f" for c in url):
            return False
        parts = urlsplit(url)
        port = parts.port  # Access validates syntax and range.
        return parts.scheme == "https" and bool(parts.hostname) and parts.username is None and port != 0
    except ValueError:
        return False
