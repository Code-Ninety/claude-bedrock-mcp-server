"""Zenodo: draft first, one record per project, safe to repeat."""

from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from support import KEY, Answer, SiteTest, settings

import zenodo
from web import KitError


class FakeZenodo:
    """Behaves like Zenodo's deposit API as far as the kit uses it."""

    def __init__(self) -> None:
        self.records: dict[int, dict[str, Any]] = {}
        self.base = ""
        self.newer_api_works = True
        self.break_files = False

    def add(self, metadata: dict[str, Any], concept: str = "") -> dict[str, Any]:
        number = 101 + len(self.records)
        links = {"bucket": f"{self.base}/api/files/{number}"}
        self.records[number] = {
            "id": number,
            "conceptrecid": concept or str(number + 1000),
            "submitted": False,
            "metadata": metadata,
            "files": [],
            "links": links,
            "type": "personal",
        }
        return self.records[number]

    def __call__(self, method: str, path: str, body: bytes) -> Answer:
        parts = urlsplit(path)
        steps = [unquote(step) for step in parts.path.strip("/").split("/")][1:]
        if steps[0] == "files":
            return self.put_file(self.records[int(steps[1])], steps[2], body)
        if steps[0] == "records":
            return self.newer_api(method, self.records[int(steps[1])], body)
        if len(steps) == 2:
            if method == "POST":
                return 201, self.add(json.loads(body)["metadata"])
            status = parse_qs(parts.query)["status"][0]
            return 200, [
                r for r in self.records.values() if r["submitted"] == (status == "published")
            ]
        record = self.records[int(steps[2])]
        action = steps[-1]
        if action == "publish":
            record["submitted"] = True
        elif action == "newversion":
            following = self.add(dict(record["metadata"]), record["conceptrecid"])
            following["files"] = list(record["files"])
            return 201, following
        elif method == "DELETE":
            record["files"] = [f for f in record["files"] if f["id"] != action]
            return 204, None
        elif method == "PUT":
            record["metadata"] = json.loads(body)["metadata"]
            record["type"] = "personal"
        return 200, record

    def put_file(self, record: dict[str, Any], name: str, body: bytes) -> Answer:
        checksum = "0" * 32 if self.break_files else hashlib.md5(body).hexdigest()
        record["files"].append({"id": f"id-{name}", "filename": name, "checksum": checksum})
        return 201, {}

    def newer_api(self, method: str, record: dict[str, Any], body: bytes) -> Answer:
        if not self.newer_api_works:
            return 403, {}
        if method == "PUT":
            record["type"] = json.loads(body)["metadata"]["creators"][0]["person_or_org"]["type"]
        person = {"type": record["type"], "name": record["metadata"]["creators"][0]["name"]}
        return 200, {"metadata": {"creators": [{"person_or_org": person}]}}


