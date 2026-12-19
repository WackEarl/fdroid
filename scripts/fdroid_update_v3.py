#!/usr/bin/env python3
"""Run fdroid update with support for apksigner-verified APK v3 key rotation.

Upstream fdroidserver rejects APKs whose v1/v2 and v3 certificates differ,
even when APK Signature Scheme v3 key rotation is used with a valid signing
lineage. This wrapper delegates to fdroidserver's normal check first and only
falls back to the v3 signer certificate when `apksigner verify` confirms the
full signature and rotation lineage.
"""

import logging
import subprocess
import sys

from fdroidserver import common
from fdroidserver.__main__ import main as fdroid_main

_orig_get_first_signer_certificate = common.get_first_signer_certificate


def _get_first_signer_certificate_with_v3_rotation(apkpath: str):
    cert = _orig_get_first_signer_certificate(apkpath)
    if cert is not None:
        return cert

    apksigner = common.find_sdk_tools_cmd("apksigner")
    if not apksigner:
        return None
    verify = subprocess.run(
        [apksigner, "verify", apkpath],
        capture_output=True,
        text=True,
    )
    if verify.returncode != 0:
        logging.error("apksigner verify failed for %s: %s", apkpath, verify.stderr.strip())
        return None

    apkobject = common.get_androguard_APK(apkpath)
    certs_v3 = apkobject.get_certificates_der_v3()
    if certs_v3:
        logging.info("Accepted apksigner-verified v3 key-rotated APK: %s", apkpath)
        return certs_v3[0]
    return None


common.get_first_signer_certificate = _get_first_signer_certificate_with_v3_rotation


if __name__ == "__main__":
    sys.argv = ["fdroid", *sys.argv[1:]]
    fdroid_main()
