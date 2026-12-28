import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import load

build = load("build-repo")

APP = "com.example.app"


def quiet():
    return contextlib.redirect_stdout(io.StringIO())


class TempDirTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)


class AddBuildsTest(TempDirTest):
    def test_multiple_versions_ascending(self):
        metadata = self.tmp / "app.yml"
        metadata.write_text("AutoName: Example\n")
        build.add_builds(metadata, [
            {"versionCode": 12, "versionName": "1.2"},
            {"versionCode": 9, "versionName": "0.9"},
        ])
        self.assertEqual(metadata.read_text(), (
            "AutoName: Example\n\n"
            "Builds:\n"
            '  - versionName: "0.9"\n'
            "    versionCode: 9\n"
            '  - versionName: "1.2"\n'
            "    versionCode: 12\n"
            'CurrentVersion: "1.2"\n'
            "CurrentVersionCode: 12\n"
        ))


class DownloadTest(TempDirTest):
    def test_foreign_package_is_removed_and_date_is_publication_time(self):
        def fake_run(cmd, cwd=None):
            tag = cmd[3]
            (Path(cmd[cmd.index("--dir") + 1]) / f"App-{tag}.apk").write_bytes(tag.encode())
            return ""

        ids = {"App-v2.apk": (APP, 2, "2"), "App-v1.apk": ("old.id", 1, "1")}
        repo_dir = self.tmp / "repo"
        repo_dir.mkdir()
        releases = [
            {"tagName": "v2", "publishedAt": "2026-01-02T03:04:05Z"},
            {"tagName": "v1", "publishedAt": "2025-01-02T03:04:05Z"},
        ]
        with mock.patch.object(build, "run", fake_run), \
                mock.patch.object(build, "read_apk_id", lambda _, apk: ids[apk.name]), quiet() as out:
            apks = build.download_apks(
                "o/r", "App-*.apk", releases, APP, repo_dir, self.tmp / "scratch", "python3",
            )
        self.assertEqual([p.name for p in repo_dir.iterdir()], ["App-v2.apk"])
        self.assertEqual([a["tag"] for a in apks], ["v2"])
        self.assertEqual(os.stat(repo_dir / "App-v2.apk").st_mtime, 1767323045)
        self.assertIn("Removing App-v1.apk: package ID old.id", out.getvalue())


class ChangelogTest(TempDirTest):
    PATH = "fastlane/metadata/android"

    def git(self, repo, *args):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=repo, check=True, capture_output=True,
        )

    def setUp(self):
        super().setUp()
        origin = self.tmp / "origin"
        changelog = origin / self.PATH / "en-US" / "changelogs" / "5.txt"
        changelog.parent.mkdir(parents=True)
        changelog.write_text("from tag\n")
        self.git(origin, "init", "-q")
        self.git(origin, "add", ".")
        self.git(origin, "commit", "-qm", "release")
        self.git(origin, "tag", "v5")
        changelog.write_text("from default branch\n")
        self.git(origin, "commit", "-qam", "later")
        self.clone = self.tmp / "clone"
        self.git(self.tmp, "clone", "-q", "--depth", "1", origin.as_uri(), str(self.clone))
        self.dest = self.tmp / "dest"

    def overlay(self, code):
        with quiet(), contextlib.redirect_stderr(io.StringIO()) as err:
            build.overlay_changelog(self.clone, "v5", self.PATH, self.dest, code)
        return err.getvalue()

    def test_tag_changelog_wins(self):
        target = self.dest / "en-US" / "changelogs" / "5.txt"
        target.parent.mkdir(parents=True)
        target.write_text("from default branch\n")
        self.overlay(5)
        self.assertEqual(target.read_text(), "from tag\n")

    def test_missing_changelog_only_warns(self):
        self.assertIn("Warning: no changelog 6.txt for v5", self.overlay(6))


class CheckIndexTest(unittest.TestCase):
    APKS = [{"tag": "v2", "file": "a.apk", "sha256": "abc"}]

    def index(self, sha256="abc", **overrides):
        metadata = {
            "icon": {"en-US": {}}, "name": {"en-US": "n"}, "summary": {"en-US": "s"},
            "description": {"en-US": "d"}, "screenshots": {"phone": {"en-US": [{}]}},
            **overrides,
        }
        versions = {sha256: {"file": {"name": "/a.apk", "sha256": sha256}}}
        return {"packages": {APP: {"metadata": metadata, "versions": versions}}}

    def test_complete_entry(self):
        with quiet():
            build.check_index(self.index(), APP, "v2", self.APKS)

    def test_failures(self):
        cases = [
            (self.index(sha256="def"), "v2", "sha256"),
            (self.index(), "v3", "no usable APK"),
            (self.index(summary=None), "v2", "lacks summary"),
            (self.index(screenshots={}), "v2", "phone screenshots"),
            ({"packages": {}}, "v2", "missing from index"),
        ]
        for index, tag, message in cases:
            with self.subTest(message), self.assertRaisesRegex(RuntimeError, message):
                build.check_index(index, APP, tag, self.APKS)


if __name__ == "__main__":
    unittest.main()
