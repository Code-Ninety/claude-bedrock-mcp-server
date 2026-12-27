"""npm: state, the packed file, the test run and the look at the page. No key, no network."""

from __future__ import annotations

import io
import json
import os
import subprocess
import tarfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from support import Answer, SiteTest, npm_settings, package_json

import npm_package
import smoke
import web

FILES = {
    "README.md": b"# Example",
    "LICENSE": b"MIT",
    "dist/index.js": b"export {}",
    "dist/cli.js": b"#!/usr/bin/env node\n",
}


class State(SiteTest):
    def state(self, held: dict[str, Any] | None, version: str = "1.2.3", dry: str = "false") -> str:
        def route(_: str, path: str, __: bytes) -> Answer:
            if held is None:
                return 404, {}
            if path == "/@codeninety%2Fx":
                return 200, {"versions": held}
            self.assertTrue(path.startswith("/@codeninety%2Fx/"), path)
            return (200, {}) if path.rsplit("/", 1)[1] in held else (404, {})

        base = self.serve(route)
        self.output.write_text("")
        env = {"VERSION": version, "DRY_RUN": dry}
        with mock.patch.dict(os.environ, env), self.quiet():
            npm_package.state(npm_settings(npm_package="@codeninety/x"), base)
        self.assertEqual(self.writes(), [])
        return self.output.read_text()

    def test_new_version(self) -> None:
        self.assertEqual(self.state({"0.0.0": {}}), "publish=true\ntag=latest\n")

    def test_second_run_is_skipped(self) -> None:
        self.assertIn("publish=false", self.state({"0.0.0": {}, "1.2.3": {}}))

    def test_old_version_does_not_move_latest(self) -> None:
        self.assertEqual(self.state({"1.10.0": {}}, "1.9.0"), "publish=true\ntag=previous\n")

    def test_dry_run_publishes_nothing(self) -> None:
        self.assertIn("publish=false", self.state({"0.0.0": {}}, dry="true"))
        self.assertIn("publish=false", self.state(None, dry="true"))
        self.assertIn("set up once by hand", self.summary.read_text())

    def test_package_npm_does_not_know_stops_a_real_run(self) -> None:
        with self.assertRaisesRegex(web.KitError, "npm has no package @codeninety/x yet"):
            self.state(None)

    def test_a_fault_of_npm_is_not_a_missing_package(self) -> None:
        base = self.serve(lambda *_: (403, {}))
        with self.assertRaises(web.HttpError):
            npm_package.read("x", base=base)


class PackedFile(SiteTest):
    def pack(
        self, *, without: str = "", more: dict[str, bytes] | None = None, **changes: Any
    ) -> Path:
        manifest = json.dumps(package_json(**changes)).encode()
        files = {"package.json": manifest, **FILES, **(more or {})}
        files.pop(without, None)
        path = self.folder / "example-server-1.2.3.tgz"
        with tarfile.open(path, "w:gz") as archive:
            for name, content in files.items():
                entry = tarfile.TarInfo(f"package/{name}")
                entry.size = len(content)
                archive.addfile(entry, io.BytesIO(content))
        return path

    def problems(self, **options: Any) -> str:
        path = self.pack(**options)
        return "; ".join(npm_package.tarball_problems(npm_settings(), path, "1.2.3"))

    def test_complete_file_passes(self) -> None:
        self.assertEqual(self.problems(), "")
        exports = {
            ".": {"types": "./dist/index.js", "default": "./dist/index.js"},
            "./x/*": "./x/*",
        }
        self.assertEqual(self.problems(main="dist/index", exports=exports), "")
        with mock.patch.dict(os.environ, {"VERSION": "1.2.3"}), self.quiet() as text:
            npm_package.check_tarball(npm_settings(), self.folder)
        self.assertIn("is complete", text.getvalue())

    def test_forgotten_build_is_found(self) -> None:
        self.assertIn("names ./dist/index.js, but", self.problems(without="dist/index.js"))
        self.assertIn("names dist/cli.js, but", self.problems(without="dist/cli.js"))
        self.assertIn("./gone.js", self.problems(exports={".": {"import": ["./gone.js"]}}))

    def test_other_faults(self) -> None:
        self.assertIn("no package.json", self.problems(without="package.json"))
        self.assertIn("its version is '1.0.0'", self.problems(version="1.0.0"))
        self.assertIn("its homepage is", self.problems(homepage="https://example.org"))
        self.assertIn("it has no LICENSE", self.problems(without="LICENSE"))
        self.assertIn("may be a key", self.problems(more={"dist/.env.local": b"X=1"}))
        self.assertIn("does not start with", self.problems(more={"dist/cli.js": b"import x"}))
        other = mock.patch.dict(os.environ, {"VERSION": "1.2.4"})
        with other, self.assertRaisesRegex(web.KitError, "Nothing was posted"):
            npm_package.check_tarball(npm_settings(), self.folder)

    def test_exactly_one_file(self) -> None:
        with self.assertRaisesRegex(web.KitError, "found 0"):
            npm_package.packed_file(self.folder)

    def test_server_is_installed_and_called(self) -> None:
        self.pack()
        (self.folder / "package.json").write_text(json.dumps(package_json()))
        listed = {
            "registryType": "npm",
            "identifier": "example-server",
            "packageArguments": [{"type": "positional", "value": "mcp"}],
        }
        (self.folder / "server.json").write_text(json.dumps({"packages": [listed]}))
        done = subprocess.CompletedProcess([], 0, "", "")
        with (
            mock.patch.object(subprocess, "run", return_value=done) as run,
            mock.patch.object(smoke, "talk", return_value="fine") as talk,
            self.quiet(),
        ):
            chosen = npm_settings(smoke_arguments={"text": "x"})
            npm_package.try_server(chosen, self.folder, self.folder)
        self.assertIn("--ignore-scripts", run.call_args.args[0])
        command, tool = talk.call_args.args
        self.assertTrue(command[0].endswith("/node_modules/.bin/example-server"))
        self.assertEqual((command[1:], tool), (["mcp"], "status"))
        self.assertEqual(talk.call_args.kwargs["arguments"], {"text": "x"})


class Online(SiteTest):
    def look(self, answers: list[Answer], rounds: int = 3) -> str:
        base = self.serve(lambda *_: answers.pop(0))
        with mock.patch.dict(os.environ, {"VERSION": "1.2.3"}), self.quiet() as text:
            npm_package.online(npm_settings(), base, rounds=rounds, sleep=lambda _: None)
        return text.getvalue()

    def page(self, **changes: Any) -> Answer:
        dist = {"attestations": {"url": "x"}}
        return 200, {**package_json(), "dist": dist, **changes}

    def test_waits_until_npm_shows_the_version(self) -> None:
        text = self.look([(404, {}), self.page()])
        self.assertIn("Online: https://www.npmjs.com/package/example-server", text)
        self.assertNotIn("::warning::", text)

    def test_gaps_are_said(self) -> None:
        text = self.look([self.page(homepage="https://example.org", dist={})])
        self.assertIn("homepage is not ours and it has no provenance", text)
        self.assertIn("::warning::", text)

    def test_missing_version_is_an_error(self) -> None:
        with self.assertRaisesRegex(web.KitError, "does not show example-server 1.2.3 yet"):
            self.look([(404, {})] * 2, rounds=2)


if __name__ == "__main__":
    unittest.main()
