"""Exercise the opt-in release certificate gate without any production secrets."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

import yaml

ROOT = Path(__file__).resolve().parents[1] / ".github"
JOBS = yaml.safe_load((ROOT / "workflows/dayapp.yml").read_text())["jobs"]
ACTION = ROOT / "actions/verify-android"
VERIFY = yaml.safe_load((ACTION / "action.yml").read_text())["runs"]["steps"][0]["run"]


class AndroidSignatureTests(unittest.TestCase):
    def test_release_requires_signing_before_upload(self):
        guard = next(s for s in JOBS["preflight"]["steps"] if s.get("name") == "Require Android release signing")
        self.assertIn("inputs.android-certificate-sha256 != ''", guard["if"])
        self.assertIn("steps.plan.outputs.release == 'true'", guard["if"])
        for pin, targets, success in [("ab" * 32, "android-material", True),
                                      ("ab" * 32, "ios-uikit", False), ("oops", "android-material", False)]:
            result = subprocess.run(["bash", "-c", guard["run"]], capture_output=True,
                                    env=dict(os.environ, EXPECTED=pin, SIGN_TARGETS=targets))
            self.assertEqual(result.returncode == 0, success)
        steps = JOBS["sign"]["steps"]
        verify = next(s for s in steps if s.get("name") == "Verify Android release signatures")
        self.assertEqual(verify["uses"], "daybrite/actions/.github/actions/verify-android@v1")
        self.assertIn("matrix.target == 'android-material'", verify["if"])
        self.assertIn("inputs.android-certificate-sha256 != ''", verify["if"])
        self.assertEqual(verify["with"]["certificate-sha256"], "${{ inputs.android-certificate-sha256 }}")
        names = [s.get("name") for s in steps]
        self.assertLess(names.index("Sign the package"), steps.index(verify))
        self.assertLess(steps.index(verify), names.index("Upload the signed package"))
        self.assertIn("needs.sign.result != 'success'", JOBS["release"]["steps"][0]["if"])

    def test_require_both_packages_and_exact_signers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # A synthetic JAR-signed bundle and a stub for the Android SDK's report.
            def tool(*args):
                return subprocess.run(args, cwd=root, check=True, capture_output=True).stdout

            key = ["-keystore", "test.jks", "-storepass", "fixture", "-alias", "test"]
            tool("keytool", "-genkeypair", *key, "-keyalg", "RSA", "-dname", "CN=Test")
            pin = hashlib.sha256(tool("keytool", "-exportcert", *key)).hexdigest()
            bundle = root / "test.aab"
            with zipfile.ZipFile(bundle, "w") as z:
                z.writestr("base/manifest/AndroidManifest.xml", "fixture")
            tool("jarsigner", *key[:-2], bundle.name, "test")
            signer = root / "build-tools/36/apksigner"
            signer.parent.mkdir(parents=True)
            signer.write_text('#!/bin/sh\ncat "$3"\nexit "$STATUS"\n')
            signer.chmod(0o755)

            def verify(success=False, status=0):
                result = subprocess.run(["bash", "-c", VERIFY], capture_output=True, text=True,
                                        env=dict(os.environ, DIST=directory, ANDROID_HOME=directory,
                                                 GITHUB_ACTION_PATH=str(ACTION), EXPECTED=pin, STATUS=str(status)))
                self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)

            verify()  # missing APK
            apk = root / "test-unsigned.apk"
            line = f"Signer #1 certificate SHA-256 digest: {pin}\n"
            apk.write_text(line + line.replace("#1", "#2"))
            verify()  # multiple signers
            apk.write_text(line.replace(pin, "0" * 64))
            verify()  # wrong signer
            apk.write_text(line)
            verify(status=1)  # invalid signature, even if the certificate matches
            (root / "test-unsigned.apk.buildinfo.json").write_text("{}")
            verify(success=True)
            self.assertTrue((root / "test.apk.buildinfo.json").is_file())
            with zipfile.ZipFile(bundle, "a") as z:
                z.writestr("base/assets/unsigned.txt", "unsigned")
            verify()  # a valid signature on only part of the bundle
