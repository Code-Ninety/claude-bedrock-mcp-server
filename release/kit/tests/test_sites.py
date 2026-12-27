"""Docker Hub, Anaconda.org, MCP registry, Codeberg, HTTP helper and the test run."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from support import KEY, Answer, SiteTest, settings

import codeberg
import conda_package
import dockerhub
import project
import registry
import smoke
import texts
import web


class Http(SiteTest):
    def test_redirects_are_not_followed_with_a_key(self) -> None:
        other = self.serve(lambda *_: (200, {}))
        first = self.serve(lambda *_: (302, {"to": other}))
        with self.assertRaises(web.HttpError):
            web.request("GET", first, token=KEY)
        self.assertEqual(len(self.calls), 1)

    def test_key_is_removed_from_errors(self) -> None:
        base = self.serve(lambda *_: (400, {"you sent": KEY}))
        with self.assertRaises(web.HttpError) as caught:
            web.request("POST", base, token=KEY, payload={})
        self.assertNotIn(KEY, str(caught.exception))
        self.assertIn("[key]", str(caught.exception))

    def test_only_reads_are_repeated(self) -> None:
        base = self.serve(lambda *_: (503, None))
        for method, times in (("GET", 3), ("POST", 1)):
            self.calls.clear()
            with self.assertRaises(web.HttpError):
                web.request(method, base, sleep=lambda _: None)
            self.assertEqual(len(self.calls), times)

    def test_plain_http_is_refused(self) -> None:
        with self.assertRaises(web.KitError):
            web.request("GET", "http://example.org/")

    def test_missing_key_is_named_and_flags_are_strict(self) -> None:
        with self.assertRaisesRegex(web.KitError, "ZENODO_TOKEN is empty"):
            web.need("ZENODO_TOKEN")
        with self.assertRaises(web.KitError):
            web.flag("DRY_RUN")


class DockerHub(SiteTest):
    def test_new_repository_pushes_version_and_latest(self) -> None:
        base = self.serve(lambda *_: (404, {}))
        done, tags = dockerhub.decide(settings(), "1.2.3", dockerhub.read_tags(settings(), base))
        self.assertFalse(done)
        self.assertEqual(
            tags, ["codeninety/example-server:1.2.3", "codeninety/example-server:latest"]
        )

    def test_second_run_is_skipped(self) -> None:
        def route(_: str, path: str, __: bytes) -> Answer:
            name, more = ("latest", True) if path.endswith("page=1") else ("1.2.3", False)
            return 200, {"results": [{"name": name, "digest": "sha256:a"}], "next": more or None}

        tags = dockerhub.read_tags(settings(), self.serve(route))
        self.assertTrue(dockerhub.decide(settings(), "1.2.3", tags)[0])

    def test_broken_off_push_is_finished(self) -> None:
        tags = {"1.2.2": "a", "latest": "a", "1.2.3": "b"}
        self.assertFalse(dockerhub.decide(settings(), "1.2.3", tags)[0])

    def test_old_version_does_not_move_latest(self) -> None:
        tags = {"1.10.0": "a", "latest": "a"}
        self.assertEqual(
            dockerhub.decide(settings(), "1.9.0", tags),
            (False, ["codeninety/example-server:1.9.0"]),
        )

    def page_site(self, *, may_edit: bool = True) -> tuple[str, dict[str, Any], list[str]]:
        page: dict[str, Any] = {"description": "", "full_description": None}
        seen: list[str] = []

        def route(method: str, path: str, body: bytes) -> Answer:
            seen.append(f"{method} {path}")
            if path == "/v2/auth/token":
                login = json.loads(body)
                good = login == {"identifier": "codeninety", "secret": KEY}
                return (200, {"access_token": "short-lived"}) if good else (401, {})
            if method == "PATCH":
                if not may_edit:
                    return 403, {"detail": "access denied"}
                page.update(json.loads(body))
            return 200, page

        return self.serve(route), page, seen

    def test_page_texts_are_written_once(self) -> None:
        base, page, seen = self.page_site()
        with self.quiet() as text:
            dockerhub.update_page(settings(), KEY, dry_run=False, base=base)
            dockerhub.update_page(settings(), KEY, dry_run=False, base=base)
        self.assertEqual(page["description"], settings().short_text)
        self.assertEqual(page["full_description"], texts.docker_overview(settings()))
        self.assertEqual(sum(line.startswith("PATCH") for line in seen), 1)
        self.assertNotIn(KEY, text.getvalue())

    def test_dry_run_only_signs_in(self) -> None:
        base, page, seen = self.page_site()
        with self.quiet() as text:
            dockerhub.update_page(settings(), KEY, dry_run=True, base=base)
        self.assertIn("would write", text.getvalue())
        self.assertFalse([line for line in seen if line.startswith("PATCH")])
        self.assertEqual(page["description"], "")

    def test_key_that_may_not_edit_is_said_clearly(self) -> None:
        base, _, _ = self.page_site(may_edit=False)
        with self.assertRaisesRegex(web.KitError, "Read, Write, Delete"):
            dockerhub.update_page(settings(), KEY, dry_run=False, base=base)
        with self.assertRaisesRegex(web.KitError, "did not accept the key") as caught:
            dockerhub.update_page(settings(), "wrong", dry_run=False, base=base)
        self.assertNotIn("wrong", str(caught.exception))


class Anaconda(SiteTest):
    def test_dependencies_are_translated(self) -> None:
        self.assertEqual(conda_package.conda_spec("mcp>=2.0.0"), "mcp >=2.0.0")
        self.assertEqual(conda_package.conda_spec("PyYAML >=6, <7"), "pyyaml >=6,<7")
        self.assertEqual(conda_package.conda_spec("httpx"), "httpx")
        for odd in ("mcp[cli]>=2", "x>=1; python_version<'3.11'"):
            with self.assertRaises(web.KitError):
                conda_package.conda_spec(odd)

    def test_recipe_has_the_homepage_and_the_commands(self) -> None:
        manifest = project.Manifest(
            name="example-server",
            version="1.2.3",
            summary="",
            licence="MIT",
            requires_python=">=3.10",
            dependencies=("mcp>=2.0.0",),
            extras={"aws": ("boto3>=1.35.0",)},
            commands={"example-server": "example.server:main"},
            homepage="",
        )
        recipe = conda_package.make_recipe(settings(), manifest, "x.whl", "LICENSE")
        self.assertEqual(recipe["about"]["homepage"], settings().homepage)
        self.assertEqual(recipe["requirements"]["run"], ["python >=3.10", "mcp >=2.0.0"])
        self.assertEqual(recipe["requirements"]["run_constraints"], ["boto3 >=1.35.0"])
        self.assertEqual(json.dumps(recipe).count("codeninety.com"), 1)

    def upload(self, base: str, *, dry: str) -> mock.Mock:
        fake = mock.Mock()
        env = {"ANACONDA_TOKEN": KEY, "VERSION": "1.2.3", "DRY_RUN": dry}
        modules = {"rattler_build": mock.Mock(upload_package_to_anaconda=fake)}
        found = mock.patch.object(conda_package, "find_package", return_value=Path("p.conda"))
        fakes = mock.patch.dict(sys.modules, modules)
        with mock.patch.dict(os.environ, env), fakes, found, self.quiet() as text:
            conda_package.upload(settings(), base)
        self.assertNotIn(KEY, text.getvalue())
        return fake

    def test_upload_once(self) -> None:
        page: dict[str, Any] = {"files": [], "home": settings().homepage}
        base = self.serve(lambda *_: (200, page))
        self.upload(base, dry="false").assert_called_once()
        page["files"] = [{"version": "1.2.3", "basename": "noarch/x.conda"}]
        self.upload(base, dry="false").assert_not_called()

    def test_dry_run_only_checks_the_key(self) -> None:
        base = self.serve(lambda *_: (200, {}))
        self.upload(base, dry="true").assert_not_called()
        self.assertEqual(self.calls, [("GET", "/user", f"token {KEY}")])


class Registry(SiteTest):
    def test_listed_or_not(self) -> None:
        def route(_: str, path: str, __: bytes) -> Answer:
            return (200, {}) if path.endswith("/versions/1.2.3") else (404, {})

        base = self.serve(route)
        self.assertTrue(registry.is_listed("io.github.X/y", "1.2.3", base))
        self.assertFalse(registry.is_listed("io.github.X/y", "1.2.4", base))
        self.assertIn("/v0.1/servers/io.github.X%2Fy/versions/", self.calls[0][1])

    def test_npm_must_name_the_server(self) -> None:
        page = {"name": "p", "version": "1", "mcpName": "io.github.X/y"}
        base = self.serve(lambda *_: (200, page))
        registry.check_npm("io.github.X/y", "p", "1", base=base)
        with self.assertRaisesRegex(web.KitError, "without the mcpName io.github.X/z"):
            registry.check_npm("io.github.X/z", "p", "1", base=base)
        gone = self.serve(lambda *_: (404, {}))
        with self.assertRaisesRegex(web.KitError, "does not show p 1 yet"):
            registry.check_npm("n", "p", "1", base=gone, rounds=2, sleep=lambda _: None)

    def test_waits_until_pypi_shows_the_name(self) -> None:
        answers: list[Answer] = [(404, {}), (200, {"info": {"description": "mcp-name: x"}})]
        base = self.serve(lambda *_: answers.pop(0))
        self.assertTrue(registry.wait_for_pypi("p", "1", base, sleep=lambda _: None))


def git(folder: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false"]
    done = subprocess.run(
        ["git", "-C", str(folder), *who, *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


class CodebergApi(SiteTest):
    def test_creates_configures_and_then_leaves_alone(self) -> None:
        repo: dict[str, Any] = {}

        def route(method: str, path: str, body: bytes) -> Answer:
            if path.endswith("/migrate"):
                sent = json.loads(body)
                self.assertEqual(sent["clone_addr"], "https://github.com/Code-Ninety/example.git")
                self.assertIs(sent["mirror"], False)
                repo.update({"has_issues": True, "website": ""})
                return 201, repo
            if method == "PATCH":
                repo.update(json.loads(body))
                return 200, repo
            if "/search" in path:
                return 200, {}
            return (200, repo) if repo else (404, {})

        site = codeberg.Codeberg(KEY, settings(), self.serve(route))
        self.assertIsNone(site.find())
        site.create()
        self.assertTrue(site.configure(site.find() or {}, "main"))
        self.assertEqual(repo["website"], settings().homepage)
        self.assertIs(repo["has_actions"], False)
        self.calls.clear()
        self.assertFalse(site.configure(site.find() or {}, "main"))
        self.assertEqual(self.writes(), [])

    def test_topics_are_replaced_only_when_they_differ(self) -> None:
        held = ["old"]

        def route(method: str, path: str, body: bytes) -> Answer:
            self.assertEqual(path.split("?")[0], "/api/v1/repos/codeninety/example/topics", method)
            if method == "PUT":
                held[:] = sorted(json.loads(body)["topics"])
                return 204, None
            return 200, {"topics": held}

        site = codeberg.Codeberg(KEY, settings(), self.serve(route))
        self.assertTrue(site.set_topics())
        self.assertEqual(held, ["example-2.0", "mcp", "mcp-server", "python", "sample-data"])
        self.assertFalse(site.set_topics())
        self.assertEqual(len(self.writes()), 1)

    def test_wrong_key_is_an_error_not_a_missing_repository(self) -> None:
        def route(_: str, path: str, __: bytes) -> Answer:
            return (401, {}) if "/search" in path else (404, {})

        with self.assertRaises(web.HttpError):
            codeberg.Codeberg(KEY, settings(), self.serve(route)).find()

    def test_key_without_settings_right_says_what_to_do(self) -> None:
        site = codeberg.Codeberg(KEY, settings(), self.serve(lambda *_: (403, {})))
        with self.assertRaisesRegex(web.KitError, "Website field by hand"):
            site.configure({}, "main")
        site = codeberg.Codeberg(
            KEY, settings(), self.serve(lambda m, *_: (200 if m == "GET" else 403, {}))
        )
        with self.assertRaisesRegex(web.KitError, "the topics on"):
            site.set_topics()

    def test_existing_copy_is_fine(self) -> None:
        codeberg.Codeberg(KEY, settings(), self.serve(lambda *_: (409, {}))).create()


class CodebergPush(SiteTest):
    def setUp(self) -> None:
        super().setUp()
        origin, self.target = self.folder / "origin", self.folder / "target.git"
        origin.mkdir()
        git(origin, "init", "-q", "-b", "main")
        git(origin, "commit", "-q", "--allow-empty", "-m", "one")
        git(origin, "tag", "v1.0.0")
        self.source = self.folder / "source"
        git(self.folder, "clone", "-q", str(origin), str(self.source))
        git(self.folder, "init", "-q", "--bare", str(self.target))

    def push(self, *, dry: bool = False) -> str:
        return codeberg.push(self.source, str(self.target), "main", KEY, "codeninety", dry=dry)

    def test_dry_run_sends_nothing(self) -> None:
        self.push(dry=True)
        self.assertEqual(git(self.target, "for-each-ref"), "")

    def test_branch_and_tags_arrive_and_a_second_run_changes_nothing(self) -> None:
        self.push()
        first = git(self.target, "for-each-ref")
        self.assertIn("refs/heads/main", first)
        self.assertIn("refs/tags/v1.0.0", first)
        self.push()
        self.assertEqual(git(self.target, "for-each-ref"), first)

    def test_a_rewritten_history_is_taken_over(self) -> None:
        self.push()
        git(self.source, "checkout", "-q", "--orphan", "other")
        git(self.source, "commit", "-q", "--allow-empty", "-m", "different")
        git(self.source, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertIn("forced update", self.push())

    def test_git_gets_the_key_from_the_helper(self) -> None:
        env = {**os.environ, "CODEBERG_ACCOUNT": "codeninety", "CODEBERG_TOKEN": KEY}
        command = ["git", "-c", "credential.helper=", "-c", f"credential.helper={codeberg.HELPER}"]
        done = subprocess.run(
            [*command, "credential", "fill"],
            input="protocol=https\nhost=codeberg.org\n\n",
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn(f"username=codeninety\npassword={KEY}", done.stdout)
        self.assertNotIn(KEY, " ".join(command))


SERVER = """
import json, sys
print("starting", flush=True)
for line in sys.stdin:
    m = json.loads(line)
    r = {"initialize": {"serverInfo": {"name": "x", "version": "1"}},
         "tools/list": {"tools": [{"name": "status"}]},
         "tools/call": {"content": [], "isError": FAILS}}.get(m["method"])
    if "id" in m:
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
"""


class Smoke(unittest.TestCase):
    def talk(self, code: str, tool: str = "status", timeout: float = 20.0) -> str:
        return smoke.talk([sys.executable, "-c", textwrap.dedent(code)], tool, timeout)

    def test_good_server(self) -> None:
        self.assertIn("status answered", self.talk(SERVER.replace("FAILS", "False")))

    def test_bad_servers(self) -> None:
        with self.assertRaisesRegex(web.KitError, "reported an error"):
            self.talk(SERVER.replace("FAILS", "True"))
        with self.assertRaisesRegex(web.KitError, "no tool other"):
            self.talk(SERVER.replace("FAILS", "False"), "other")
        with self.assertRaisesRegex(web.KitError, "stopped before"):
            self.talk("raise SystemExit(1)")
        with self.assertRaisesRegex(web.KitError, "in time"):
            self.talk("import time; time.sleep(30)", timeout=0.5)


if __name__ == "__main__":
    unittest.main()
