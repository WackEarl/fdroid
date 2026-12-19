#!/usr/bin/env python3
"""Download release APKs and fastlane metadata, then build the signed F-Droid repo."""

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path


def run(cmd: list[str], cwd: Path | None = None) -> str:
    print(f"+ {' '.join(cmd)}", flush=True)
    result = subprocess.run(cmd, cwd=cwd, check=True, text=True, capture_output=True)
    if result.stdout:
        print(result.stdout.rstrip(), flush=True)
    if result.stderr:
        print(result.stderr.rstrip(), file=sys.stderr, flush=True)
    return result.stdout


def fetch_fastlane(repo: str, fastlane_path: str, dest: Path, scratch: Path) -> None:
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
            "--json", "tagName",
        ])
        releases = json.loads(out)
        if not releases:
            raise RuntimeError(f"No stable releases found for {gh_repo}")

        for rel in releases:
            tag = rel["tagName"]
            run([
                "gh", "release", "download", tag,
                "--repo", gh_repo,
                "--pattern", pattern,
                "--dir", str(repo_dir),
                "--skip-existing",
            ])

        if fastlane_path:
            fetch_fastlane(gh_repo, fastlane_path, meta_dir / app_id, scratch_dir)

    shutil.rmtree(scratch_dir, ignore_errors=True)

    # Generate signed F-Droid index (v1 + v2)
    fdroid_python = shutil.which("fdroid")
    python_bin = str(Path(fdroid_python).parent / "python3") if fdroid_python else sys.executable
    run([python_bin, str(root / "scripts" / "fdroid_update_v3.py"), "update", "--pretty"], cwd=work_dir)

    # Verify index-v2.json contains all configured apps
    index_v2_path = repo_dir / "index-v2.json"
    entry_jar_path = repo_dir / "entry.jar"
    if not index_v2_path.is_file() or not entry_jar_path.is_file():
        raise RuntimeError("fdroid update did not produce index-v2.json and entry.jar")

    index_v2 = json.loads(index_v2_path.read_text(encoding="utf-8"))
    packages = index_v2.get("packages", {})
    for app in apps:
        if app["id"] not in packages:
            raise RuntimeError(f"Expected package {app['id']} missing from index-v2.json")
        versions = packages[app["id"]].get("versions", {})
        print(f"Verified {app['id']}: {len(versions)} version(s) in index-v2.json", flush=True)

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
