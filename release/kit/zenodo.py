"""Zenodo: one record per project, with a new version of the same record for each release.

A published record cannot be deleted. The first record is therefore only saved as a draft:
a person looks at it and presses Publish on zenodo.org. Until then every run just updates
that draft. Once a published record exists, later releases are published by this script,
and only after the saved draft has been read back and compared. A run by hand with
PUBLISH_FIRST=true publishes the first record too, after the same comparison.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from project import Settings, load_settings, version_key
from texts import zenodo_description
from web import HttpError, KitError, Response, file_hash, flag, need, request, run_main, say

SITE = "https://zenodo.org"
RDM_JSON = "application/vnd.inveniordm.v1+json"
Record = dict[str, Any]


class Zenodo:
    """The few calls of Zenodo's deposit API that a release needs."""

    def __init__(self, token: str, base: str = SITE) -> None:
        self._token = token
        self.base = base
        self.root = f"{base}/api/deposit/depositions"

    def call(self, method: str, url: str, **options: Any) -> Response:
        """Send one request. The key only ever goes to Zenodo itself."""
        if not url.startswith(f"{self.base}/"):
            raise KitError(f"Refusing to send the Zenodo key to {url}")
        return request(method, url, token=self._token, timeout=120.0, **options)

    def ours(self, settings: Settings) -> list[Record]:
        """Own records and drafts that point to a release of this GitHub project."""
        prefix = f"{settings.github}/releases/tag/".lower()
        found: dict[int, Record] = {}
        for status in ("published", "draft"):
            for page in range(1, 51):
                query = f"status={status}&all_versions=true&size=100&page={page}"
                items = self.call("GET", f"{self.root}?{query}").body
                for item in items:
                    links = item["metadata"].get("related_identifiers", [])
                    if any(link["identifier"].lower().startswith(prefix) for link in links):
                        found[item["id"]] = item
                if len(items) < 100:
                    break
        return list(found.values())

    def get(self, number: int) -> Record:
        return dict(self.call("GET", f"{self.root}/{number}").body)

    def new_draft(self, published: Record, drafts: list[Record]) -> Record:
        """Open the next version, or go on with one a broken-off run has left behind."""
        for draft in drafts:
            if draft["conceptrecid"] == published["conceptrecid"]:
                return self.get(draft["id"])
        answer = self.call("POST", f"{self.root}/{published['id']}/actions/newversion").body
        if answer["id"] == published["id"]:
            answer = self.call("GET", answer["links"]["latest_draft"]).body
        return self.get(answer["id"])

    def fill(self, draft: Record, metadata: Record, files: list[Path]) -> None:
        """Make the draft hold exactly these files and this metadata."""
        wanted = {path.name: path for path in files}
        for item in draft["files"]:
            path = wanted.get(item["filename"])
            if path and item["checksum"].split(":")[-1] == file_hash(path, "md5"):
                del wanted[item["filename"]]
            else:
                self.call("DELETE", f"{self.root}/{draft['id']}/files/{item['id']}")
        for name, path in wanted.items():
            address = f"{draft['links']['bucket']}/{quote(name)}"
            self.call("PUT", address, data=path.read_bytes())
        self.call("PUT", f"{self.root}/{draft['id']}", payload={"metadata": metadata})

    def mark_organisation(self, number: int, name: str) -> bool:
        """The deposit API files every creator as a person; correct that in the newer API."""
        url = f"{self.base}/api/records/{number}/draft"
        wanted = {"type": "organizational", "name": name}
        try:
            record = self.call("GET", url, accept=RDM_JSON).body
            record["metadata"]["creators"] = [{"person_or_org": wanted}]
            self.call("PUT", url, accept=RDM_JSON, payload=record)
            saved = self.call("GET", url, accept=RDM_JSON).body["metadata"]["creators"]
        except (HttpError, KeyError, TypeError):
            return False
        return bool(saved[0]["person_or_org"].get("type") == "organizational")

    def compare(self, number: int, metadata: Record, files: list[Path]) -> None:
        """Read the draft back and stop on any difference."""
        saved = self.get(number)
        held = {item["filename"]: item["checksum"].split(":")[-1] for item in saved["files"]}
        if held != {path.name: file_hash(path, "md5") for path in files}:
            raise KitError("The files on Zenodo are not the ones that were sent. Not published.")
        for key in ("title", "version", "upload_type"):
            if saved["metadata"].get(key) != metadata[key]:
                raise KitError(f"The {key} on Zenodo is not the one that was sent. Not published.")
        if [person["name"] for person in saved["metadata"]["creators"]] != [
            person["name"] for person in metadata["creators"]
        ]:
            raise KitError("The creator on Zenodo is not the one that was sent. Not published.")


