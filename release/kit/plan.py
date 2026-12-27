"""First step of a release: check the settings, then say which sites get which version.

Every other job waits for this one, so a problem found here stops the release before
anything is posted. It needs no key.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path

from project import NEEDS_WHEEL, SITES, Settings, check_release, load_settings
from web import KitError, outputs, run_main, say

TAG = re.compile(r"v(\d+\.\d+\.\d+)((?:a|b|rc)\d+)?")
FINAL_ONLY = ("npm", "dockerhub", "anaconda", "zenodo", "codeberg")


def plan(settings: Settings, env: Mapping[str, str]) -> dict[str, str | bool]:
    """Turn the event and the settings into the list of sites for this run."""
    manual = env.get("EVENT_NAME") == "workflow_dispatch"
    tag = env.get("TAG", "").strip()
    match = TAG.fullmatch(tag)
    if not match:
        raise KitError(f"The tag {tag!r} does not look like v1.2.3")
    final = match.group(2) is None
    dry_run = manual and env.get("DRY_RUN") != "false"
    if manual and not dry_run and env.get("REF_NAME") != env.get("DEFAULT_BRANCH"):
        raise KitError("A real run by hand must start from the default branch")
    result: dict[str, str | bool] = {
        "package": settings.package,
        "npm_package": settings.npm_package,
        "tag": tag,
        "version": tag[1:],
        "dry_run": dry_run,
    }
    for site in SITES:
        chosen = not manual or env.get(f"SITE_{site.upper()}") == "true"
        result[site] = settings.sites[site] and chosen and (final or site not in FINAL_ONLY)
    if settings.sites["npm"] and not final:
        result["mcp_registry"] = False  # it would list an npm version that does not exist
    result["wheel"] = any(result[site] for site in NEEDS_WHEEL)
    return result


def _git(source: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(source), *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def main() -> None:
    settings = load_settings()
    result = plan(settings, os.environ)
    source = Path("source")
    problems = check_release(settings, source, str(result["version"]))
    if problems:
        raise KitError("Nothing was posted. Fix first: " + "; ".join(problems))
    result["revision"] = _git(source, "rev-parse", "HEAD")
    result["created"] = _git(source, "show", "-s", "--format=%cI", "HEAD")
    outputs(result)
    sites = ", ".join(site for site in SITES if result[site]) or "none"
    mode = "Dry run, nothing is posted" if result["dry_run"] else "Real run"
    say(f"{mode}. {settings.name} {result['tag']}. Sites: {sites}.")


if __name__ == "__main__":
    run_main(main)
