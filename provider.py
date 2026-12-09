"""Kagi's Bearer-authenticated Search and Extract APIs for Hermes."""

import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from agent.secret_scope import UnscopedSecretError, get_secret
from agent.web_search_provider import WebSearchProvider

_API = "https://kagi.com/api/v1"
_KEY = "KAGI_API_KEY"


class KagiAPIError(Exception):
    """An API failure safe to expose without request or response details."""


class KagiWebSearchProvider(WebSearchProvider):
    name = "kagi"
    display_name = "Kagi"

    def __init__(self, *, post=None):
        self._post = post if post is not None else httpx.post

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
        try:
            response = self._post(
                f"{_API}/{operation}",
                headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
                json=payload,
                timeout=20.0,
                follow_redirects=False,
            )
        except httpx.TimeoutException:
            raise KagiAPIError(f"Kagi {operation} request timed out.") from None
        except httpx.RequestError:
            raise KagiAPIError(f"Kagi {operation} could not reach the API.") from None
        if not response.is_success:
            status = response.status_code
            hint = {
                401: " Check your Kagi API key.",
                403: " Check API access and any key restrictions.",
                429: " Rate limit or API usage limit reached.",
            }.get(status, "")
            raise KagiAPIError(f"Kagi {operation} failed (HTTP {status}).{hint}")
        try:
            body = response.json()
        except ValueError:
            raise KagiAPIError(f"Kagi {operation} returned invalid JSON.") from None
        if not isinstance(body, dict) or "data" not in body:
            raise KagiAPIError(f"Kagi {operation} returned an unexpected response.")
        return body

    def search(self, query: str, limit: int = 5) -> dict[str, Any]:
        if not isinstance(query, str) or not query.strip():
            return {"success": False, "error": "Kagi query must be a non-empty string."}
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
                result["error"] = "Kagi Extract requires an HTTPS URL without embedded credentials."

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


def _valid_extract_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.hostname) and parts.username is None
