"""Transport boundary exercised without a Kagi account or network access."""
import json
import unittest
from unittest.mock import patch

import httpx

from plugin_under_test import KagiWebSearchProvider, PACKAGE_NAME

MOD = f"{PACKAGE_NAME}.provider"
SEARCH = b'{"data":{"search":[]}}'


class Body(httpx.SyncByteStream):
    def __init__(self, *chunks, fail=None):
        self.chunks = chunks
        self.fail = fail
        self.reads = 0
        self.closed = False

    def __iter__(self):
        for chunk in self.chunks:
            self.reads += 1
            yield chunk
        if self.fail:
            raise self.fail

    def close(self):
        self.closed = True


class TransportTests(unittest.TestCase):
    def search(self, body, *, status=200, headers=None, clock=None, cap=len(SEARCH), query='example'):
        requests = []

        def handle(request):
            requests.append(request)
            return httpx.Response(status, headers=headers, stream=body)

        with httpx.Client(transport=httpx.MockTransport(handle)) as client:
            with patch(f'{MOD}.get_secret', return_value='test-key'), patch(
                f'{MOD}._SEARCH_RESPONSE_BYTES', cap
            ), patch(f'{MOD}._monotonic', side_effect=clock, return_value=0):
                result = KagiWebSearchProvider(stream=client.stream).search(query)
        return result, requests

    def test_exact_limit_succeeds(self):
        body = Body(SEARCH[:5], SEARCH[5:])
        result, requests = self.search(body)
        self.assertTrue(result['success'], result)
        self.assertEqual(len(requests), 1)
        self.assertTrue(body.closed)

    def test_one_byte_over_limit_closes_without_draining(self):
        body = Body(SEARCH, b' ', b' ')
        result, requests = self.search(body)
        self.assertFalse(result['success'], result)
        self.assertIn('response size limit', result['error'])
        self.assertEqual(body.reads, 2)
        self.assertTrue(body.closed)
        self.assertEqual(len(requests), 1)

    def test_non_success_body_is_never_read(self):
        body = Body(b'private details')
        result, requests = self.search(body, status=429)
        self.assertIn('429', result['error'])
        self.assertEqual(body.reads, 0)
        self.assertTrue(body.closed)
        self.assertEqual(len(requests), 1)

    def test_content_length_can_reject_before_first_read(self):
        body = Body(SEARCH)
        result, _ = self.search(body, headers={'Content-Length': str(len(SEARCH) + 1)})
        self.assertIn('response size limit', result['error'])
        self.assertEqual(body.reads, 0)
        self.assertTrue(body.closed)

    def test_enforces_elapsed_budget_between_reads(self):
        body = Body(SEARCH[:5], SEARCH[5:], b' ')
        result, _ = self.search(body, clock=[0, 0, 1, 21])
        self.assertIn('deadline', result['error'])
        self.assertEqual(body.reads, 2)
        self.assertTrue(body.closed)

    def test_socket_timeout_is_sanitized_and_not_retried(self):
        body = Body(b'{', fail=httpx.ReadTimeout('private details'))
        result, requests = self.search(body)
        self.assertIn('timed out', result['error'])
        self.assertNotIn('private details', result['error'])
        self.assertEqual(len(requests), 1)
        self.assertTrue(body.closed)

    def test_malformed_utf8_json_and_excessive_nesting_are_sanitized(self):
        data = [b'{"private', b'{"private":"\xff"}',
                b'{"data":{"search":[]},"extra":NaN}',
                b'{"data":{"search":[]},"extra":' + b'[' * 1500 + b'0' + b']' * 1500 + b'}']
        for raw in data:
            with self.subTest(size=len(raw)):
                body = Body(raw)
                result, _ = self.search(body, cap=10_000)
                self.assertFalse(result['success'], result)
                self.assertIn('invalid JSON', result['error'])
                self.assertNotIn('private', result['error'])
                self.assertTrue(body.closed)

    def test_query_byte_limit_with_multibyte_characters(self):
        result, requests = self.search(Body(SEARCH), query='é' * 4096)
        self.assertTrue(result['success'], result)
        self.assertEqual(json.loads(requests[0].content)['query'], 'é' * 4096)
        result, requests = self.search(Body(SEARCH), query='é' * 4096 + '!')
        self.assertIn('8192 UTF-8 bytes', result['error'])
        self.assertEqual(requests, [])

    def test_duplicate_key_cannot_hide_excessive_nesting(self):
        raw = b'{"data":{"search":[]},"extra":' + b'[' * 65 + b'0' + b']' * 65 + b',"extra":null}'
        result, _ = self.search(Body(raw), cap=1000)
        self.assertFalse(result['success'], result)
        self.assertIn('invalid JSON', result['error'])

    def test_compressed_response_is_refused_without_reading(self):
        body = Body(b'not safe to expand')
        result, requests = self.search(body, headers={'Content-Encoding': 'gzip'})
        self.assertIn('unsupported content encoding', result['error'])
        self.assertEqual(requests[0].headers['Accept-Encoding'], 'identity')
        self.assertEqual(body.reads, 0)
        self.assertTrue(body.closed)
