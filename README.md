# WackEarl F-Droid

Official F-Droid repository for WackEarl Android apps.

## Add to F-Droid

Scan this QR code in [F-Droid](https://f-droid.org/), [Neo Store](https://github.com/NeoApplications/Neo-Store), or [Droid-ify](https://github.com/Droid-ify/client), or add the repository manually:

<p>
  <img src="assets/qr.png" alt="F-Droid repository QR code" width="220">
</p>

- **Repository URL:** `https://wackearl.github.io/fdroid/repo`
- **Fingerprint (SHA-256):**
  `57C8 423A 7E74 6B05 D7CC 904E 7556 2EE2 694E 589F 7BB8 DD32 83FA 6EE0 F5AA D548`

You can also open the [repository landing page](https://wackearl.github.io/fdroid/) on your Android device for a one-tap `fdroidrepos://` link.

## Apps

| App | Package ID | Source |
| --- | --- | --- |
| MF Explorer | `com.wackearl.mfexplorer` | [WackEarl/MF-Explorer](https://github.com/WackEarl/MF-Explorer) |

## Beta versions

The newest release candidate of an app with `include_prerelease` in `apps.json` is included as a Beta version. Your client offers it only if you enable beta / unstable updates; everyone else keeps getting the latest stable release. It disappears with the first rebuild after a newer stable release.

## How it works

A GitHub Actions workflow downloads the latest stable release APKs, the newest release candidate and Fastlane metadata for each app in `apps.json`, builds and signs the F-Droid index (`index-v2.json` / `entry.jar` and `index-v1.jar`) with `fdroidserver`, and deploys the result to GitHub Pages. APKs and generated index files are not committed to Git.

The workflow checks every hour whether the published index lacks a newest stable release or release candidate and only then rebuilds; one rebuild also runs daily. It takes changelogs from the release tag and the release date from GitHub. To publish a release immediately:

```sh
gh workflow run publish.yml -R WackEarl/fdroid
```