def make_metadata(settings: Settings, version: str, day: str) -> Record:
    """Metadata of one version."""
    return {
        "title": settings.name,
        "upload_type": "software",
        "description": zenodo_description(settings),
        "keywords": list(settings.keywords),
        "creators": [{"name": settings.organisation}],
        "publication_date": day,
        "access_right": "open",
        # Zenodo takes one licence: the one of the code. The others stand in the notes.
        "license": settings.licence.split(" AND ")[0].lower(),
        **({"notes": f"Licences: {settings.licence}"} if " AND " in settings.licence else {}),
        "version": version,
        "related_identifiers": [
            {
                "identifier": f"{settings.github}/releases/tag/v{version}",
                "relation": "isSupplementTo",
                "resource_type": "software",
            }
        ],
    }


def release(
    zenodo: Zenodo,
    settings: Settings,
    metadata: Record,
    files: list[Path],
    *,
    dry_run: bool,
    publish_first: bool = False,
) -> str:
    """Bring Zenodo up to this version and say in one line what happened."""
    version = metadata["version"]
    records = zenodo.ours(settings)
    published = [r for r in records if r["submitted"]]
    drafts = sorted((r for r in records if not r["submitted"]), key=lambda r: int(r["id"]))
    versions = [r["metadata"].get("version", "") for r in published]
    if version in versions:
        return f"Zenodo already has {settings.name} {version}. Nothing to do."
    mine = version_key(version) or ()
    if any((version_key(other) or ()) > mine for other in versions):
        return f"Zenodo already has a newer version than {version}. Nothing to do."
    first = not published and not publish_first
    if dry_run:
        what = "save the first record as a draft" if first else f"publish version {version}"
        return f"Dry run: the Zenodo key works. Would {what}."
    if not published:
        draft = zenodo.get(drafts[0]["id"]) if drafts else None
        draft = draft or dict(zenodo.call("POST", zenodo.root, payload={"metadata": metadata}).body)
    else:
        latest = max(published, key=lambda r: version_key(r["metadata"].get("version", "")) or ())
        draft = zenodo.new_draft(latest, drafts)
    number = draft["id"]
    zenodo.fill(draft, metadata, files)
    if not zenodo.mark_organisation(number, settings.organisation):
        say(
            f"Zenodo kept {settings.organisation} as a person. Change the creator's type to "
            "Organization in the record's form.",
            level="warning",
        )
    zenodo.compare(number, metadata, files)
    if first:
        return (
            f"The first Zenodo record is saved as a draft and is not public. Look at it and "
            f"press Publish: {zenodo.base}/uploads/{number}"
        )
    zenodo.call("POST", f"{zenodo.root}/{number}/actions/publish")
    if not zenodo.get(number)["submitted"]:
        raise KitError("Zenodo did not confirm the publication. Run it again.")
    return f"Published on Zenodo: {zenodo.base}/records/{number}"


def main() -> None:
    settings, version = load_settings(), need("VERSION")
    day = datetime.now(UTC).date().isoformat()
    files = sorted(Path("archive").iterdir())
    if not files:
        raise KitError("There is no file to upload")
    metadata = make_metadata(settings, version, day)
    zenodo = Zenodo(need("ZENODO_TOKEN"))
    line = release(
        zenodo,
        settings,
        metadata,
        files,
        dry_run=flag("DRY_RUN"),
        publish_first=os.environ.get("PUBLISH_FIRST") == "true",
    )
    say(line, level="notice" if "press Publish" in line else "")


if __name__ == "__main__":
    run_main(main)
