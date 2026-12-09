from contextlib import nullcontext
import json
import unittest
from unittest.mock import patch

import httpx

from plugin_under_test import KagiWebSearchProvider, PACKAGE_NAME

_LOOKUP = f"{PACKAGE_NAME}.provider.get_secret"


class SearchTests(unittest.TestCase):
    def test_invalid_query_or_limit_is_rejected_before_http(self):
        provider = KagiWebSearchProvider(stream=lambda *a, **kw: self.fail("unexpected HTTP call"))
        with patch(_LOOKUP, return_value="test-key"):
            for query, limit in [("", 1), (None, 1), ("example", 0), ("example", True)]:
                with self.subTest(query=query, limit=limit):
                    self.assertFalse(provider.search(query, limit)["success"])

    def test_redirect_cannot_forward_authentication(self):
        calls = []

        def handle(request):
            calls.append(request.url.host)
            return httpx.Response(307, headers={"Location": "https://example.org/"})

        with httpx.Client(transport=httpx.MockTransport(handle), follow_redirects=True) as client:
            with patch(_LOOKUP, return_value="test-key"):
                result = KagiWebSearchProvider(stream=client.stream).search("example")
        self.assertFalse(result["success"])
        self.assertEqual(calls, ["kagi.com"])

    def test_error_envelope_is_not_an_empty_success(self):
        response = httpx.Response(200, json={"data": {}, "errors": [{"message": "private detail"}]})
        with patch(_LOOKUP, return_value="test-key"):
            result = KagiWebSearchProvider(stream=lambda *a, **kw: nullcontext(response)).search("example")
        self.assertFalse(result["success"])
        self.assertNotIn("private detail", result["error"])

    def test_search_sends_bearer_post_and_normalizes_organic_results(self):
        def handle(request):
            self.assertEqual(str(request.url), "https://kagi.com/api/v1/search")
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.headers["authorization"], "Bearer test-key")
            self.assertEqual(json.loads(request.content), {
                "query": "site:example.org example", "limit": 2,
                "workflow": "search", "format": "json",
            })
            return httpx.Response(200, json={"data": {
                "search": [
                    {"title": "bad row"},
                    {"url": "https://example.org", "title": "Example", "snippet": "A snippet"},
                    {"url": "https://example.org/2", "title": "Second"},
                    {"url": "https://example.org/3", "title": "Third"},
                ],
                "video": [{"url": "https://example.org/video", "title": "Video"}],
            }})

        with httpx.Client(transport=httpx.MockTransport(handle)) as client:
            with patch(_LOOKUP, return_value="test-key"):
                provider = KagiWebSearchProvider(stream=client.stream)
                self.assertTrue(provider.is_available())
                result = provider.search("site:example.org example", 2)
        self.assertEqual(result, {"success": True, "data": {"web": [
            {"title": "Example", "url": "https://example.org", "description": "A snippet", "position": 1},
            {"title": "Second", "url": "https://example.org/2", "description": "", "position": 2},
        ]}})

    def test_missing_key_never_calls_http(self):
        with patch(_LOOKUP, return_value=""):
            provider = KagiWebSearchProvider(stream=lambda *a, **kw: self.fail("unexpected HTTP call"))
            self.assertFalse(provider.is_available())
            self.assertIn("KAGI_API_KEY", provider.search("example")["error"])

    def test_rate_limit_is_safe_and_not_retried(self):
        calls = []

        def handle(request):
            calls.append(request)
            return httpx.Response(429, text="private upstream data and test-key")

        with httpx.Client(transport=httpx.MockTransport(handle)) as client:
            with patch(_LOOKUP, return_value="test-key"):
                result = KagiWebSearchProvider(stream=client.stream).search("example")
        self.assertFalse(result["success"])
        self.assertIn("429", result["error"])
        self.assertNotIn("test-key", result["error"])
        self.assertEqual(len(calls), 1)

    def test_unexpected_response_is_not_reported_as_no_matches(self):
        with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"data": []}))) as client:
            with patch(_LOOKUP, return_value="test-key"):
                result = KagiWebSearchProvider(stream=client.stream).search("example")
        self.assertFalse(result["success"])
