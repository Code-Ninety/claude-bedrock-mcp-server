"""The project's settings file and the checks that stop a release before anything is posted."""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from web import KitError

SITES = ("pypi", "npm", "mcp_registry", "dockerhub", "anaconda", "zenodo", "codeberg")
NEEDS_WHEEL = ("pypi", "dockerhub", "anaconda")
NPM_REGISTRY = "https://registry.npmjs.org"
HOME_PREFIX = "https://codeninety.com/"
TEXT_FIELDS = (
    "name",
    "organisation",
    "account",
    "repository",
    "homepage",
    "maintainer",
    "licence",
    "short_text",
    "about",
    "usage",
    "package",
    "npm_package",
    "image",
    "sample_mode",
    "smoke_tool",
)
# These may be left out when every site that uses them is off.
ONLY_FOR = {
    "package": NEEDS_WHEEL,
    "npm_package": ("npm",),
    "image": ("dockerhub",),
    "sample_mode": NEEDS_WHEEL,
    "smoke_tool": ("dockerhub",),
}
LIST_FIELDS = ("keywords", "needs", "live_env", "image_extras")
SHORT_TEXT_LIMIT = 100
MAINTAINER_LIMIT = 60
TOPIC_LIMIT = 35  # Codeberg
NPM_NAME = re.compile(r"(?=.{1,214}$)(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*")
SETTINGS_FILE = Path(__file__).resolve().parent.parent / "settings.json"


@dataclass(frozen=True)
class Settings:
    """Contents of release/settings.json."""

    name: str
    organisation: str
    account: str
    repository: str
    homepage: str
    maintainer: str
    licence: str
    short_text: str
    about: str
    usage: str
    package: str
    npm_package: str
    image: str
    sample_mode: str
    smoke_tool: str
    smoke_arguments: dict[str, Any]
    keywords: tuple[str, ...]
    needs: tuple[str, ...]
    live_env: tuple[str, ...]
    image_extras: tuple[str, ...]
    sites: dict[str, bool]

    @property
    def github(self) -> str:
        return f"https://github.com/{self.repository}"

    @property
    def repo_name(self) -> str:
        return self.repository.split("/")[1]

    @property
    def image_ref(self) -> str:
        return f"{self.account}/{self.image}"


@dataclass(frozen=True)
class Manifest:
    """What pyproject.toml says about the package."""

    name: str
    version: str
    summary: str
    licence: str
    requires_python: str
    dependencies: tuple[str, ...]
    extras: dict[str, tuple[str, ...]]
    commands: dict[str, str]
    homepage: str


def homepage_problem(value: str) -> str | None:
    """Say what is wrong with a homepage, or None."""
    if not value:
        return "the homepage is missing"
    parts = urlsplit(value)
    if not value.startswith(HOME_PREFIX) or parts.netloc != "codeninety.com":
        return f"the homepage {value} is not inside {HOME_PREFIX}"
    if parts.query or parts.fragment or any(c.isspace() for c in value):
        return f"the homepage {value} must be a plain page address"
    return None


def topic(keyword: str) -> str:
    """The keyword as a Codeberg topic: small letters, with - for each space."""
    return "-".join(keyword.lower().split())


def keyword_problems(value: Any) -> list[str]:
    """Check the number of keywords and that each one can also be a Codeberg topic."""
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        return []  # reported with the other lists
    problems = []
    topics = [topic(v) for v in value]
    if not 5 <= len(topics) <= 10 or len(set(topics)) != len(topics):
        problems.append("keywords must hold 5 to 10 different terms")
    for word, name in zip(value, topics, strict=True):
        if len(name) > TOPIC_LIMIT or not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", name):
            problems.append(
                f"keyword {word!r} may only hold letters, digits, spaces, . and -, "
                f"and at most {TOPIC_LIMIT} characters"
            )
    return problems


def _optional(key: str, sites: Any) -> bool:
    """True when no site that is on uses this field."""
    users = ONLY_FOR.get(key)
    return users is not None and isinstance(sites, dict) and not any(sites.get(s) for s in users)


