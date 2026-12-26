"""Docker Hub: say whether a version still has to be pushed, and check the page's texts.

Pushing itself is done by Docker's own actions in the workflow. This script only reads the
public API and needs no key. A token with "Read & Write" may push but not edit the page
(docs.docker.com, "Access token reference"), so the texts are pasted in by hand once.
"""

from __future__ import annotations

import sys
from typing import Any

from project import Settings, is_newest, load_settings
from texts import docker_labels, docker_overview
from web import HttpError, KitError, flag, need, outputs, request, run_main, say

API = "https://hub.docker.com"


def read_tags(settings: Settings, base: str = API) -> dict[str, str]:
    """Tag name to digest, for every tag on Docker Hub; empty when there is no repository."""
    tags: dict[str, str] = {}
    root = f"{base}/v2/namespaces/{settings.account}/repositories/{settings.image}/tags"
    for page in range(1, 101):
        try:
            body = request("GET", f"{root}?page_size=100&page={page}").body
        except HttpError as error:
            if error.status == 404:
                return tags
            raise
        for tag in body["results"]:
            tags[tag["name"]] = tag.get("digest") or ""
        if not body.get("next"):
            return tags
    raise KitError("Docker Hub returned more than 100 pages of tags")


def decide(settings: Settings, version: str, tags: dict[str, str]) -> tuple[bool, list[str]]:
    """Return (already complete, tags to push). 'latest' only moves to the newest version."""
    newest = is_newest(version, list(tags))
    names = [version, "latest"] if newest else [version]
    done = version in tags and (not newest or tags[version] == tags.get("latest"))
    return done, [f"{settings.image_ref}:{name}" for name in names]


def state(settings: Settings) -> None:
    """Write the step outputs the build and push steps use."""
    version, dry_run = need("VERSION"), flag("DRY_RUN")
    done, tags = decide(settings, version, read_tags(settings))
    labels = docker_labels(
        settings,
        version=version,
        revision=need("REVISION"),
        created=need("CREATED"),
    )
    outputs(
        {
            "build": dry_run or not done,
            "push": not dry_run and not done,
            "account": settings.account,
            "package": settings.package,
            "extras": ",".join(settings.image_extras),
            "tags": "\n".join(tags),
            "labels": labels,
        }
    )
    if done:
        say(f"Docker Hub already has {settings.image_ref}:{version}. Nothing to push.")
    elif dry_run:
        say(f"Dry run: would push {' and '.join(tags)}.")


def page_differs(settings: Settings, page: Any) -> bool:
    """Compare the page on Docker Hub with the texts made from the settings."""
    short = (page.get("description") or "").strip()
    full = (page.get("full_description") or "").strip()
    return short != settings.short_text or full != docker_overview(settings).strip()


def check_page(settings: Settings, base: str = API) -> None:
    """Show the texts to paste when the page does not carry them. Never fails the release."""
    url = f"{base}/v2/namespaces/{settings.account}/repositories/{settings.image}"
    try:
        page = request("GET", url).body
    except HttpError as error:
        if error.status != 404:
            raise
        page = {}
    if not page_differs(settings, page):
        say("The Docker Hub page has the right texts.")
        return
    say(
        f"The page of {settings.image_ref} on Docker Hub does not have our texts yet. "
        "Paste them in once by hand; they are on this run's summary page.",
        level="notice",
    )
    say(f"Short description:\n\n```text\n{settings.short_text}\n```")
    say(f"Repository overview:\n\n````markdown\n{docker_overview(settings)}````")


def main() -> None:
    settings = load_settings()
    if sys.argv[1:] == ["state"]:
        state(settings)
    elif sys.argv[1:] == ["page"]:
        check_page(settings)
    else:
        raise KitError("Usage: dockerhub.py state|page")


if __name__ == "__main__":
    run_main(main)
