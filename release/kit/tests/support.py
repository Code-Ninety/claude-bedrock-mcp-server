"""A small web server on this machine that stands in for the sites. No key, no network."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import unittest.mock
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

KIT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KIT))

from project import Settings, parse_settings

KEY = "not-a-real-key-123"
Answer = tuple[int, Any]
Route = Callable[[str, str, bytes], Answer]


def raw_settings() -> dict[str, Any]:
    """Complete settings of a project that does not exist."""
    return {
        "name": "Example MCP Server",
        "organisation": "Code Ninety",
        "account": "codeninety",
        "repository": "Code-Ninety/example",
        "licence": "MIT",
        "usage": "pip install example-server\nexample-server",
        "package": "example-server",
        "npm_package": "example-server",
        "image": "example-server",
        "homepage": "https://codeninety.com/services/example",
        "maintainer": "Code Ninety, example & more",
        "keywords": ["MCP", "MCP server", "Example 2.0", "sample-data", "Python"],
        "short_text": "An example <server>.",
        "about": "It does one thing & does it well.",
        "sample_mode": "It starts with sample data.",
        "smoke_tool": "status",
        "needs": ["An account"],
        "live_env": ["MODE=live", "EXAMPLE_KEY"],
        "image_extras": ["aws"],
        "sites": {
            "npm": False,
            **dict.fromkeys(
                ("pypi", "mcp_registry", "dockerhub", "anaconda", "zenodo", "codeberg"), True
            ),
        },
    }


def settings(**changes: Any) -> Settings:
    return parse_settings({**raw_settings(), **changes})


def npm_settings(**changes: Any) -> Settings:
    """The same project written in TypeScript: npm, MCP registry, Zenodo and Codeberg."""
    on = ("npm", "mcp_registry", "zenodo", "codeberg")
    sites = {site: site in on for site in raw_settings()["sites"]}
    plain = {"package": "", "image": "", "sample_mode": "", "image_extras": [], "live_env": []}
    return settings(**{**plain, "sites": sites, **changes})


def package_json(**changes: Any) -> dict[str, Any]:
    """A package.json that fits npm_settings()."""
    raw = raw_settings()
    return {
        "name": "example-server",
        "version": "1.2.3",
        "description": raw["short_text"],
        "homepage": raw["homepage"],
        "license": "MIT",
        "keywords": ["mcp", "mcp-server", "example-2.0", "sample-data", "python"],
        "repository": {"type": "git", "url": "git+https://github.com/Code-Ninety/example.git"},
        "mcpName": "io.github.Code-Ninety/example",
        "files": ["dist"],
        "main": "./dist/index.js",
        "bin": {"example-server": "dist/cli.js"},
        **changes,
    }


class SiteTest(unittest.TestCase):
    """Starts the server for a test and records every request."""

    def setUp(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        keep = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}
        self.summary = self.folder / "summary"
        self.output = self.folder / "output"
        environment = {
            **keep,
            "GITHUB_STEP_SUMMARY": str(self.summary),
            "GITHUB_OUTPUT": str(self.output),
        }
        patcher = unittest.mock.patch.dict(os.environ, environment, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def serve(self, route: Route) -> str:
        """Answer requests with route(method, path, body) and return the base address."""
        calls = self.calls

        class Handler(BaseHTTPRequestHandler):
            def _do(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                calls.append((self.command, self.path, self.headers.get("Authorization") or ""))
                status, answer = route(self.command, self.path, body)
                raw = b"" if answer is None else json.dumps(answer).encode()
                self.send_response(status)
                if status in (301, 302):
                    self.send_header("Location", answer["to"])
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _do  # noqa: N815

            def log_message(self, format: str, *args: Any) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def writes(self) -> list[tuple[str, str]]:
        """Every request that could change something."""
        return [(method, path) for method, path, _ in self.calls if method != "GET"]

    @contextlib.contextmanager
    def quiet(self) -> Iterator[io.StringIO]:
        """Catch what is printed."""
        with contextlib.redirect_stdout(io.StringIO()) as text:
            yield text
