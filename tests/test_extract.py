import json
import unittest
from unittest.mock import patch

import httpx

from plugin_under_test import KagiWebSearchProvider, PACKAGE_NAME

_LOOKUP = f"{PACKAGE_NAME}.provider.get_secret"


class ExtractTests(unittest.TestCase):
    def test_invalid_urls_do_not_poison_a_valid_request(self):
        good = "https://example.org/ok"
        invalid = ["https://example.org:abc/page", "https://exa mple.org/page",
                   "https://example.org/" + "x" * 8192]

        def handle(request):
            pages = json.loads(request.content)["pages"]
            if pages != [{"url": good}]:
                return httpx.Response(400)
            return httpx.Response(200, json={"data": [{"url": good, "markdown": "Page"}]})

        with httpx.Client(transport=httpx.MockTransport(handle)) as client:
            with patch(_LOOKUP, return_value="test-key"):
                results = KagiWebSearchProvider(stream=client.stream).extract([*invalid, good])
        self.assertEqual(results[-1]["content"], "Page")
        self.assertTrue(all(row.get("error") for row in results[:-1]))

    def test_failed_middle_batch_does_not_discard_earlier_or_later_pages(self):
        urls = [f"https://example.org/{i}" for i in range(21)]
        replies = []

        def handle(request):
            pages = json.loads(request.content)["pages"]
            replies.append(len(pages))
            if len(replies) == 2:
                return httpx.Response(200, content=b'{"private')
            return httpx.Response(200, json={"data": [{**page, "markdown": "Page"} for page in pages]})

        with httpx.Client(transport=httpx.MockTransport(handle)) as client:
            with patch(_LOOKUP, return_value="test-key"):
                results = KagiWebSearchProvider(stream=client.stream).extract(urls, future_option=True)
        self.assertEqual(replies, [10, 10, 1])
        self.assertEqual([r["url"] for r in results], urls)
        self.assertTrue(all(r["content"] == "Page" for r in [*results[:10], results[-1]]))
        self.assertTrue(all("invalid JSON" in r["error"] and "private" not in r["error"]
                            for r in results[10:20]))

    def test_extraction_preserves_markdown_order_and_per_url_failures(self):
        a, b, c = (f"https://example.org/{p}" for p in "abc")
        invalid = "http://example.org/plain"
        calls = []

        def handle(request):
            calls.append(request)
            self.assertEqual(str(request.url), "https://kagi.com/api/v1/extract")
            self.assertEqual(request.headers["authorization"], "Bearer test-key")
            self.assertEqual(json.loads(request.content), {
                "pages": [{"url": url} for url in (a, b, c)], "format": "json",
            })
            return httpx.Response(200, json={"data": [
                {"url": b, "error": "Origin rejected request"},
                {"url": a, "markdown": "\n# Article\n\n**Body**\n"},
                {"url": "https://example.org/unrelated", "markdown": "Do not misattribute."},
            ]})

        with httpx.Client(transport=httpx.MockTransport(handle)) as client:
            with patch(_LOOKUP, return_value="test-key"):
                provider = KagiWebSearchProvider(stream=client.stream)
                self.assertTrue(provider.supports_extract())
                results = provider.extract([a, invalid, b, c, a], format="markdown")

        self.assertEqual(len(calls), 1)
        self.assertEqual([r["url"] for r in results], [a, invalid, b, c, a])
        self.assertEqual(results[0], {"url": a, "title": "Article", "content": "\n# Article\n\n**Body**\n", "raw_content": "\n# Article\n\n**Body**\n"})
        self.assertIn("HTTPS", results[1]["error"])
        self.assertIn("could not extract", results[2]["error"])
        self.assertIn("no result", results[3]["error"])
        self.assertEqual(results[4], results[0])

    def test_batches_at_ten_and_reports_failed_batch_per_url(self):
        urls = [f"https://example.org/{i}" for i in range(12)]
        batch_sizes = []

        def handle(request):
            pages = json.loads(request.content)["pages"]
            batch_sizes.append(len(pages))
            if len(batch_sizes) == 2:
                return httpx.Response(401)
            return httpx.Response(200, json={"data": [{**page, "markdown": "Page"} for page in pages]})

        with httpx.Client(transport=httpx.MockTransport(handle)) as client:
            with patch(_LOOKUP, return_value="test-key"):
                results = KagiWebSearchProvider(stream=client.stream).extract(urls)
        self.assertEqual(batch_sizes, [10, 2])
        self.assertEqual([r["url"] for r in results], urls)
        self.assertTrue(all(r["content"] == "Page" for r in results[:10]))
        self.assertTrue(all("401" in r["error"] for r in results[10:]))