class ZenodoTest(SiteTest):
    def setUp(self) -> None:
        super().setUp()
        self.fake = FakeZenodo()
        self.fake.base = self.serve(self.fake)
        self.site = zenodo.Zenodo(KEY, self.fake.base)

    def run_release(self, version: str, *, dry: bool = False, first: bool = False) -> str:
        path = self.folder / f"example-{version}.zip"
        path.write_bytes(version.encode())
        files: list[Path] = [path]
        metadata = zenodo.make_metadata(settings(), version, "2026-12-27")
        self.calls.clear()
        with self.quiet() as text:
            line = zenodo.release(
                self.site, settings(), metadata, files, dry_run=dry, publish_first=first
            )
        self.printed = text.getvalue()
        self.assertNotIn(KEY, self.printed + line)
        self.assertFalse([path for _, path, _ in self.calls if KEY in path])
        return line

    def published(self) -> list[int]:
        return [number for number, record in self.fake.records.items() if record["submitted"]]

    def test_dry_run_changes_nothing(self) -> None:
        self.assertIn("Would save the first record", self.run_release("1.0.0", dry=True))
        self.assertEqual(self.writes(), [])

    def test_first_record_stays_a_draft(self) -> None:
        line = self.run_release("1.0.0")
        self.assertIn("not public", line)
        self.assertEqual(self.published(), [])
        record = self.fake.records[101]
        self.assertEqual(record["type"], "organizational")
        self.assertEqual(record["metadata"]["license"], "mit")
        self.assertEqual(record["metadata"]["keywords"], list(settings().keywords))
        self.assertEqual(
            record["metadata"]["related_identifiers"][0]["identifier"],
            "https://github.com/Code-Ninety/example/releases/tag/v1.0.0",
        )

    def test_two_licences(self) -> None:
        data = zenodo.make_metadata(settings(licence="MIT AND EUPL-1.2"), "1.0.0", "2026-12-27")
        self.assertEqual(data["license"], "mit")
        self.assertEqual(data["notes"], "Licences: MIT AND EUPL-1.2")

    def test_first_record_is_published_only_when_asked(self) -> None:
        self.assertIn("not public", self.run_release("1.0.0"))
        self.assertIn("Would publish version", self.run_release("1.0.0", dry=True, first=True))
        self.assertIn("Published on Zenodo", self.run_release("1.0.0", first=True))
        self.assertIn("already has", self.run_release("1.0.0", first=True))

    def test_repeating_the_first_run_keeps_one_draft(self) -> None:
        self.run_release("1.0.0")
        self.run_release("1.0.0")
        self.assertEqual(len(self.fake.records), 1)
        self.assertFalse([path for method, path in self.writes() if "/files/" in path])

    def test_next_release_before_the_owner_published(self) -> None:
        self.run_release("1.0.0")
        self.assertIn("not public", self.run_release("1.1.0"))
        self.assertEqual(len(self.fake.records), 1)
        names = [item["filename"] for item in self.fake.records[101]["files"]]
        self.assertEqual(names, ["example-1.1.0.zip"])

    def test_later_release_becomes_a_version_of_the_same_record(self) -> None:
        self.run_release("1.0.0")
        self.fake.records[101]["submitted"] = True
        self.assertIn("already has", self.run_release("1.0.0"))
        self.assertEqual(self.writes(), [])
        self.assertIn("Published on Zenodo", self.run_release("1.1.0"))
        first, second = self.fake.records[101], self.fake.records[102]
        self.assertEqual(first["conceptrecid"], second["conceptrecid"])
        self.assertEqual([f["filename"] for f in second["files"]], ["example-1.1.0.zip"])
        self.assertEqual(first["files"][0]["filename"], "example-1.0.0.zip")
        self.assertIn("already has", self.run_release("1.1.0"))
        self.assertIn("newer version", self.run_release("1.0.5"))
        self.assertEqual(len(self.fake.records), 2)

    def test_broken_off_version_is_finished(self) -> None:
        self.run_release("1.0.0")
        self.fake.records[101]["submitted"] = True
        self.fake("POST", "/api/deposit/depositions/101/actions/newversion", b"")
        self.run_release("1.1.0")
        self.assertEqual(self.published(), [101, 102])
        self.assertEqual(len(self.fake.records), 2)

    def test_wrong_file_is_never_published(self) -> None:
        self.run_release("1.0.0")
        self.fake.records[101]["submitted"] = True
        self.fake.break_files = True
        with self.assertRaisesRegex(KitError, "Not published"):
            self.run_release("1.1.0")
        self.assertEqual(self.published(), [101])

    def test_person_instead_of_organisation_is_reported(self) -> None:
        self.fake.newer_api_works = False
        self.assertIn("not public", self.run_release("1.0.0"))
        self.assertIn("Change the creator's type", self.printed)

    def test_records_of_other_projects_are_left_alone(self) -> None:
        other = zenodo.make_metadata(
            settings(repository="Code-Ninety/example-two"), "9.0.0", "2026-12-27"
        )
        self.fake.add(other)["submitted"] = True
        self.run_release("1.0.0")
        self.assertEqual(len(self.fake.records), 2)
        self.assertEqual(self.published(), [101])

    def test_key_is_only_sent_to_zenodo(self) -> None:
        with self.assertRaises(KitError):
            self.site.call("GET", "https://example.org/")


if __name__ == "__main__":
    unittest.main()
