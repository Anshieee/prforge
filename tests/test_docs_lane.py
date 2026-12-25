import tempfile
import unittest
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
            raise OSError("no route to host")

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
