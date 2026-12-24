import io
import json
import unittest
from unittest import mock

from prforge.github import GitHub, GitHubError


class FakeResponse(io.BytesIO):
    def __init__(self, body, headers=None, status=200):
        super().__init__(body.encode())
        self.headers = headers or {}
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class RawFileTests(unittest.TestCase):
    """Regression: a raw file fetch returns markdown, not JSON, and must not raise."""

    def test_raw_file_returns_text(self):
        gh = GitHub(token="t")
        body = "# Contributing\n\nOpen a pull request.\n"
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(body)):
            text = gh.raw_file("owner/repo", "CONTRIBUTING.md")
        self.assertIn("Open a pull request", text)

    def test_json_call_still_parses(self):
        gh = GitHub(token="t")
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(json.dumps({"full_name": "a/b"}))):
            self.assertEqual(gh.repo("a/b")["full_name"], "a/b")

    def test_empty_body_is_empty_dict(self):
        gh = GitHub(token="t")
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse("")):
            self.assertEqual(gh.get("/x"), {})

    def test_missing_file_returns_none(self):
        gh = GitHub(token="t")
        err = GitHubError(404, "Not Found", "/repos/o/r/contents/x")
        with mock.patch("urllib.request.urlopen", side_effect=_raise(err)):
            self.assertIsNone(gh.raw_file("o/r", "x"))


def _raise(exc):
    def inner(*a, **k):
        raise exc
    return inner


if __name__ == "__main__":
    unittest.main()
