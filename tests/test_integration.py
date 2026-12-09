"""Exercise discovery and both public tool wrappers with a synthetic Kagi endpoint."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


_PROJECT = Path(__file__).resolve().parents[1]
_PROBE = """
import asyncio
import json
import socket
from unittest.mock import patch

import httpx

from agent.web_search_registry import get_provider
from dotenv import load_dotenv
from hermes_constants import get_hermes_home
from tools.web_tools import web_extract_tool, web_search_tool

load_dotenv(get_hermes_home() / '.env')
url = 'https://example.org/'
requests = []

def handle(request):
    requests.append(request.url.path)
    assert request.headers['authorization'] == 'Bearer test-key'
    if request.url.path == '/api/v1/search':
        return httpx.Response(200, json={'data': {'search': [{'url': url, 'title': 'Example'}]}})
    if request.url.path == '/api/v1/extract':
        assert json.loads(request.content)['pages'] == [{'url': url}]
        return httpx.Response(200, json={'data': [{'url': url, 'markdown': '# Example\\n\\nPage text.'}]})
    raise AssertionError(str(request.url))

with httpx.Client(transport=httpx.MockTransport(handle)) as client:
    with patch('httpx.stream', side_effect=client.stream):
        search = json.loads(web_search_tool('example', 1))
        assert search.get('success'), search
        assert search['data']['web'][0]['url'] == url, search
        provider = get_provider('kagi')
        assert provider.is_available()
        assert provider.get_setup_schema()['env_vars'][0]['key'] == 'KAGI_API_KEY'
        # Mock public DNS resolution only; run the tool's normal policy and safety gates.
        def resolve(host, port, *args, **kwargs):
            address = {'example.org': '93.184.215.14', '127.0.0.1': '127.0.0.1'}[host]
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, port or 0))]
        with patch('socket.getaddrinfo', side_effect=resolve):
            extract = json.loads(asyncio.run(web_extract_tool([url, 'https://127.0.0.1/'])))
        assert 'results' in extract, extract
        assert extract['results'][0]['content'] == '# Example\\n\\nPage text.', extract
        assert 'private or internal' in extract['results'][1]['error'], extract
assert requests == ['/api/v1/search', '/api/v1/extract'], requests
"""


class HermesIntegrationTests(unittest.TestCase):
    def test_plugin_discovery_and_tool_routing_in_an_isolated_home(self):
        with tempfile.TemporaryDirectory(prefix="hermes-kagi-test-") as temp:
            home = Path(temp)
            installed = home / "plugins/kagi"
            installed.mkdir(parents=True)
            for filename in ("__init__.py", "plugin.yaml", "provider.py"):
                shutil.copyfile(_PROJECT / filename, installed / filename)
            (home / ".env").write_text("KAGI_API_KEY=test-key\n", encoding="utf-8")
            (home / "config.yaml").write_text(
                "plugins:\n  enabled: [kagi]\n"
                "web:\n  search_backend: kagi\n  extract_backend: kagi\n  keyless_rescue: false\n",
                encoding="utf-8",
            )
            env = {k: v for k, v in os.environ.items() if not k.startswith(("HERMES_", "KAGI_"))}
            env["HERMES_HOME"] = temp
            run = subprocess.run([sys.executable, "-c", _PROBE], cwd=temp, env=env,
                                 capture_output=True, text=True, timeout=45)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
