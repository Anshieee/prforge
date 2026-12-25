import tempfile
import unittest
import urllib.error
from pathlib import Path

from prforge import docs_lane


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class FakeOpener:
    """Stands in for urllib: dead.test fails, live.test resolves."""

    def __init__(self, dead=("dead.test",)):
        self.dead = dead
        self.seen = []

    def __call__(self, req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        self.seen.append(url)
        if any(d in url for d in self.dead):
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

        class R:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return R()


class FindDefectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_dead_link_found(self):
        _write(self.root / "README.md", "See [the docs](https://dead.test/page) for details.\n")
        defects = docs_lane.find_defects(str(self.root), opener=FakeOpener())
        kinds = [d.kind for d in defects]
        self.assertIn("dead_link", kinds)
        self.assertEqual(defects[0].token, "https://dead.test/page")

    def test_live_link_not_flagged(self):
        _write(self.root / "README.md", "See [the docs](https://live.test/page).\n")
        defects = docs_lane.find_defects(str(self.root), opener=FakeOpener())
        self.assertEqual([d for d in defects if d.kind == "dead_link"], [])

    def test_documented_flag_missing_from_code(self):
        _write(self.root / "README.md", "Run `tool --frobnicate` to start.\n")
        _write(self.root / "tool.py", "import argparse\np=argparse.ArgumentParser()\np.add_argument('--verbose')\n")
        defects = docs_lane.find_defects(str(self.root), check_links=False)
        flags = [d for d in defects if d.kind == "missing_flag"]
        self.assertEqual(len(flags), 1)
        self.assertEqual(flags[0].token, "--frobnicate")

    def test_documented_flag_that_exists_is_fine(self):
        _write(self.root / "README.md", "Run `tool --verbose` to start.\n")
        _write(self.root / "tool.py", "p.add_argument('--verbose')\n")
        defects = docs_lane.find_defects(str(self.root), check_links=False)
        self.assertEqual([d for d in defects if d.kind == "missing_flag"], [])

    def test_missing_path_found(self):
        _write(self.root / "README.md", "Copy `scripts/setup.sh` first.\n")
        _write(self.root / "scripts" / "other.sh", "echo hi\n")
        defects = docs_lane.find_defects(str(self.root), check_links=False)
        paths = [d for d in defects if d.kind == "missing_path"]
        self.assertEqual(len(paths), 1)
        self.assertEqual(paths[0].token, "scripts/setup.sh")

    def test_existing_path_is_fine(self):
        _write(self.root / "README.md", "Copy `scripts/setup.sh` first.\n")
        _write(self.root / "scripts" / "setup.sh", "echo hi\n")
        defects = docs_lane.find_defects(str(self.root), check_links=False)
        self.assertEqual([d for d in defects if d.kind == "missing_path"], [])

    def test_dead_links_come_first(self):
        _write(self.root / "README.md", "Run `tool --nope`.\nAlso https://dead.test/x\n")
        _write(self.root / "tool.py", "x = 1\n")
        defects = docs_lane.find_defects(str(self.root), opener=FakeOpener())
        self.assertEqual(defects[0].kind, "dead_link")


class VerifyFixTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_dead_link_still_present_fails(self):
        _write(self.root / "README.md", "See https://dead.test/page\n")
        d = docs_lane.Defect("dead_link", "README.md", 1, "https://dead.test/page", "dead")
        ok, why = docs_lane.verify_fix(str(self.root), d, opener=FakeOpener())
        self.assertFalse(ok)
        self.assertIn("still in", why)

    def test_dead_link_replaced_with_live_one_passes(self):
        _write(self.root / "README.md", "See https://live.test/page\n")
        d = docs_lane.Defect("dead_link", "README.md", 1, "https://dead.test/page", "dead")
        ok, why = docs_lane.verify_fix(str(self.root), d, opener=FakeOpener())
        self.assertTrue(ok, why)

    def test_dead_link_removed_with_sentence_kept_passes(self):
        # deleting a dead link and keeping the sentence readable is a fix
        _write(self.root / "README.md", "The upstream project page is gone for now.\n")
        d = docs_lane.Defect("dead_link", "README.md", 1, "https://dead.test/page", "dead",
                             line_text="The upstream project page https://dead.test/page is gone for now.")
        ok, why = docs_lane.verify_fix(str(self.root), d, opener=FakeOpener())
        self.assertTrue(ok, why)

    def test_dead_link_removed_by_deleting_the_line_fails(self):
        _write(self.root / "README.md", "Unrelated.\n")
        d = docs_lane.Defect("dead_link", "README.md", 1, "https://dead.test/page", "dead",
                             line_text="The upstream project page https://dead.test/page is gone for now.")
        ok, why = docs_lane.verify_fix(str(self.root), d, opener=FakeOpener())
        self.assertFalse(ok)

    def test_replacement_that_is_also_dead_fails(self):
        _write(self.root / "README.md", "See https://dead.test/other\n")
        d = docs_lane.Defect("dead_link", "README.md", 1, "https://dead.test/page", "dead")
        ok, why = docs_lane.verify_fix(str(self.root), d, opener=FakeOpener())
        self.assertFalse(ok)

    def test_flag_mention_removed_passes(self):
        _write(self.root / "README.md", "Run tool to start.\n")
        d = docs_lane.Defect("missing_flag", "README.md", 1, "--frobnicate", "nope")
        ok, why = docs_lane.verify_fix(str(self.root), d)
        self.assertTrue(ok)

    def test_flag_mention_kept_and_still_absent_fails(self):
        _write(self.root / "README.md", "Run tool --frobnicate.\n")
        _write(self.root / "tool.py", "x = 1\n")
        d = docs_lane.Defect("missing_flag", "README.md", 1, "--frobnicate", "nope")
        ok, why = docs_lane.verify_fix(str(self.root), d)
        self.assertFalse(ok)

    def test_unknown_defect_kind_fails_closed(self):
        _write(self.root / "README.md", "x\n")
        d = docs_lane.Defect("typo", "README.md", 1, "teh", "misspelled")
        ok, why = docs_lane.verify_fix(str(self.root), d)
        self.assertFalse(ok)
        self.assertIn("unknown defect kind", why)

    def test_prompt_names_file_line_and_evidence(self):
        _write(self.root / "README.md", "a\nb\nhttps://dead.test/x\n")
        d = docs_lane.Defect("dead_link", "README.md", 3, "https://dead.test/x", "https://dead.test/x does not resolve")
        prompt = docs_lane.prompt_for(d, str(self.root))
        self.assertIn("README.md", prompt)
        self.assertIn("line 3", prompt)
        self.assertIn("does not resolve", prompt)


if __name__ == "__main__":
    unittest.main()


class FalsePositiveTests(unittest.TestCase):
    """A wrong 'missing flag' is exactly the plausible-but-wrong PR we must not open."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        _write(self.root / "tool.py", "p.add_argument('--verbose')\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_pip_flag_in_install_line_is_ignored(self):
        _write(self.root / "README.md", "```\npip install -e . --no-deps\n```\n")
        self.assertEqual(docs_lane.find_defects(str(self.root), check_links=False), [])

    def test_npm_flag_in_install_line_is_ignored(self):
        _write(self.root / "README.md", "Run `npm install --save-dev thing` first.\n")
        self.assertEqual(docs_lane.find_defects(str(self.root), check_links=False), [])

    def test_universal_flag_is_ignored(self):
        _write(self.root / "README.md", "See `tool --version` for the build.\n")
        self.assertEqual(docs_lane.find_defects(str(self.root), check_links=False), [])

    def test_project_flag_on_a_normal_line_is_still_flagged(self):
        _write(self.root / "README.md", "Run `tool --frobnicate` to start.\n")
        defects = docs_lane.find_defects(str(self.root), check_links=False)
        self.assertEqual([d.kind for d in defects], ["missing_flag"])

    def test_flag_on_a_line_about_another_tool_is_ignored(self):
        # acestep is not a command this repo ships, so --add is not its flag
        _write(self.root / "README.md", "Run `acestep --add song.mp3` to add a track.\n")
        self.assertEqual(docs_lane.find_defects(str(self.root), check_links=False), [])

    def test_no_known_command_means_no_flag_defects(self):
        with tempfile.TemporaryDirectory() as d2:
            _write(Path(d2) / "README.md", "Run `whatever --frobnicate` to start.\n")
            _write(Path(d2) / "pkg" / "mod.py", "x = 1\n")
            self.assertEqual(docs_lane.find_defects(d2, check_links=False), [])

    def test_cli_name_from_pyproject_scripts(self):
        with tempfile.TemporaryDirectory() as d3:
            _write(Path(d3) / "README.md", "Run `mytool --frobnicate` to start.\n")
            _write(Path(d3) / "pyproject.toml",
                   '[project]\nname = "x"\n[project.scripts]\nmytool = "x.cli:main"\n')
            _write(Path(d3) / "x" / "cli.py", "x = 1\n")
            kinds = [d.kind for d in docs_lane.find_defects(d3, check_links=False)]
            self.assertEqual(kinds, ["missing_flag"])

    def test_badge_urls_are_not_checked(self):
        _write(self.root / "README.md", "![build](https://img.shields.io/badge/x-y-red)\n")
        self.assertEqual(docs_lane.find_defects(str(self.root), opener=FakeOpener()), [])

    def test_non_ascii_urls_are_skipped(self):
        _write(self.root / "README.md", "![badge](https://img.shields.io/badge/privacy-crimson)\n")
        self.assertEqual(docs_lane.find_defects(str(self.root), opener=FakeOpener()), [])


class NoiseUrlTests(unittest.TestCase):
    def test_github_stargazers_page_is_not_a_dead_link(self):
        with tempfile.TemporaryDirectory() as d:
            _write(Path(d) / "README.md", "[stars](https://github.com/o/r/stargazers)\n")
            self.assertEqual(docs_lane.find_defects(d, opener=FakeOpener()), [])

    def test_a_link_must_fail_twice_before_being_reported(self):
        class Flaky:
            def __init__(self):
                self.calls = 0

            def __call__(self, req, timeout=None):
                self.calls += 1
                if self.calls == 1:
                    raise urllib.error.HTTPError(str(req), 500, "boom", {}, None)

                class R:
                    status = 200

                    def __enter__(self):
                        return self

                    def __exit__(self, *a):
                        return False

                return R()

        with tempfile.TemporaryDirectory() as d:
            _write(Path(d) / "README.md", "[docs](https://flaky.test/x)\n")
            self.assertEqual(docs_lane.find_defects(d, opener=Flaky()), [])

class RelativeLinkTests(unittest.TestCase):
    """A link to a file that is not in the repo is a defect a machine can see."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _defects(self):
        return docs_lane.find_defects(str(self.root), check_links=False)

    def test_relative_link_to_missing_file_is_found(self):
        _write(self.root / "README.md", "See [the guide](docs/guide.md) for details.\n")
        kinds = [(d.kind, d.token) for d in self._defects()]
        self.assertEqual(kinds, [("dead_rel_link", "docs/guide.md")])

    def test_relative_link_that_exists_is_fine(self):
        _write(self.root / "README.md", "See [the guide](docs/guide.md) for details.\n")
        _write(self.root / "docs" / "guide.md", "# Guide\n")
        self.assertEqual(self._defects(), [])

    def test_a_file_that_moved_but_is_still_there_is_not_called_broken(self):
        _write(self.root / "README.md", "See [the guide](old/guide.md).\n")
        _write(self.root / "docs" / "guide.md", "# Guide\n")
        self.assertEqual(self._defects(), [])

    def test_link_that_climbs_out_of_the_repo_is_ignored(self):
        # ../../releases/tag is written for GitHub's web view, not a file path
        _write(self.root / "README.md", "See [releases](../../releases/tag/v1).\n")
        self.assertEqual(self._defects(), [])

    def test_link_with_template_or_url_is_ignored(self):
        _write(self.root / "README.md", "[a]({{ site.url }}/x.md) [b](https://x.test/y.md)\n")
        self.assertEqual(self._defects(), [])

    def test_dead_relative_link_fixed_when_the_target_appears(self):
        _write(self.root / "README.md", "See [the guide](docs/guide.md) for details.\n")
        d = docs_lane.Defect("dead_rel_link", "README.md", 1, "docs/guide.md", "missing",
                             line_text="See [the guide](docs/guide.md) for details.")
        ok, _ = docs_lane.verify_fix(str(self.root), d)
        self.assertFalse(ok)
        _write(self.root / "docs" / "guide.md", "# Guide\n")
        ok, why = docs_lane.verify_fix(str(self.root), d)
        self.assertTrue(ok, why)

    def test_dead_relative_link_fixed_when_removed_and_sentence_kept(self):
        _write(self.root / "README.md", "See the guide in the docs folder for details.\n")
        d = docs_lane.Defect("dead_rel_link", "README.md", 1, "docs/guide.md", "missing",
                             line_text="See [the guide](docs/guide.md) in the docs folder for details.")
        ok, why = docs_lane.verify_fix(str(self.root), d)
        self.assertTrue(ok, why)

    def test_anchor_that_matches_no_heading_is_found(self):
        _write(self.root / "README.md", "# Install\n\nSee [setup](#instal).\n")
        kinds = [(d.kind, d.token) for d in self._defects()]
        self.assertEqual(kinds, [("bad_anchor", "#instal")])

    def test_anchor_that_matches_a_heading_is_fine(self):
        _write(self.root / "README.md", "# Install\n\nSee [setup](#install).\n")
        self.assertEqual(self._defects(), [])

    def test_anchor_across_files_is_checked(self):
        _write(self.root / "README.md", "See [x](docs/guide.md#setup-steps).\n")
        _write(self.root / "docs" / "guide.md", "# Setup\n")
        kinds = [(d.kind, d.token) for d in self._defects()]
        self.assertEqual(kinds, [("bad_anchor", "docs/guide.md#setup-steps")])

    def test_anchor_fixed_when_heading_added(self):
        _write(self.root / "README.md", "# Install\n\nSee [setup](#setup).\n")
        d = docs_lane.Defect("bad_anchor", "README.md", 3, "#setup", "no heading",
                             line_text="See [setup](#setup).")
        ok, _ = docs_lane.verify_fix(str(self.root), d)
        self.assertFalse(ok)
        _write(self.root / "README.md", "# Install\n\n## Setup\n\nSee [setup](#setup).\n")
        ok, why = docs_lane.verify_fix(str(self.root), d)
        self.assertTrue(ok, why)

    def test_anchor_fixed_when_the_link_goes(self):
        _write(self.root / "README.md", "# Install\n\nSee the setup section.\n")
        d = docs_lane.Defect("bad_anchor", "README.md", 3, "#setup", "no heading",
                             line_text="See [setup](#setup).")
        ok, why = docs_lane.verify_fix(str(self.root), d)
        self.assertTrue(ok, why)

class LinkStateTests(unittest.TestCase):
    """Only a 4xx/5xx answer is evidence; everything else is unknown."""

    def test_404_is_dead(self):
        def opener(req, timeout=None):
            raise urllib.error.HTTPError(str(req), 404, "Not Found", {}, None)
        self.assertEqual(docs_lane.url_state("https://x.test/a", opener=opener), "dead")

    def test_a_refused_connection_is_unknown_not_dead(self):
        def opener(req, timeout=None):
            raise OSError("connection reset by peer")
        self.assertEqual(docs_lane.url_state("https://x.test/a", opener=opener), "unknown")

    def test_403_for_robots_is_alive(self):
        def opener(req, timeout=None):
            raise urllib.error.HTTPError(str(req), 403, "Forbidden", {}, None)
        self.assertEqual(docs_lane.url_state("https://x.test/a", opener=opener), "ok")

    def test_an_unreachable_link_is_not_reported(self):
        with tempfile.TemporaryDirectory() as d:
            _write(Path(d) / "README.md", "See https://qm.example.test/q/abc for the group.\n")

            def opener(req, timeout=None):
                raise OSError("reset")
            self.assertEqual(docs_lane.find_defects(d, opener=opener), [])

    def test_localhost_and_example_hosts_are_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            _write(Path(d) / "README.md",
                   "Open http://127.0.0.1:8765/ui then http://localhost:3000/x\n")
            self.assertEqual(docs_lane.find_defects(d, opener=FakeOpener()), [])

    def test_a_relative_link_to_a_directory_is_fine(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            _write(root / "docs" / "index.md", "# Index\n")
            (root / "docs" / "data").mkdir()
            _write(root / "README.md", "See [data](docs/data) for loading.\n")
            self.assertEqual(docs_lane.find_defects(d, check_links=False), [])

    def test_a_path_under_an_environment_variable_is_not_a_repo_path(self):
        with tempfile.TemporaryDirectory() as d:
            _write(Path(d) / "README.md",
                   "State lives in `XINFERENCE_HOME/worker-relaunches.json` on the host.\n")
            self.assertEqual(docs_lane.find_defects(d, check_links=False), [])

    def test_an_absolute_path_is_not_a_repo_path(self):
        with tempfile.TemporaryDirectory() as d:
            _write(Path(d) / "README.md", "Set it to `/srv/strata/model.json` before starting.\n")
            self.assertEqual(docs_lane.find_defects(d, check_links=False), [])
