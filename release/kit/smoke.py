"""Start an MCP server, talk to it over standard input and output, call one harmless tool.

Usage: smoke.py TOOL -- COMMAND...
"""

from __future__ import annotations

import contextlib
import json
import queue
import subprocess
import sys
import threading
import time
from typing import IO, Any

from web import KitError, run_main, say


def _reader(stream: IO[str], lines: queue.Queue[str | None]) -> None:
    for line in stream:
        lines.put(line)
    lines.put(None)


def _answer(lines: queue.Queue[str | None], wanted: int, deadline: float) -> Any:
    while True:
        try:
            line = lines.get(timeout=max(0.1, deadline - time.monotonic()))
        except queue.Empty:
            raise KitError("The server did not answer in time") from None
        if line is None:
            raise KitError("The server stopped before it answered")
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("id") == wanted:
            if "error" in message:
                raise KitError(f"The server answered with an error: {message['error']}")
            return message["result"]


def talk(
    command: list[str],
    tool: str,
    timeout: float = 120.0,
    arguments: dict[str, Any] | None = None,
) -> str:
    """Initialise, list the tools, call one, and return a one-line result."""
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    assert process.stdin and process.stdout
    stdin = process.stdin
    lines: queue.Queue[str | None] = queue.Queue()
    reader = threading.Thread(target=_reader, args=(process.stdout, lines), daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout

    def send(method: str, params: dict[str, Any], number: int | None = None) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
        if number is not None:
            message["id"] = number
        try:
            stdin.write(json.dumps(message) + "\n")
            stdin.flush()
        except BrokenPipeError:
            raise KitError("The server stopped before it answered") from None

    try:
        client = {"name": "release-kit", "version": "1.0"}
        hello = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": client}
        send("initialize", hello, 1)
        info = _answer(lines, 1, deadline)["serverInfo"]
        send("notifications/initialized", {})
        send("tools/list", {}, 2)
        names = [entry["name"] for entry in _answer(lines, 2, deadline)["tools"]]
        if tool not in names:
            raise KitError(f"The server has no tool {tool}; it has {', '.join(names)}")
        send("tools/call", {"name": tool, "arguments": arguments or {}}, 3)
        result = _answer(lines, 3, deadline)
        if result.get("isError"):
            raise KitError(f"The tool {tool} reported an error: {result.get('content')}")
        return f"{info['name']} {info['version']}: {len(names)} tools, {tool} answered"
    finally:
        process.kill()
        process.wait()
        with contextlib.suppress(BrokenPipeError):
            stdin.close()
        reader.join(5.0)
        process.stdout.close()


def main() -> None:
    if len(sys.argv) < 4 or sys.argv[2] != "--":
        raise KitError("Usage: smoke.py TOOL -- COMMAND...")
    say(f"Test run passed. {talk(sys.argv[3:], sys.argv[1])}.")


if __name__ == "__main__":
    run_main(main)
