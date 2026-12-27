"""npm: check the packed file, try it, and say whether npm already has this version.

`npm publish` itself runs in the workflow. npm trusts the file publish.yml and the environment
"npm" of this repository (trusted publishing), so there is no key anywhere, and the package gets
a provenance statement. npm accepts that only for a package that exists: the very first entry is
made once by a person. The release tool of the maintainers prints the steps for it.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

import smoke
from project import Settings, is_newest, load_settings, npx_command, server_arguments
from web import HttpError, KitError, flag, need, outputs, request, run_main, say

REGISTRY = "https://registry.npmjs.org"
PACKED = Path("npm-package")
KEY_FILES = (".pem", ".key", ".p12", ".npmrc")


def read(package: str, version: str = "", base: str = REGISTRY) -> dict[str, Any] | None:
    """What npm holds about a package or one version of it; None when it is not there."""
    url = f"{base}/{quote(package, safe='@')}" + (f"/{quote(version, safe='')}" if version else "")
    try:
        return dict(request("GET", url).body)
    except HttpError as error:
        if error.status == 404:
            return None
        raise


def state(settings: Settings, base: str = REGISTRY) -> None:
    """Write the step outputs publish and tag. A package npm does not know stops a real run."""
    package, version, dry_run = settings.npm_package, need("VERSION"), flag("DRY_RUN")
    known = read(package, base=base)
    if known is None:
        missing = (
            f"npm has no package {package} yet, and accepts releases from GitHub only for a "
            "package that exists. Its first entry and the trusted publisher are set up once by hand"
        )
        if not dry_run:
            raise KitError(f"{missing}. Nothing was posted to npm.")
        say(f"Dry run: {missing}.", level="warning")
        outputs({"publish": False, "tag": "latest"})
        return
    there = read(package, version, base) is not None
    tag = "latest" if is_newest(version, list(known.get("versions") or {})) else "previous"
    outputs({"publish": not there and not dry_run, "tag": tag})
    if there:
        say(f"npm already has {package} {version}. Nothing to publish.")
    elif dry_run:
        say(f"Dry run: would publish {package} {version} on npm with the tag {tag}.")


def packed_file(folder: Path = PACKED) -> Path:
    """The one file `npm pack` has made."""
    found = sorted(folder.glob("*.tgz"))
    if len(found) != 1:
        raise KitError(f"Expected one npm package, found {len(found)}")
    return found[0]


def _named_files(value: Any) -> list[str]:
    """Every path inside main, types, bin or exports, however deep."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [path for item in value.values() for path in _named_files(item)]
    if isinstance(value, list):
        return [path for item in value for path in _named_files(item)]
    return []


def tarball_problems(settings: Settings, path: Path, version: str) -> list[str]:
    """Look at what users will really get: a forgotten build shows only here."""
    with tarfile.open(path) as archive:
        members = {m.name.split("/", 1)[-1]: m for m in archive.getmembers() if m.isfile()}

        def content(name: str) -> bytes:
            handle = archive.extractfile(members[name])
            return handle.read() if handle else b""

        if "package.json" not in members:
            return ["there is no package.json in it"]
        manifest = json.loads(content("package.json"))
        problems = []
        wanted = {
            "name": settings.npm_package,
            "version": version,
            "homepage": settings.homepage,
        }
        for key, value in wanted.items():
            if manifest.get(key) != value:
                problems.append(f"its {key} is {manifest.get(key)!r}, not {value!r}")
        upper = {name.upper() for name in members}
        for word in ("README", "LICENSE"):
            if not any(name.split(".")[0] == word for name in upper):
                problems.append(f"it has no {word}")
        for name in members:
            last = name.rsplit("/", 1)[-1].lower()
            if last.startswith(".env") or last.endswith(KEY_FILES):
                problems.append(f"it holds {name}, which may be a key")
        entries = [manifest.get(key) for key in ("main", "module", "types", "typings", "exports")]
        for name in dict.fromkeys(_named_files(entries)):
            plain = name.removeprefix("./")
            if "*" in plain:
                continue
            if not {plain, f"{plain}.js", f"{plain.rstrip('/')}/index.js"} & set(members):
                problems.append(f"package.json names {name}, but it is not in the package")
        for name in _named_files(manifest.get("bin")):
            plain = name.removeprefix("./")
            if plain not in members:
                problems.append(f"package.json names {name}, but it is not in the package")
            elif not content(plain).startswith(b"#!"):
                problems.append(f"the command {name} does not start with #!/usr/bin/env node")
    return problems


def check_tarball(settings: Settings, folder: Path = PACKED) -> None:
    """Stop the release when the packed file is not what the settings promise."""
    path = packed_file(folder)
    problems = tarball_problems(settings, path, need("VERSION"))
    if problems:
        raise KitError(f"Nothing was posted. {path.name}: " + "; ".join(problems))
    say(f"The npm package {path.name} is complete.")


def try_server(settings: Settings, folder: Path = PACKED, source: Path = Path("source")) -> None:
    """Install the packed file in an empty folder, start the server, call one harmless tool."""
    manifest = json.loads((source / "package.json").read_text(encoding="utf-8"))
    command = npx_command(manifest)
    if command is None:
        raise KitError("package.json has no command that npx can start")
    path = packed_file(folder).resolve()
    with tempfile.TemporaryDirectory() as name:
        (Path(name) / "package.json").write_text('{"private": true}\n', encoding="utf-8")
        install = ["npm", "install", "--ignore-scripts", "--no-audit", "--no-fund", str(path)]
        done = subprocess.run(install, cwd=name, capture_output=True, text=True, timeout=600)
        if done.returncode:
            raise KitError(f"The npm package cannot be installed: {done.stderr.strip()[-600:]}")
        started = str(Path(name) / "node_modules" / ".bin" / command)
        words = [started, *server_arguments(source, settings.npm_package)]
        answer = smoke.talk(words, settings.smoke_tool, arguments=settings.smoke_arguments)
        say(f"Test run passed. {answer}.")


def wait_for_npm(
    package: str,
    version: str,
    base: str = REGISTRY,
    *,
    rounds: int = 60,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any] | None:
    """A new version can take some minutes to show; None when it does not within ten."""
    for _ in range(rounds):
        page = read(package, version, base)
        if page and page.get("name") == package and page.get("version") == version:
            return page
        sleep(10.0)
    return None


def online(settings: Settings, base: str = REGISTRY, **options: Any) -> None:
    """Read the version back: is it there, with our homepage and the provenance statement?"""
    package, version = settings.npm_package, need("VERSION")
    page = wait_for_npm(package, version, base, **options)
    if page is None:
        raise KitError(f"npm does not show {package} {version} yet. Run the failed jobs again.")
    gaps = []
    if page.get("homepage") != settings.homepage:
        gaps.append("its homepage is not ours")
    if not (page.get("dist") or {}).get("attestations"):
        gaps.append("it has no provenance statement")
    where = f"Online: https://www.npmjs.com/package/{package}"
    say(f"{where}, but {' and '.join(gaps)}." if gaps else where, level="warning" if gaps else "")


def main() -> None:
    settings = load_settings()
    actions: dict[str, Callable[[Settings], None]] = {
        "state": state,
        "check": check_tarball,
        "try": try_server,
        "online": online,
    }
    if len(sys.argv) != 2 or sys.argv[1] not in actions:
        raise KitError("Usage: npm_package.py state|check|try|online")
    actions[sys.argv[1]](settings)


if __name__ == "__main__":
    run_main(main)
