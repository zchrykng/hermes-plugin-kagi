"""Exercise real Hermes credential resolution for multiplexed profiles."""
from contextlib import nullcontext
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import httpx
from agent.secret_scope import (
    reset_multiplex_context, reset_secret_scope, set_multiplex_context, set_secret_scope,
)
from hermes_constants import reset_hermes_home_override, set_hermes_home_override
from plugin_under_test import KagiWebSearchProvider


class ScopedCredentialsTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"KAGI_API_KEY": "synthetic-launch-key"})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(reset_multiplex_context, set_multiplex_context(True))

    def test_scoped_key_is_used_for_both_operations(self):
        self.addCleanup(reset_secret_scope, set_secret_scope({"KAGI_API_KEY": "synthetic-served-key"}))
        post = Mock(side_effect=[
            nullcontext(httpx.Response(200, json={"data": {"search": []}})),
            nullcontext(httpx.Response(200, json={"data": []})),
        ])
        provider = KagiWebSearchProvider(stream=post)
        self.assertTrue(provider.is_available())
        self.assertTrue(provider.search("example")["success"])
        provider.extract(["https://example.org/"])
        self.assertEqual(post.call_count, 2)
        for call in post.call_args_list:
            self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer synthetic-served-key")

    def test_missing_or_unbound_scope_does_not_borrow_launch_key(self):
        for scope in ({}, None):
            with self.subTest(scope=scope):
                token = set_secret_scope(scope)
                try:
                    post = Mock()
                    provider = KagiWebSearchProvider(stream=post)
                    self.assertFalse(provider.is_available())
                    self.assertFalse(provider.search("example")["success"])
                    self.assertIn("error", provider.extract(["https://example.org/"])[0])
                    post.assert_not_called()
                finally:
                    reset_secret_scope(token)

    def test_empty_routed_scope_does_not_read_launch_dotenv(self):
        with tempfile.TemporaryDirectory() as home:
            (Path(home) / ".env").write_text("KAGI_API_KEY=synthetic-dotenv-key\n")
            home_token = set_hermes_home_override(home)
            scope_token = set_secret_scope({})
            try:
                os.environ.pop("KAGI_API_KEY", None)
                post = Mock(side_effect=AssertionError("must not send network requests"))
                provider = KagiWebSearchProvider(stream=post)
                self.assertFalse(provider.is_available())
                self.assertFalse(provider.search("example")["success"])
                self.assertIn("error", provider.extract(["https://example.org/"])[0])
                post.assert_not_called()
            finally:
                reset_secret_scope(scope_token)
                reset_hermes_home_override(home_token)
