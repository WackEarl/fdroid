#!/usr/bin/env python3
"""Check whether the published F-Droid index contains each app's newest stable release
and, with include_prerelease, its newest release candidate.

Without arguments, writes needed=true|false to GITHUB_OUTPUT. With --verify, retries
and exits with an error while a newest release is missing from the published index.
"""

import fnmatch
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

VERIFY_ATTEMPTS = 10
VERIFY_DELAY_SECONDS = 30


def gh_json(*args: str):
    result = subprocess.run(["gh", *args], check=True, text=True, stdout=subprocess.PIPE)
    return json.loads(result.stdout)


def newest_prerelease(releases: list[dict], finals: list[dict]) -> dict | None:
    """Return the newest release candidate if it is newer than every stable release."""
    candidates = [rel for rel in releases if rel["isPrerelease"]]
    if not candidates:
        return None
    newest = max(candidates, key=lambda rel: rel["publishedAt"])
    if newest["publishedAt"] <= max(rel["publishedAt"] for rel in finals):
        return None
    return newest


def expected_release_apks(app: dict) -> list[tuple[str, list[str]]]:
    """Return tag and APK file names of each release the index must contain."""
    releases = gh_json(
        "release", "list", "--repo", app["repo"],
        "--exclude-drafts", "--exclude-pre-releases",
        "--limit", str(app.get("max_releases", 5)),
        "--json", "tagName,publishedAt",
    )
    if not releases:
        raise RuntimeError(f"No stable releases found for {app['repo']}")
    tags = [max(releases, key=lambda rel: rel["publishedAt"])["tagName"]]
    if app.get("include_prerelease"):
        candidate = newest_prerelease(gh_json(
            "release", "list", "--repo", app["repo"],
            "--exclude-drafts", "--limit", "20",
            "--json", "tagName,publishedAt,isPrerelease",
        ), releases)
        if candidate:
            tags.append(candidate["tagName"])
    expected = []
    for tag in tags:
        assets = gh_json("release", "view", tag, "--repo", app["repo"], "--json", "assets")["assets"]
        names = [a["name"] for a in assets if fnmatch.fnmatch(a["name"], app["asset_pattern"])]
        expected.append((tag, names))
    return expected


def published_files(index_url: str) -> dict[str, set[str]] | None:
    """Return the APK file names per package, or None if the index cannot be read."""
    # The query string avoids a stale copy from the Pages CDN.
    request = urllib.request.Request(
        f"{index_url}?t={time.time_ns()}", headers={"Cache-Control": "no-cache"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            packages = json.load(response)["packages"]
        return {
            app_id: {v["file"]["name"].lstrip("/") for v in package["versions"].values()}
            for app_id, package in packages.items()
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"Cannot read {index_url}: {error}", file=sys.stderr, flush=True)
        return None


def missing_releases(apps: list[dict], index_url: str, require_apk: bool = False) -> list[str]:
    published = published_files(index_url)
    if published is None:
        return ["published index"]
    missing = []
    for app in apps:
        for tag, names in expected_release_apks(app):
            if not names:
                print(f"Warning: {app['repo']} {tag} has no matching APK", file=sys.stderr, flush=True)
                if require_apk:
                    missing.append(f"{app['id']} {tag}")
                continue
            for name in names:
                if name not in published.get(app["id"], set()):
                    missing.append(f"{app['id']} {name}")
    return missing


def read_repo_url(config: Path) -> str:
    match = re.search(r"^repo_url:\s*(\S+)", config.read_text(encoding="utf-8"), re.MULTILINE)
    if not match:
        raise RuntimeError(f"repo_url missing in {config}")
    return match.group(1).rstrip("/")


def main(argv: list[str]) -> int:
    root = Path.cwd()
    apps = json.loads((root / "apps.json").read_text(encoding="utf-8"))
    index_url = read_repo_url(root / "config.yml") + "/index-v2.json"

    if "--verify" in argv:
        for attempt in range(1, VERIFY_ATTEMPTS + 1):
            missing = missing_releases(apps, index_url, require_apk=True)
            if not missing:
                print("Published index contains every newest release.", flush=True)
                return 0
            print(f"Attempt {attempt}/{VERIFY_ATTEMPTS}, missing: {', '.join(missing)}", flush=True)
            if attempt < VERIFY_ATTEMPTS:
                time.sleep(VERIFY_DELAY_SECONDS)
        print(f"Error: published index lacks {', '.join(missing)}", file=sys.stderr)
        return 1

    missing = missing_releases(apps, index_url)
    needed = "true" if missing else "false"
    print(f"needed={needed} {', '.join(missing)}".rstrip(), flush=True)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            output.write(f"needed={needed}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
