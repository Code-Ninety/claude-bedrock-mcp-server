"""Settings, homepage rule, plan and texts."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path
from typing import Any, ClassVar

from support import KIT, SiteTest, raw_settings, settings

import plan
import project
import texts
from web import KitError

PYPROJECT = """
[project]
name = "example-server"
version = "1.2.3"
license = { text = "MIT" }
requires-python = ">=3.10"
dependencies = ["mcp>=2.0.0"]
[project.optional-dependencies]
aws = ["boto3>=1.35.0"]
[project.urls]
Homepage = "https://codeninety.com/services/example"
[project.scripts]
example-server = "example.server:main"
"""


class SettingsRules(unittest.TestCase):
    def problem(self, **changes: Any) -> str:
        with self.assertRaises(KitError) as caught:
            project.parse_settings({**raw_settings(), **changes})
        return str(caught.exception)

    def test_complete_settings_pass(self) -> None:
        self.assertEqual(settings().repo_name, "example")

    def test_homepage_must_be_there_and_ours(self) -> None:
        self.assertIn("homepage is missing", self.problem(homepage=""))
        self.assertIn("homepage is missing", self.problem(homepage=None))
        for wrong in (
            "http://codeninety.com/services/example",
            "https://codeninety.com",
            "https://codeninety.com.example.org/x",
            "https://www.codeninety.com/services/example",
            "https://example.org/https://codeninety.com/",
        ):
            self.assertIn("is not inside", self.problem(homepage=wrong))
        self.assertIn("plain page", self.problem(homepage="https://codeninety.com/a?b=c"))

    def test_other_gaps_stop_too(self) -> None:
        self.assertIn("about is missing", self.problem(about=" "))
        self.assertIn("longer than 100", self.problem(short_text="x" * 101))
        self.assertIn("unknown field: hompage", self.problem(hompage="x"))
        self.assertIn("sites must say", self.problem(sites={"pypi": True}))
        self.assertIn("only the homepage", self.problem(about="See https://codeninety.com/x"))

    def test_keywords_fit_every_site(self) -> None:
        good = raw_settings()["keywords"]
        self.assertEqual(project.topic("Example  Server 2.0"), "example-server-2.0")
        self.assertIn("keywords must be a list", self.problem(keywords=None))
        for wrong in ([], good[:4], [f"term {n}" for n in range(11)], [*good, "mcp SERVER"]):
            self.assertIn("5 to 10 different", self.problem(keywords=wrong))
        for word in ("C++", "a, b", "-x", "x" * 36, "caf\u00e9"):
            self.assertIn("may only hold", self.problem(keywords=[*good, word]))
        settings(keywords=[*good, "x" * 35])
        self.assertIn("only the homepage", self.problem(keywords=[*good, "codeninety.com"]))

    def test_maintainer_is_short_plain_text(self) -> None:
        self.assertIn("maintainer is missing", self.problem(maintainer=""))
        for wrong in ("x" * 61, "[Code](x)", "a\nb", "<b>Code</b>"):
            self.assertIn("maintainer must be plain", self.problem(maintainer=wrong))
        self.assertIn("only the homepage", self.problem(maintainer="codeninety.com"))

    def test_fields_of_sites_that_are_off_may_be_left_out(self) -> None:
        off = dict.fromkeys(("pypi", "mcp_registry", "dockerhub", "anaconda"), False)
        raw = {**raw_settings(), "sites": {**off, "zenodo": True, "codeberg": True}}
        for key in ("package", "image", "sample_mode", "smoke_tool"):
            self.assertIn(f"{key} is missing", self.problem(**{key: ""}))
            del raw[key]
        got = project.parse_settings(raw)
        text = texts.zenodo_description(got)
        self.assertIn("<p>You need:</p>", text)
        self.assertNotIn("<p></p>", text)
        self.assertEqual(text.count("codeninety.com"), 1)
        for key in ("homepage", "maintainer", "about", "usage", "licence"):
            with self.assertRaises(KitError):
                project.parse_settings({**raw, key: ""})

    def test_empty_example_is_refused(self) -> None:
        with self.assertRaises(KitError):
            project.parse_settings({})


class ReleaseRules(SiteTest):
    def setUp(self) -> None:
        super().setUp()
        self.write("https://codeninety.com/services/example")

    def write(self, server_home: str, pyproject: str = PYPROJECT) -> None:
        (self.folder / "pyproject.toml").write_text(pyproject)
        server = {"websiteUrl": server_home, "version": "1.2.3", "packages": [{"version": "1.2.3"}]}
        (self.folder / "server.json").write_text(json.dumps(server))

    def test_matching_files_pass(self) -> None:
        self.assertEqual(project.check_release(settings(), self.folder, "1.2.3"), [])

    def test_homepage_differs_in_server_json(self) -> None:
        self.write("https://codeninety.com/other")
        found = project.check_release(settings(), self.folder, "1.2.3")
        self.assertEqual(len(found), 1)
        self.assertIn("server.json has the homepage", found[0])

    def test_homepage_differs_or_is_missing_in_pyproject(self) -> None:
        for text in (
            PYPROJECT.replace("services/example", "services/x"),
            PYPROJECT.replace("Homepage", "Docs"),
        ):
            self.write("https://codeninety.com/services/example", text)
            found = project.check_release(settings(), self.folder, "1.2.3")
            self.assertEqual(len(found), 1)
            self.assertIn("pyproject.toml has the homepage", found[0])

    def test_tag_and_files_must_name_one_version(self) -> None:
        self.assertEqual(len(project.check_release(settings(), self.folder, "1.2.4")), 2)

    def test_licence_must_agree(self) -> None:
        found = project.check_release(settings(licence="Apache-2.0"), self.folder, "1.2.3")
        self.assertEqual(found, ["pyproject.toml has the licence 'MIT'"])

    def test_project_without_a_package(self) -> None:
        (self.folder / "pyproject.toml").unlink()
        (self.folder / "server.json").unlink()
        self.assertEqual(len(project.check_release(settings(), self.folder, "1.2.3")), 2)
        only = {**dict.fromkeys(project.SITES, False), "zenodo": True, "codeberg": True}
        self.assertEqual(project.check_release(settings(sites=only), self.folder, "1.2.3"), [])


class Plan(unittest.TestCase):
    manual: ClassVar[dict[str, str]] = {
        "EVENT_NAME": "workflow_dispatch",
        "TAG": "v1.2.3",
        "DRY_RUN": "true",
        "REF_NAME": "main",
        "DEFAULT_BRANCH": "main",
        "SITE_ZENODO": "true",
        "SITE_PYPI": "false",
    }

    def test_release_goes_to_every_site_that_is_on(self) -> None:
        sites = {**dict.fromkeys(project.SITES, True), "codeberg": False}
        got = plan.plan(settings(sites=sites), {"EVENT_NAME": "release", "TAG": "v1.2.3"})
        self.assertEqual([s for s in project.SITES if not got[s]], ["codeberg"])
        self.assertIs(got["dry_run"], False)

    def test_manual_run_is_dry_unless_told_otherwise(self) -> None:
        for value in ("true", "", "no"):
            self.assertIs(plan.plan(settings(), {**self.manual, "DRY_RUN": value})["dry_run"], True)
        self.assertIs(plan.plan(settings(), {**self.manual, "DRY_RUN": "false"})["dry_run"], False)

    def test_manual_run_takes_only_the_chosen_sites(self) -> None:
        got = plan.plan(settings(), self.manual)
        self.assertEqual([s for s in project.SITES if got[s]], ["zenodo"])
        self.assertIs(got["wheel"], False)

    def test_real_manual_run_needs_the_default_branch(self) -> None:
        with self.assertRaises(KitError):
            plan.plan(settings(), {**self.manual, "DRY_RUN": "false", "REF_NAME": "other"})

    def test_strange_tags_are_refused(self) -> None:
        for tag in ("", "1.2.3", "v1.2", "v1.2.3; rm -rf /", "v1.2.3\nx=y"):
            with self.assertRaises(KitError):
                plan.plan(settings(), {**self.manual, "TAG": tag})

    def test_test_versions_stay_off_the_four_sites(self) -> None:
        got = plan.plan(settings(), {"EVENT_NAME": "release", "TAG": "v1.2.3rc1"})
        self.assertEqual([s for s in project.SITES if got[s]], ["pypi", "mcp_registry"])


class Texts(unittest.TestCase):
    def test_one_homepage_link_per_text(self) -> None:
        for text in (texts.docker_overview(settings()), texts.zenodo_description(settings())):
            self.assertEqual(text.count("codeninety.com"), 1)
        labels = texts.docker_labels(settings(), version="1.2.3", revision="abc", created="now")
        for text in (texts.conda_description(settings()), labels):
            self.assertEqual(text.count("codeninety.com"), 0)

    def test_link_says_who_maintains_it(self) -> None:
        home = settings().homepage
        self.assertTrue(
            texts.docker_overview(settings()).endswith(
                f"\n\nMaintained by [Code Ninety, example & more]({home})\n"
            )
        )
        self.assertTrue(
            texts.zenodo_description(settings()).endswith(
                f'<p>Maintained by <a href="{home}">Code Ninety, example &amp; more</a></p>'
            )
        )

    def test_html_is_escaped(self) -> None:
        self.assertIn("one thing &amp; does", texts.zenodo_description(settings()))


@unittest.skipUnless(project.SETTINGS_FILE.exists(), "the master copy has no settings")
class ThisProject(unittest.TestCase):
    def test_settings_fit_the_project(self) -> None:
        own = project.load_settings()
        root = KIT.parent.parent
        manifest = project.load_manifest(root)
        version = manifest.version if manifest else "0.0.0"
        self.assertEqual(project.check_release(own, root, version), [])


class Workflows(unittest.TestCase):
    """Rules for every workflow file of the project, not only for the kit's own."""

    def setUp(self) -> None:
        folder = KIT.parent.parent / ".github" / "workflows"
        self.files = {p.name: p.read_text() for p in Path(folder).glob("*.y*ml")}

    def test_actions_are_fixed_to_a_commit(self) -> None:
        for name, text in self.files.items():
            for line in re.findall(r"uses:.*", text):
                self.assertRegex(line, r"^uses: [\w./-]+@[0-9a-f]{40} # v[\d.]+$", name)

    def test_no_key_in_a_workflow_that_runs_on_pull_requests(self) -> None:
        for name, text in self.files.items():
            if re.search(r"^\s+pull_request|^on:.*pull_request|workflow_run", text, re.M):
                self.assertNotIn("secrets.", text, name)
                self.assertNotIn("id-token", text, name)

    def test_each_key_is_used_only_where_it_is_needed(self) -> None:
        """One step each; Docker Hub two: "docker login" for the image, and the page's texts."""
        text = self.files["publish.yml"]
        keys = re.findall(r"secrets\.(\w+)", text)
        docker = ["DOCKERHUB_TOKEN", "DOCKERHUB_TOKEN"]
        self.assertEqual(
            sorted(keys), ["ANACONDA_TOKEN", "CODEBERG_TOKEN", *docker, "ZENODO_TOKEN"]
        )
        self.assertNotRegex(text, r"secrets: inherit|toJSON\(secrets")


if __name__ == "__main__":
    unittest.main()
