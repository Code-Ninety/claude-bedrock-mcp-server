"""Codeberg: create the repository once, then push the default branch and all tags.

Codeberg does not allow mirrors that pull, so each release pushes. With a token that only
has "repository: read and write", POST /user/repos is not allowed (it also needs the user
scope). POST /repos/migrate is: it makes a one-time copy of the public GitHub repository.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from project import Settings, load_settings, topic
from web import HttpError, KitError, flag, need, request, run_main, say, scrub

SITE = "https://codeberg.org"
HELPER = (
    '!f() { test "$1" = get || exit 0; '
    'echo "username=$CODEBERG_ACCOUNT"; echo "password=$CODEBERG_TOKEN"; }; f'
)


def wanted_settings(settings: Settings, branch: str) -> dict[str, Any]:
    """Repository settings on Codeberg. Issues and pull requests stay on GitHub."""
    return {
        "description": f"{settings.short_text} Copy of {settings.github}",
        "website": settings.homepage,
        "default_branch": branch,
        "has_issues": False,
        "has_pull_requests": False,
        "has_wiki": False,
        "has_projects": False,
        "has_packages": False,
        "has_actions": False,
    }


class Codeberg:
    """The few calls of the Forgejo API that a release needs."""

    def __init__(self, token: str, settings: Settings, base: str = SITE) -> None:
        self._token = token
        self.settings = settings
        self.base = base
        self.path = f"{settings.account}/{settings.repo_name}"
        self.url = f"{base}/api/v1/repos/{self.path}"

    def call(self, method: str, url: str, **options: Any) -> Any:
        return request(method, url, token=self._token, scheme="token", **options).body

    def find(self) -> dict[str, Any] | None:
        """The repository, or None. Fails when the key is not accepted."""
        try:
            return dict(self.call("GET", self.url))
        except HttpError as error:
            if error.status != 404:
                raise
        self.call("GET", f"{self.base}/api/v1/repos/search?limit=1")
        return None

    def create(self) -> None:
        """Make the one-time copy. A copy that appeared meanwhile is fine too."""
        body = {
            "clone_addr": f"{self.settings.github}.git",
            "repo_owner": self.settings.account,
            "repo_name": self.settings.repo_name,
            "service": "git",
            "description": self.settings.short_text,
            "mirror": False,
            "private": False,
        }
        try:
            self.call("POST", f"{self.base}/api/v1/repos/migrate", payload=body, timeout=300.0)
        except HttpError as error:
            if error.status != 409:
                raise

    def configure(self, found: dict[str, Any], branch: str) -> bool:
        """Set the website field and the rest, only where something differs."""
        wanted = wanted_settings(self.settings, branch)
        changes = {key: value for key, value in wanted.items() if found.get(key) != value}
        if not changes:
            return False
        self._change("PATCH", self.url, changes)
        return True

    def set_topics(self) -> bool:
        """Replace the topics, only where they differ. Needs the same right as configure()."""
        wanted = [topic(keyword) for keyword in self.settings.keywords]
        url = f"{self.url}/topics"
        if set(self.call("GET", f"{url}?limit=50").get("topics") or []) == set(wanted):
            return False
        self._change("PUT", url, {"topics": wanted})
        return True

    def _change(self, method: str, url: str, payload: dict[str, Any]) -> None:
        """Send a change of the repository's settings and explain a refusal."""
        try:
            self.call(method, url, payload=payload)
        except HttpError as error:
            if error.status != 403:
                raise
            raise KitError(
                "Branch and tags are on Codeberg, but the key may not edit the repository's "
                "settings. It must be made with access to all repositories, not 'public only' "
                f"or 'specific'. Or set the Website field by hand: "
                f"{self.base}/{self.path}/settings and the topics on {self.base}/{self.path}"
            ) from None


def push(source: Path, target: str, branch: str, token: str, account: str, *, dry: bool) -> str:
    """Push without force. Git asks the helper for the key; it is in no argument or file."""
    command = ["git", "-C", str(source), "-c", "credential.helper="]
    command += ["-c", f"credential.helper={HELPER}", "push", "--porcelain"]
    command += ["--dry-run"] if dry else []
    command += [
        target,
        f"refs/remotes/origin/{branch}:refs/heads/{branch}",
        "refs/tags/*:refs/tags/*",
    ]
    env = {
        **os.environ,
        "CODEBERG_ACCOUNT": account,
        "CODEBERG_TOKEN": token,
        "GIT_TERMINAL_PROMPT": "0",
    }
    done = subprocess.run(command, env=env, capture_output=True, text=True, timeout=600)
    text = scrub(done.stdout + done.stderr, token)
    if done.returncode != 0:
        raise KitError(
            "Codeberg refused the push. Nothing is overwritten by force, so a branch or tag "
            f"that differs there has to be looked at by a person.\n{text}"
        )
    return text


def main() -> None:
    settings, token = load_settings(), need("CODEBERG_TOKEN")
    branch, dry = need("DEFAULT_BRANCH"), flag("DRY_RUN")
    codeberg = Codeberg(token, settings)
    found = codeberg.find()
    if found is None and dry:
        say(f"Dry run: the Codeberg key works. Would create {codeberg.path} and push to it.")
        return
    if found is None:
        codeberg.create()
    target = f"{codeberg.base}/{codeberg.path}.git"
    print(push(Path("source"), target, branch, token, settings.account, dry=dry))
    if dry:
        say(f"Dry run: the push to {codeberg.path} would go through.")
        return
    codeberg.configure(codeberg.find() or {}, branch)
    codeberg.set_topics()
    say(f"On Codeberg: {codeberg.base}/{codeberg.path}")


if __name__ == "__main__":
    run_main(main)