def parse_settings(raw: Any) -> Settings:
    """Check every field and report all problems at once."""
    if not isinstance(raw, dict):
        raise KitError("release/settings.json must hold one JSON object")
    problems: list[str] = []
    known = {*TEXT_FIELDS, *LIST_FIELDS, "smoke_arguments", "sites"}
    problems += [f"unknown field: {key}" for key in sorted(set(raw) - known)]
    if not isinstance(raw.get("smoke_arguments", {}), dict):
        problems.append("smoke_arguments must be an object: what smoke_tool is called with")
    sites = raw.get("sites")
    for key in TEXT_FIELDS:
        value = raw.get(key)
        if key == "homepage" or (value in (None, "") and _optional(key, sites)):
            continue
        if not isinstance(value, str) or not value.strip():
            problems.append(f"{key} is missing")
    for key in LIST_FIELDS:
        value = raw.get(key)
        if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
            problems.append(f"{key} must be a list of texts (it may be empty)")
    homepage = raw.get("homepage")
    wrong = homepage_problem(homepage if isinstance(homepage, str) else "")
    if wrong:
        problems.append(wrong)
    if len(str(raw.get("short_text", ""))) > SHORT_TEXT_LIMIT:
        problems.append(f"short_text is longer than {SHORT_TEXT_LIMIT} characters")
    maintainer = str(raw.get("maintainer", ""))
    if len(maintainer) > MAINTAINER_LIMIT or re.search(r"[\[\]()<>*_`\\\n]", maintainer):
        problems.append(
            f"maintainer must be plain text of at most {MAINTAINER_LIMIT} characters, "
            "without brackets or formatting"
        )
    problems += keyword_problems(raw.get("keywords"))
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", str(raw.get("repository", ""))):
        problems.append("repository must look like Owner/name")
    for key in ("account", "image"):
        value = raw.get(key)
        if value and not re.fullmatch(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", str(value)):
            problems.append(f"{key} may only hold small letters, digits and single . _ -")
    npm_name = raw.get("npm_package")
    if npm_name and not NPM_NAME.fullmatch(str(npm_name)):
        problems.append("npm_package must look like name or @scope/name, in small letters")
    texts = [str(raw.get(k, "")) for k in TEXT_FIELDS if k != "homepage"]
    for key in LIST_FIELDS:
        texts += [str(v) for v in raw.get(key) or []]
    if any(re.search(r"codeninety\.com", text) for text in texts):
        problems.append("only the homepage field may name codeninety.com")
    if (
        not isinstance(sites, dict)
        or set(sites) != set(SITES)
        or not all(isinstance(v, bool) for v in sites.values())
    ):
        problems.append(f"sites must say true or false for each of: {', '.join(SITES)}")
    if problems:
        raise KitError("release/settings.json is not complete: " + "; ".join(problems))
    values: dict[str, Any] = {key: (raw.get(key) or "").strip() for key in TEXT_FIELDS}
    values.update({key: tuple(raw[key]) for key in LIST_FIELDS})
    arguments = dict(raw.get("smoke_arguments", {}))
    return Settings(**values, smoke_arguments=arguments, sites=dict(raw["sites"]))


def load_settings(path: Path = SETTINGS_FILE) -> Settings:
    """Read release/settings.json."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise KitError(f"{path} is missing") from None
    except ValueError as error:
        raise KitError(f"{path} is not valid JSON: {error}") from None
    return parse_settings(raw)


def load_manifest(source: Path) -> Manifest | None:
    """Read pyproject.toml, or None when the project has none."""
    path = source / "pyproject.toml"
    if not path.is_file():
        return None
    data = tomllib.loads(path.read_text(encoding="utf-8")).get("project", {})
    licence = data.get("license", "")
    urls = {key.lower(): value for key, value in data.get("urls", {}).items()}
    return Manifest(
        name=data.get("name", ""),
        version=data.get("version", ""),
        summary=data.get("description", ""),
        licence=licence.get("text", "") if isinstance(licence, dict) else licence,
        requires_python=data.get("requires-python", ""),
        dependencies=tuple(data.get("dependencies", ())),
        extras={k: tuple(v) for k, v in data.get("optional-dependencies", {}).items()},
        commands=dict(data.get("scripts", {})),
        homepage=urls.get("homepage", ""),
    )


def check_release(settings: Settings, source: Path, version: str) -> list[str]:
    """Compare settings, package files, server.json and the tag; return every difference."""
    problems: list[str] = []
    manifest = load_manifest(source)
    if manifest:
        problems += _compare("pyproject.toml", settings.homepage, version, manifest)
        if manifest.licence != settings.licence:
            problems.append(f"pyproject.toml has the licence {manifest.licence!r}")
        if manifest.name != settings.package:
            problems.append(f"pyproject.toml names the package {manifest.name!r}")
        if settings.package not in manifest.commands:
            problems.append(f"pyproject.toml has no command called {settings.package}")
        missing = [extra for extra in settings.image_extras if extra not in manifest.extras]
        problems += [f"pyproject.toml has no optional group {extra!r}" for extra in missing]
    elif any(settings.sites[site] for site in NEEDS_WHEEL):
        problems.append("pyproject.toml is missing")
    if settings.sites["npm"]:
        problems += npm_problems(settings, source, version)
    server_file = source / "server.json"
    if server_file.is_file():
        server = json.loads(server_file.read_text(encoding="utf-8"))
        if server.get("websiteUrl", "") != settings.homepage:
            problems.append(f"server.json has the homepage {server.get('websiteUrl')!r}")
        numbers = {server.get("version"), *(p.get("version") for p in server.get("packages", []))}
        if numbers != {version}:
            problems.append(f"server.json has the version {sorted(map(str, numbers))}")
        if settings.sites["mcp_registry"]:
            problems += _npm_server_problems(settings, source, server)
    elif settings.sites["mcp_registry"]:
        problems.append("server.json is missing")
    return problems


def load_package_json(source: Path) -> dict[str, Any] | None:
    """Read package.json, or None when the project has none."""
    path = source / "package.json"
    return dict(json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else None


def npm_problems(settings: Settings, source: Path, version: str) -> list[str]:
    """Compare package.json with the settings. The npm page shows exactly what stands there."""
    manifest = load_package_json(source)
    if manifest is None:
        return ["package.json is missing"]
    problems = []
    wanted = {
        "name": settings.npm_package,
        "version": version,
        "homepage": settings.homepage,
        "license": settings.licence,
        "description": settings.short_text,
    }
    for key, value in wanted.items():
        if manifest.get(key) != value:
            problems.append(f"package.json has the {key} {manifest.get(key)!r}, not {value!r}")
    held = {topic(str(word)) for word in manifest.get("keywords") or []}
    absent = [word for word in settings.keywords if topic(word) not in held]
    if absent:
        problems.append(f"package.json lacks the keywords {', '.join(absent)}")
    repository = manifest.get("repository")
    address = repository.get("url") if isinstance(repository, dict) else repository
    plain = str(address).removeprefix("git+").removesuffix(".git")
    if plain != settings.github:  # npm compares it letter by letter before it accepts a release
        problems.append(f"package.json has the repository {address!r}, not {settings.github}")
    if manifest.get("private"):
        problems.append("package.json is marked private")
    if not manifest.get("files"):
        problems.append("package.json has no list 'files', so everything would be published")
    fixed = {"access": "public", "provenance": True, "registry": NPM_REGISTRY}
    for key, value in (manifest.get("publishConfig") or {}).items():
        if (
            key not in fixed
            or (str(value).rstrip("/") if key == "registry" else value) != fixed[key]
        ):
            problems.append(f"package.json changes how it is published: {key}")
    for script in ("preinstall", "install", "postinstall"):
        if script in (manifest.get("scripts") or {}):
            problems.append(f"package.json runs a script on the user's machine: {script}")
    for name, spec in (manifest.get("dependencies") or {}).items():
        if re.search(r"[:/]", str(spec)) and not str(spec).startswith("npm:"):
            problems.append(f"the dependency {name} does not come from npm: {spec}")
    lock = source / "package-lock.json"
    if not lock.is_file():
        problems.append("package-lock.json is missing")
    elif json.loads(lock.read_text(encoding="utf-8")).get("version") != version:
        problems.append("package-lock.json has another version")
    return problems


def npx_command(manifest: dict[str, Any]) -> str | None:
    """The command `npx package` starts: the only one, or the one named like the package."""
    name = str(manifest.get("name", "")).split("/")[-1]
    commands = manifest.get("bin")
    if isinstance(commands, str):
        return name
    names = list(commands or {})
    return names[0] if len(names) == 1 else name if name in names else None


def server_arguments(source: Path, package: str) -> list[str]:
    """The words behind the command that start the server, from server.json: `npx package mcp`."""
    server = json.loads((source / "server.json").read_text(encoding="utf-8"))
    for listed in server.get("packages", []):
        if listed.get("registryType") == "npm" and listed.get("identifier") == package:
            given = listed.get("packageArguments", [])
            return [str(a["value"]) for a in given if a.get("type") == "positional"]
    return []


def _npm_server_problems(settings: Settings, source: Path, server: dict[str, Any]) -> list[str]:
    """The MCP registry lists an npm package only when package.json names the server."""
    listed = [p for p in server.get("packages", []) if p.get("registryType") == "npm"]
    if not settings.sites["npm"]:
        return ["server.json lists an npm package, but the site npm is off"] if listed else []
    if not listed:
        only = not settings.sites["pypi"]
        return ["server.json lists no npm package"] if only else []
    problems = []
    for package in listed:
        if package.get("identifier") != settings.npm_package:
            problems.append(f"server.json lists the npm package {package.get('identifier')!r}")
        if package.get("registryBaseUrl", NPM_REGISTRY).rstrip("/") != NPM_REGISTRY:
            problems.append("server.json names another npm registry")
    manifest = load_package_json(source) or {}
    if manifest.get("mcpName") != server.get("name"):
        problems.append(
            f"package.json has the mcpName {manifest.get('mcpName')!r}, not {server.get('name')!r}"
        )
    if npx_command(manifest) is None:
        problems.append("package.json has no command that npx can start (field 'bin')")
    if not settings.smoke_tool:
        problems.append("smoke_tool is missing: the npm server is tried before it is published")
    return problems


def _compare(where: str, homepage: str, version: str, manifest: Manifest) -> list[str]:
    problems = []
    if manifest.homepage != homepage:
        problems.append(f"{where} has the homepage {manifest.homepage!r}, not {homepage!r}")
    if manifest.version != version:
        problems.append(f"{where} has the version {manifest.version!r}, not {version!r}")
    return problems


def version_key(version: str) -> tuple[int, ...] | None:
    """Sort key of a plain x.y.z version; None for anything else."""
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        return None
    return tuple(int(part) for part in version.split("."))


def is_newest(version: str, others: list[str]) -> bool:
    """True when no other plain version is higher."""
    mine = version_key(version)
    return mine is not None and all((version_key(o) or mine) <= mine for o in others)
