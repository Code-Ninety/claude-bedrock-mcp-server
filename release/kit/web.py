"""HTTP, file and GitHub Actions helpers shared by the release kit. Standard library only."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http.client import HTTPMessage
from pathlib import Path
from typing import IO, Any
from urllib.parse import urlsplit

USER_AGENT = "release-kit/1.0"
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


class KitError(Exception):
    """A problem the person running the release has to know about."""


class HttpError(KitError):
    """An HTTP answer that was not expected."""

    def __init__(self, method: str, url: str, status: int, detail: str) -> None:
        super().__init__(f"{method} {url} answered {status}: {detail}")
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib repeats the Authorization header at the new address, so never follow a redirect."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


@dataclass(frozen=True)
class Response:
    """Status code and decoded JSON body (None when the body is empty or not JSON)."""

    status: int
    body: Any


def scrub(text: str, secret: str | None) -> str:
    """Take a key out of a text before it is shown."""
    return text.replace(secret, "[key]") if secret else text


def request(
    method: str,
    url: str,
    *,
    token: str | None = None,
    scheme: str = "Bearer",
    payload: Any = None,
    data: bytes | None = None,
    accept: str = "application/json",
    ok: tuple[int, ...] = (200, 201, 202, 204),
    timeout: float = 60.0,
    tries: int = 3,
    sleep: Callable[[float], None] = time.sleep,
) -> Response:
    """Send one request. Only GET is repeated on a temporary error; a write never is."""
    parts = urlsplit(url)
    if parts.scheme != "https" and parts.hostname != "127.0.0.1":
        raise KitError(f"Refusing an address without https: {url}")
    headers = {"User-Agent": USER_AGENT, "Accept": accept}
    if token:
        headers["Authorization"] = f"{scheme} {token}"
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    elif data is not None:
        headers["Content-Type"] = "application/octet-stream"
    attempts = tries if method == "GET" else 1
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with _OPENER.open(req, timeout=timeout) as answer:
                status, raw = answer.status, answer.read()
        except urllib.error.HTTPError as error:
            status, raw = error.code, error.read()
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            if attempt < attempts:
                sleep(2.0 * attempt)
                continue
            raise KitError(f"{method} {url} failed: {scrub(str(error), token)}") from None
        if status in ok:
            try:
                return Response(status, json.loads(raw) if raw.strip() else None)
            except ValueError:
                return Response(status, None)
        if status in RETRY_STATUS and attempt < attempts:
            sleep(2.0 * attempt)
            continue
        detail = " ".join(raw.decode("utf-8", "replace").split())[:400]
        raise HttpError(method, url, status, scrub(detail, token))
    raise AssertionError("unreachable")


def file_hash(path: Path, algorithm: str) -> str:
    """Hash of a file, for comparing it with what a site already holds."""
    return hashlib.new(algorithm, path.read_bytes(), usedforsecurity=False).hexdigest()


def flag(name: str) -> bool:
    """Read a true/false environment variable; anything else is an error, never a guess."""
    value = os.environ.get(name, "").strip().lower()
    if value not in {"true", "false"}:
        raise KitError(f"{name} must be true or false, not {value!r}")
    return value == "true"


def need(name: str) -> str:
    """Read an environment variable that must be set, without ever showing its value."""
    value = os.environ.get(name, "").strip()
    if not value:
        raise KitError(f"{name} is empty. Is the secret shared with this repository?")
    return value


def _append(variable: str, text: str) -> None:
    target = os.environ.get(variable)
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(text)


def outputs(values: Mapping[str, str | bool]) -> None:
    """Hand values to the next steps of the job."""
    for name, value in values.items():
        text = str(value).lower() if isinstance(value, bool) else value
        if "\n" in text:
            _append("GITHUB_OUTPUT", f"{name}<<KIT_END\n{text}\nKIT_END\n")
        else:
            _append("GITHUB_OUTPUT", f"{name}={text}\n")
        print(f"{name}: {text}")


def say(text: str, *, level: str = "") -> None:
    """Write a line to the log and the run's summary page; level: notice, warning or error."""
    print(text)
    if level:
        escaped = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(f"::{level}::{escaped}")
    _append("GITHUB_STEP_SUMMARY", text + "\n\n")


def run_main(main: Callable[[], None]) -> None:
    """Run a script and turn a known problem into one clear line and exit code 1."""
    try:
        main()
    except KitError as error:
        say(str(error), level="error")
        sys.exit(1)
