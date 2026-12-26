"""Anaconda.org: build a noarch conda package from the wheel, test it, upload it once.

`build` runs without a key. `upload` is the only step that sees ANACONDA_TOKEN.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from project import Manifest, Settings, load_manifest, load_settings
from texts import conda_description
from web import HttpError, KitError, flag, need, outputs, request, run_main, say

API = "https://api.anaconda.org"
WORK = Path("conda-work")
REQUIREMENT = re.compile(r"([A-Za-z0-9._-]+)\s*((?:[<>=!~]=?\s*[\w.*]+\s*,?\s*)*)")


def conda_spec(requirement: str) -> str:
    """Turn 'mcp>=2.0.0' into 'mcp >=2.0.0'. Markers and extras need a human decision."""
    match = REQUIREMENT.fullmatch(requirement.strip())
    if not match:
        raise KitError(f"Cannot translate the dependency {requirement!r} for conda")
    return f"{match.group(1).lower()} {match.group(2).replace(' ', '')}".strip()


def make_recipe(settings: Settings, manifest: Manifest, wheel: str, licence: str) -> dict[str, Any]:
    """Recipe in the rattler-build format. Optional parts become version limits only.

    The format has no field for keywords; an unknown field would stop the build.
    """
    module = manifest.commands[settings.package].split(":")[0].split(".")[0]
    python = f"python {manifest.requires_python}"
    optional = [conda_spec(d) for e in settings.image_extras for d in manifest.extras[e]]
    return {
        "package": {"name": settings.package, "version": manifest.version},
        "source": [{"path": wheel}, {"path": licence}],
        "build": {
            "number": 0,
            "noarch": "python",
            "script": f"python -m pip install --no-deps --no-index -vv {wheel}",
            "python": {"entry_points": [f"{k} = {v}" for k, v in manifest.commands.items()]},
        },
        "requirements": {
            "host": [python, "pip"],
            "run": [python, *(conda_spec(d) for d in manifest.dependencies)],
            "run_constraints": optional,
        },
        "tests": [
            {"python": {"imports": [module], "pip_check": True}},
            {"script": [f"python -c \"import shutil; assert shutil.which('{settings.package}')\""]},
        ],
        "about": {
            "homepage": settings.homepage,
            "repository": settings.github,
            "documentation": f"{settings.github}#readme",
            "license": manifest.licence,
            "license_file": licence,
            "summary": settings.short_text,
            "description": conda_description(settings),
        },
    }


def is_uploaded(settings: Settings, version: str, base: str = API) -> bool:
    """True when this version already has a noarch conda file."""
    url = f"{base}/package/{settings.account}/{settings.package}"
    try:
        files = request("GET", url).body["files"]
    except HttpError as error:
        if error.status == 404:
            return False
        raise
    return any(
        item["version"] == version and item["basename"].startswith("noarch/") for item in files
    )


def state(settings: Settings) -> None:
    """Write the step output build."""
    done = is_uploaded(settings, need("VERSION"))
    outputs({"build": flag("DRY_RUN") or not done})
    if done:
        say(f"Anaconda.org already has {settings.package} {need('VERSION')}. Nothing to upload.")


def prepare(settings: Settings, source: Path, dist: Path, work: Path) -> Path:
    """Put the wheel, the licence and the recipe into one folder."""
    manifest = load_manifest(source)
    wheels = sorted(dist.glob("*.whl"))
    if manifest is None or len(wheels) != 1:
        raise KitError("Expected pyproject.toml and exactly one wheel")
    work.mkdir(parents=True, exist_ok=True)
    shutil.copy(wheels[0], work)
    shutil.copy(source / "LICENSE", work / "LICENSE")
    recipe = work / "recipe.yaml"
    content = make_recipe(settings, manifest, wheels[0].name, "LICENSE")
    recipe.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
    return recipe


def build(settings: Settings) -> None:
    """Build the package and install and test it against conda-forge."""
    from rattler_build import build_recipes

    recipe = prepare(settings, Path("source"), Path("dist"), WORK / "recipe")
    build_recipes(
        [recipe],
        channel=["conda-forge"],
        package_format="conda",
        no_include_recipe=True,
        output_dir=WORK / "output",
        test="native-and-emulated",
    )
    say(f"Built and tested {find_package(WORK / 'output').name}.")


def find_package(folder: Path) -> Path:
    """The one package in the output folder."""
    found = sorted((folder / "noarch").glob("*.conda"))
    if len(found) != 1:
        raise KitError(f"Expected one conda package, found {len(found)}")
    return found[0]


def upload(settings: Settings, base: str = API) -> None:
    """Upload unless it is already there; a dry run only checks that the key works."""
    token, version = need("ANACONDA_TOKEN"), need("VERSION")
    if flag("DRY_RUN"):
        request("GET", f"{base}/user", token=token, scheme="token")
        say(f"Dry run: the Anaconda.org key works. Would upload {settings.package} {version}.")
        return
    if is_uploaded(settings, version, base):
        say(f"Anaconda.org already has {settings.package} {version}. Nothing to upload.")
        return
    from rattler_build import upload_package_to_anaconda

    package = find_package(WORK / "output")
    upload_package_to_anaconda(
        [str(package)], settings.account, channel=["main"], api_key=token, url=base
    )
    check_online(settings, base)


def check_online(settings: Settings, base: str = API) -> None:
    """Read the package back and look at the Home field."""
    page = request("GET", f"{base}/package/{settings.account}/{settings.package}").body
    where = f"https://anaconda.org/{settings.account}/{settings.package}"
    if settings.homepage in str(page.get("home")):
        say(f"Online: {where}")
    else:
        say(f"Online: {where}, but its Home field is not our homepage.", level="warning")


def main() -> None:
    settings = load_settings()
    actions = {"state": state, "build": build, "upload": upload}
    if len(sys.argv) != 2 or sys.argv[1] not in actions:
        raise KitError("Usage: conda_package.py state|build|upload")
    actions[sys.argv[1]](settings)


if __name__ == "__main__":
    run_main(main)
