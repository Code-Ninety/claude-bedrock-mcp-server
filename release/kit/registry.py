"""Official MCP registry: say whether a version is listed, wait for PyPI and npm. No key."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

from npm_package import wait_for_npm
from web import HttpError, KitError, flag, need, outputs, request, run_main, say

REGISTRY = "https://registry.modelcontextprotocol.io"
PYPI = "https://pypi.org"


def is_listed(name: str, version: str, base: str = REGISTRY) -> bool:
    """True when the registry already has this version."""
    url = f"{base}/v0.1/servers/{quote(name, safe='')}/versions/{quote(version, safe='')}"
    try:
        request("GET", url)
    except HttpError as error:
        if error.status == 404:
            return False
        raise
    return True


def wait_for_pypi(
    package: str,
    version: str,
    base: str = PYPI,
    *,
    rounds: int = 24,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """The registry reads the package's description on PyPI, so it has to be visible there."""
    for _ in range(rounds):
        try:
            info = request("GET", f"{base}/pypi/{package}/{version}/json").body["info"]
            if "mcp-name" in (info.get("description") or ""):
                return True
        except HttpError as error:
            if error.status != 404:
                raise
        sleep(5.0)
    return False


def check_npm(server: str, package: str, version: str, **options: Any) -> None:
    """The registry reads the field mcpName of the package on npm and compares it."""
    page = wait_for_npm(package, version, **options)
    if page is None:
        raise KitError(f"npm does not show {package} {version} yet")
    if page.get("mcpName") != server:
        raise KitError(f"npm shows {package} {version} without the mcpName {server}")


def main() -> None:
    if sys.argv[1:] != ["state"]:
        raise KitError("Usage: registry.py state")
    version, dry_run = need("VERSION"), flag("DRY_RUN")
    server = json.loads(Path("source/server.json").read_text(encoding="utf-8"))
    listed = is_listed(server["name"], version)
    outputs({"publish": not listed and not dry_run})
    if listed:
        say(f"The MCP registry already lists {server['name']} {version}. Nothing to do.")
    elif dry_run:
        say(f"Dry run: would list {server['name']} {version} in the MCP registry.")
    else:
        for package in server.get("packages", []):
            if package.get("registryType") == "pypi" and not wait_for_pypi(
                package["identifier"], package["version"]
            ):
                raise KitError(f"PyPI does not show {package['identifier']} {version} yet")
            if package.get("registryType") == "npm":
                check_npm(server["name"], package["identifier"], package["version"])


if __name__ == "__main__":
    run_main(main)
