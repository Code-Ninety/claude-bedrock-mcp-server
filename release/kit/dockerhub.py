"""Docker Hub: say whether a version still has to be pushed, and keep the page's texts right.

Pushing itself is done by Docker's own actions in the workflow. "state" only reads the public
API and needs no key. "page" writes the short text and the overview when they differ from the
settings; the key goes to Docker Hub once, for a short-lived token.
"""

from __future__ import annotations

import os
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


def read_page(settings: Settings, base: str) -> Any:
    """The public page of the repository; empty when there is none yet."""
    url = f"{base}/v2/namespaces/{settings.account}/repositories/{settings.image}"
    try:
        return request("GET", url).body
    except HttpError as error:
        if error.status != 404:
            raise
        return {}


def sign_in(settings: Settings, key: str, base: str) -> str:
    """Exchange the key for a short-lived token, and hide that token in the log too."""
    login = {"identifier": settings.account, "secret": key}
    try:
        body = request("POST", f"{base}/v2/auth/token", payload=login).body
    except HttpError as error:
        raise KitError(f"Docker Hub did not accept the key (status {error.status}).") from None
    token = str(body["access_token"])
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{token}", flush=True)
    return token


def update_page(settings: Settings, key: str, *, dry_run: bool, base: str = API) -> None:
    """Write our texts when the page does not carry them, then read the page again."""
    page = read_page(settings, base)
    if not page_differs(settings, page):
        say("The Docker Hub page has the right texts.")
        return
    token = sign_in(settings, key, base)
    if dry_run:
        say(f"Dry run: would write the texts on the page of {settings.image_ref}.")
        return
    texts = {"description": settings.short_text, "full_description": docker_overview(settings)}
    url = f"{base}/v2/repositories/{settings.account}/{settings.image}"
    try:
        request("PATCH", url, token=token, payload=texts)
    except HttpError as error:
        if error.status not in (401, 403):
            raise
        raise KitError(
            f"The image is on Docker Hub, but the key may not edit its page ({error.status}). "
            "Docker allows that only to a key with Read, Write, Delete."
        ) from None
    if page_differs(settings, read_page(settings, base)):
        raise KitError("Docker Hub took the texts but does not show them.")
    say(f"Wrote the texts on the page of {settings.image_ref}.")


def main() -> None:
    settings = load_settings()
    if sys.argv[1:] == ["state"]:
        state(settings)
    elif sys.argv[1:] == ["page"]:
        update_page(settings, need("DOCKERHUB_TOKEN"), dry_run=flag("DRY_RUN"))
    else:
        raise KitError("Usage: dockerhub.py state|page")


if __name__ == "__main__":
    run_main(main)
