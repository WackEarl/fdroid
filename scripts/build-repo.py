#!/usr/bin/env python3
"""Download release APKs and fastlane metadata, then build the signed F-Droid repo."""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path


def run(cmd: list[str], cwd: Path | None = None) -> str:
    print(f"+ {' '.join(cmd)}", flush=True)
    result = subprocess.run(cmd, cwd=cwd, check=True, text=True, capture_output=True)
    if result.stdout:
        print(result.stdout.rstrip(), flush=True)
    if result.stderr:
        print(result.stderr.rstrip(), file=sys.stderr, flush=True)
    return result.stdout


def fetch_fastlane(repo: str, fastlane_path: str, dest: Path, scratch: Path) -> Path:
    clone_dir = scratch / repo.replace("/", "__")
    if clone_dir.exists():
        shutil.rmtree(clone_dir)
    run([
        "git", "clone", "--depth", "1", "--filter=blob:none", "--sparse",
        f"https://github.com/{repo}.git", str(clone_dir),
    ])
    run(["git", "sparse-checkout", "set", fastlane_path], cwd=clone_dir)
    src = clone_dir / fastlane_path
    if src.is_dir():
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(src, dest)
        print(f"Copied fastlane metadata from {repo}/{fastlane_path} -> {dest}", flush=True)
    else:
        print(f"Warning: {fastlane_path} not found in {repo}", file=sys.stderr, flush=True)
    return clone_dir


