"""Testes de .mcp.json: só o servidor de documentação, sem segredo."""
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
MCP_TEXT = (ROOT / ".mcp.json").read_text(encoding="utf-8")


class McpTest(unittest.TestCase):
    def test_only_context7_http_https(self):
        servers = json.loads(MCP_TEXT)["mcpServers"]
        self.assertEqual(list(servers), ["context7"])
        self.assertEqual(servers["context7"]["type"], "http")
        self.assertRegex(servers["context7"]["url"], r"^https://mcp\.context7\.com/")

    def test_no_secret(self):
        self.assertNotRegex(MCP_TEXT, re.compile(r"key|token|secret|password|authorization|bearer", re.IGNORECASE))
        self.assertNotRegex(MCP_TEXT, r"[A-Za-z0-9_-]{24,}")
        self.assertNotRegex(MCP_TEXT, r"https://[^/\"]*@|\?")


if __name__ == "__main__":
    unittest.main()
