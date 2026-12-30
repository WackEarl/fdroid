import contextlib
import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from support import load

check = load("check-releases")

APP = {"id": "com.example.app", "repo": "o/r", "asset_pattern": "App-*.apk"}


class CheckReleasesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = self.root = Path(tmp.name)
        (root / "apps.json").write_text(json.dumps([APP]))
        (root / "config.yml").write_text("repo_url: https://example.com/repo\n")
        self.output = root / "output"
        self.releases = [{"tagName": "v1", "publishedAt": "2026-01-01T00:00:00Z"}]
        self.published = ["App-v1.apk"]
        patches = [
            mock.patch.object(check, "gh_json", self.fake_gh),
            mock.patch.object(check.urllib.request, "urlopen", self.fake_urlopen),
            mock.patch.object(check.Path, "cwd", return_value=root),
            mock.patch.object(check.time, "sleep"),
            mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(self.output)}),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def fake_gh(self, *args):
        if args[1] == "view":
            return {"assets": [{"name": f"App-{args[2]}.apk"}, {"name": "notes.txt"}]}
        excluded = "--exclude-pre-releases" in args
        return [
            {**r, "isPrerelease": r.get("prerelease", False)}
            for r in self.releases if not (excluded and r.get("prerelease"))
        ]

    def fake_urlopen(self, request, timeout):
        if self.published is None:
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", None, None)
        versions = {n: {"file": {"name": f"/{n}"}} for n in self.published}
        return io.BytesIO(json.dumps({"packages": {APP["id"]: {"versions": versions}}}).encode())

    def main(self, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return check.main(list(args))

    def needed(self):
        self.assertEqual(self.main(), 0)
        return self.output.read_text()

    def test_same_state(self):
        self.assertEqual(self.needed(), "needed=false\n")

    def test_new_release(self):
        self.releases.append({"tagName": "v2", "publishedAt": "2026-02-01T00:00:00Z"})
        self.assertEqual(self.needed(), "needed=true\n")

    def test_only_prerelease_is_new(self):
        self.releases.append(
            {"tagName": "v2-rc1", "publishedAt": "2026-02-01T00:00:00Z", "prerelease": True},
        )
        self.assertEqual(self.needed(), "needed=false\n")

    def enable_prerelease(self):
        (self.root / "apps.json").write_text(json.dumps([{**APP, "include_prerelease": True}]))
        self.releases.append(
            {"tagName": "v2-rc1", "publishedAt": "2026-02-01T00:00:00Z", "prerelease": True},
        )

    def test_new_prerelease_with_switch(self):
        self.enable_prerelease()
        self.assertEqual(self.needed(), "needed=true\n")

    def test_published_prerelease_with_switch(self):
        self.enable_prerelease()
        self.published.append("App-v2-rc1.apk")
        self.assertEqual(self.needed(), "needed=false\n")

    def test_verify_missing_prerelease(self):
        self.enable_prerelease()
        self.assertEqual(self.main("--verify"), 1)

    def test_index_not_found(self):
        self.published = None
        self.assertEqual(self.needed(), "needed=true\n")

    def test_verify(self):
        self.assertEqual(self.main("--verify"), 0)
        self.published = []
        self.assertEqual(self.main("--verify"), 1)
        self.assertEqual(check.time.sleep.call_count, check.VERIFY_ATTEMPTS - 1)


if __name__ == "__main__":
    unittest.main()