def overlay_changelog(clone_dir: Path, tag: str, fastlane_path: str, dest: Path, code: int) -> None:
    """Copy <locale>/changelogs/<code>.txt from the release tag over the default branch copy."""
    run(["git", "fetch", "--depth", "1", "origin", f"refs/tags/{tag}"], cwd=clone_dir)
    prefix = fastlane_path.strip("/") + "/"
    # Not run(): the listing of every fastlane file would flood the log.
    listing = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", "FETCH_HEAD", "--", prefix],
        cwd=clone_dir, check=True, text=True, capture_output=True,
    ).stdout
    for name in listing.splitlines():
        parts = name[len(prefix):].split("/")
        if len(parts) != 3 or parts[1:] != ["changelogs", f"{code}.txt"]:
            continue
        content = subprocess.run(
            ["git", "show", f"FETCH_HEAD:{name}"], cwd=clone_dir, check=True, capture_output=True,
        ).stdout
        target = dest.joinpath(*parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    if not any(dest.glob(f"*/changelogs/{code}.txt")):
        print(f"Warning: no changelog {code}.txt for {tag}", file=sys.stderr, flush=True)


def read_apk_id(python_bin: str, apk: Path) -> tuple[str, int, str]:
    code = (
        "import json, sys; from fdroidserver import common; "
        "print(json.dumps(common.get_apk_id(sys.argv[1])))"
    )
    package, version_code, version_name = json.loads(
        run([python_bin, "-c", code, str(apk)]).strip().splitlines()[-1]
    )
    return package, int(version_code), version_name


def download_apks(
    gh_repo: str, pattern: str, releases: list[dict], app_id: str,
    repo_dir: Path, scratch: Path, python_bin: str,
) -> list[dict]:
    """Download the release APKs into repo_dir, dated with the release's publication time."""
    apks = []
    for index, rel in enumerate(releases):
        download_dir = scratch / f"{app_id}-{index}"
        download_dir.mkdir(parents=True)
        run([
            "gh", "release", "download", rel["tagName"],
            "--repo", gh_repo,
            "--pattern", pattern,
            "--dir", str(download_dir),
        ])
        published = datetime.fromisoformat(rel["publishedAt"].replace("Z", "+00:00")).timestamp()
        for apk in sorted(download_dir.iterdir()):
            target = repo_dir / apk.name
            if target.exists():
                continue
            package, version_code, version_name = read_apk_id(python_bin, apk)
            if package != app_id:
                print(f"Removing {apk.name}: package ID {package} is not {app_id}", flush=True)
                apk.unlink()
                continue
            shutil.move(apk, target)
            os.utime(target, (published, published))
            apks.append({
                "tag": rel["tagName"],
                "file": target.name,
                "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                "versionCode": version_code,
                "versionName": version_name,
            })
    return apks


def newest_prerelease(releases: list[dict], finals: list[dict]) -> dict | None:
    """Return the newest release candidate if it is newer than every stable release."""
    candidates = [rel for rel in releases if rel["isPrerelease"]]
    if not candidates:
        return None
    newest = max(candidates, key=lambda rel: rel["publishedAt"])
    if newest["publishedAt"] <= max(rel["publishedAt"] for rel in finals):
        return None
    return newest


def download_prerelease(
    gh_repo: str, pattern: str, release: dict, stable_apks: list[dict], app_id: str,
    repo_dir: Path, scratch: Path, python_bin: str,
) -> list[dict]:
    """Download the release candidate's APKs; their versionCode must exceed the stable ones."""
    tag = release["tagName"]
    try:
        apks = download_apks(
            gh_repo, pattern, [release], app_id, repo_dir, scratch / "prerelease", python_bin,
        )
    except subprocess.CalledProcessError as error:
        raise RuntimeError(
            f"{app_id}: cannot download release candidate {tag}: {(error.stderr or '').strip()}"
        ) from error
    if not apks:
        raise RuntimeError(f"{app_id}: release candidate {tag} has no usable APK")
    stable = max(apk["versionCode"] for apk in stable_apks)
    for apk in apks:
        if apk["versionCode"] <= stable:
            raise RuntimeError(
                f"{app_id}: release candidate {tag} has versionCode {apk['versionCode']}, "
                f"not higher than {stable} of the stable releases, so it would not be marked Beta"
            )
        apk["prerelease"] = True
    return apks


def add_builds(metadata_file: Path, apks: list[dict]) -> None:
    """Add Builds and CurrentVersion(Code), which fdroidserver needs to assign changelogs."""
    versions = {}
    for apk in apks:
        versions.setdefault(apk["versionCode"], apk["versionName"])
    lines = ["Builds:"]
    for code in sorted(versions):
        lines += [f"  - versionName: {yaml_quote(versions[code])}", f"    versionCode: {code}"]
    # A release candidate above CurrentVersionCode is published in the Beta channel.
    newest = max(apk["versionCode"] for apk in apks if not apk.get("prerelease"))
    lines += [f"CurrentVersion: {yaml_quote(versions[newest])}", f"CurrentVersionCode: {newest}"]
    text = metadata_file.read_text(encoding="utf-8").rstrip()
    metadata_file.write_text(text + "\n\n" + "\n".join(lines) + "\n", encoding="utf-8")


def check_channels(package: dict, app_id: str, apks: list[dict], index_v1: dict) -> None:
    """Fail unless only the release candidate is Beta and a stable release is suggested."""
    candidates = {"/" + apk["file"]: apk for apk in apks if apk.get("prerelease")}
    versions = {v["file"]["name"]: v for v in package.get("versions", {}).values()}
    for name, apk in candidates.items():
        version = versions.get(name)
        if version is None or version["file"].get("sha256") != apk["sha256"]:
            raise RuntimeError(
                f"{app_id}: release candidate {apk['file']} is missing from the index "
                "or its sha256 differs"
            )
        if version.get("releaseChannels") != ["Beta"]:
            raise RuntimeError(f"{app_id}: release candidate {apk['file']} is not marked Beta")
    for name, version in versions.items():
        if name not in candidates and "releaseChannels" in version:
            raise RuntimeError(f"{app_id}: stable release {name[1:]} has a release channel")
    stable = max(apk["versionCode"] for apk in apks if not apk.get("prerelease"))
    suggested = [
        app.get("suggestedVersionCode") for app in index_v1.get("apps", [])
        if app.get("packageName") == app_id
    ]
    if suggested != [str(stable)]:
        raise RuntimeError(f"{app_id}: suggestedVersionCode is {suggested}, expected {stable}")


def check_index(
    index: dict, app_id: str, tag: str, apks: list[dict], index_v1: dict | None = None,
) -> None:
    """Fail unless the index lists the newest release APK and a complete store entry."""
    package = index.get("packages", {}).get(app_id)
    if package is None:
        raise RuntimeError(f"Expected package {app_id} missing from index-v2.json")
    newest = [apk for apk in apks if apk["tag"] == tag]
    if not newest:
        raise RuntimeError(f"{app_id}: newest release {tag} has no usable APK")
    files = {v["file"]["name"]: v["file"].get("sha256") for v in package.get("versions", {}).values()}
    for apk in newest:
        if files.get("/" + apk["file"]) != apk["sha256"]:
            raise RuntimeError(
                f"{app_id}: {apk['file']} of newest release {tag} is missing from the index "
                "or its sha256 differs"
            )
    meta = package.get("metadata", {})
    missing = [key for key in ("icon", "name", "summary", "description") if not meta.get(key)]
    if not meta.get("screenshots", {}).get("phone"):
        missing.append("phone screenshots")
    if missing:
        raise RuntimeError(f"{app_id}: index entry lacks {', '.join(missing)}")
    if any(apk.get("prerelease") for apk in apks):
        check_channels(package, app_id, apks, index_v1 or {})
    print(f"Verified {app_id}: {len(files)} version(s), newest release {tag}", flush=True)


def yaml_quote(value: str) -> str:
    return json.dumps(value)


def main() -> None:
    root = Path.cwd()
    work_dir = Path(os.environ.get("FDROID_WORK_DIR", "/tmp/fdroid-build")).resolve()
    site_dir = Path(os.environ.get("FDROID_SITE_DIR", "/tmp/fdroid-site")).resolve()
    keystore_path = os.environ["FDROID_KEYSTORE_PATH"]
    key_alias = os.environ["FDROID_KEY_ALIAS"]
    keystore_pass = os.environ["FDROID_KEYSTORE_PASS"]
    key_pass = os.environ.get("FDROID_KEY_PASS", keystore_pass)

    for d in (work_dir, site_dir):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)

    repo_dir = work_dir / "repo"
    meta_dir = work_dir / "metadata"
    scratch_dir = work_dir / "_scratch"
    repo_dir.mkdir()
    shutil.copytree(root / "metadata", meta_dir)
    scratch_dir.mkdir()

    # Build temporary config.yml with signing credentials (chmod 600)
    base_cfg = (root / "config.yml").read_text(encoding="utf-8").rstrip() + "\n"
    signing_cfg = (
        f"keystore: {yaml_quote(keystore_path)}\n"
        f"repo_keyalias: {yaml_quote(key_alias)}\n"
        f"keystorepass: {yaml_quote(keystore_pass)}\n"
        f"keypass: {yaml_quote(key_pass)}\n"
    )
    cfg_file = work_dir / "config.yml"
    cfg_file.write_text(base_cfg + signing_cfg, encoding="utf-8")
    os.chmod(cfg_file, stat.S_IRUSR | stat.S_IWUSR)

    shutil.copy2(root / "assets" / "icon.png", work_dir / "icon.png")

    fdroid_bin = shutil.which("fdroid")
    python_bin = str(Path(fdroid_bin).parent / "python3") if fdroid_bin else sys.executable

    newest_releases = {}
    apps = json.loads((root / "apps.json").read_text(encoding="utf-8"))
    for app in apps:
        app_id = app["id"]
        gh_repo = app["repo"]
        pattern = app["asset_pattern"]
        max_releases = int(app.get("max_releases", 5))
        fastlane_path = app.get("fastlane_path")

        out = run([
            "gh", "release", "list",
            "--repo", gh_repo,
            "--exclude-drafts",
            "--exclude-pre-releases",
            "--limit", str(max_releases),
            "--json", "tagName,publishedAt",
        ])
        releases = sorted(json.loads(out), key=lambda rel: rel["publishedAt"], reverse=True)
        if not releases:
            raise RuntimeError(f"No stable releases found for {gh_repo}")

        apks = download_apks(gh_repo, pattern, releases, app_id, repo_dir, scratch_dir, python_bin)
        if not apks:
            raise RuntimeError(f"No APK with package ID {app_id} found for {gh_repo}")
        if app.get("include_prerelease"):
            out = run([
                "gh", "release", "list",
                "--repo", gh_repo,
                "--exclude-drafts",
                "--limit", "20",
                "--json", "tagName,publishedAt,isPrerelease",
            ])
            candidate = newest_prerelease(json.loads(out), releases)
            if candidate:
                apks += download_prerelease(
                    gh_repo, pattern, candidate, apks, app_id, repo_dir, scratch_dir, python_bin,
                )
        newest_releases[app_id] = (releases[0]["tagName"], apks)
        add_builds(meta_dir / f"{app_id}.yml", apks)

        if fastlane_path:
            dest = meta_dir / app_id
            clone_dir = fetch_fastlane(gh_repo, fastlane_path, dest, scratch_dir)
            for apk in apks:
                overlay_changelog(clone_dir, apk["tag"], fastlane_path, dest, apk["versionCode"])

    shutil.rmtree(scratch_dir, ignore_errors=True)

    # Generate signed F-Droid index (v1 + v2)
    run([
        python_bin, str(root / "scripts" / "fdroid_update_v3.py"),
        "update", "--pretty", "--use-date-from-apk",
    ], cwd=work_dir)

    # Verify index-v2.json contains every app with its newest release
    index_v2_path = repo_dir / "index-v2.json"
    entry_jar_path = repo_dir / "entry.jar"
    if not index_v2_path.is_file() or not entry_jar_path.is_file():
        raise RuntimeError("fdroid update did not produce index-v2.json and entry.jar")

    index_v2 = json.loads(index_v2_path.read_text(encoding="utf-8"))
    index_v1 = json.loads((repo_dir / "index-v1.json").read_text(encoding="utf-8"))
    for app_id, (tag, apks) in newest_releases.items():
        check_index(index_v2, app_id, tag, apks, index_v1)

    # Assemble static site for GitHub Pages
    shutil.copytree(repo_dir, site_dir / "repo")
    shutil.copy2(root / "site" / "index.html", site_dir / "index.html")
    shutil.copy2(root / "assets" / "qr.png", site_dir / "qr.png")
    (site_dir / ".nojekyll").write_text("", encoding="utf-8")

    # Remove temporary config containing secrets
    cfg_file.unlink(missing_ok=True)
    print("F-Droid site build complete.", flush=True)


if __name__ == "__main__":
    main()
