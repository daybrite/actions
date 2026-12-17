"""Exercise the opt-in release certificate gate without any production secrets."""
import hashlib
import os
from pathlib import Path
import shutil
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

    def test_build_tools_36(self):
        self.check_signatures("36.0.0")

    def test_build_tools_37(self):
        self.check_signatures("37.0.0")

    def check_signatures(self, version):
        home = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
        if not home:
            if os.environ.get("GITHUB_ACTIONS"):
                self.fail("Android SDK location is unset")
            self.skipTest("Set ANDROID_HOME to run Android signing tests")
        sdk = Path(home).resolve()
        aapt = sdk / "build-tools/36.0.0/aapt2"
        platform = sdk / "platforms/android-36/android.jar"
        jar = sdk / "build-tools" / version / "lib/apksigner.jar"
        required = {aapt: "build-tools;36.0.0", platform: "platforms;android-36",
                    jar: f"build-tools;{version}"}

        # Hosted runners normally have all three files, even when sdkmanager is
        # absent from PATH. Only the validation workflow opts in to downloads.
        missing = sorted({package for path, package in required.items() if not path.is_file()})
        if missing and os.environ.get("INSTALL_MISSING_ANDROID_TEST_TOOLS") == "1":
            manager = sdk / "cmdline-tools/latest/bin/sdkmanager"
            if not os.access(manager, os.X_OK):
                manager = shutil.which("sdkmanager")
            if not manager:
                self.fail(f"Missing {missing} and no sdkmanager in {sdk}/cmdline-tools/latest/bin or PATH")
            subprocess.run([manager, f"--sdk_root={sdk}", *missing], check=True)
        for path in required:
            if not path.is_file():
                if os.environ.get("GITHUB_ACTIONS"):
                    self.fail(f"Missing required Android SDK file {path}")
                self.skipTest(f"Missing Android SDK file {path}")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def tool(*args):
                return subprocess.run(args, cwd=root, check=True, stdout=subprocess.PIPE).stdout

            # A real binary Android manifest lets ApkVerifier infer the supported SDK range.
            (root / "AndroidManifest.xml").write_text(
                '<manifest xmlns:android="http://schemas.android.com/apk/res/android" '
                'package="dev.daybrite.fixture" android:versionCode="1">'
                '<uses-sdk android:minSdkVersion="26" android:targetSdkVersion="36"/>'
                '<application/></manifest>')
            tool(aapt, "link", "-I", platform, "--manifest", "AndroidManifest.xml", "-o", "unsigned.apk")
            with zipfile.ZipFile(root / "unsigned.apk", "a") as z:
                z.writestr("assets/fixture.txt", b"original fixture payload")
            key = ["-keystore", "test.p12", "-storepass", "fixture"]
            for alias in ("test", "other"):
                tool("keytool", "-genkeypair", *key, "-alias", alias, "-keyalg", "RSA",
                     "-dname", f"CN={alias}")
            pin = hashlib.sha256(tool("keytool", "-exportcert", *key, "-alias", "test")).hexdigest()
            with zipfile.ZipFile(root / "signed.aab", "w") as z:
                z.writestr("base/manifest/AndroidManifest.xml", "fixture")
            tool("jarsigner", *key, "signed.aab", "test")

            # Expose exactly one real SDK verifier to the composite action.
            link = root / "build-tools" / version / "lib/apksigner.jar"
            link.parent.mkdir(parents=True)
            link.symlink_to(jar)
            dist = root / "dist"
            dist.mkdir()
            apk = dist / "test-unsigned.apk"
            bundle = dist / "test.aab"
            bundle.write_bytes((root / "signed.aab").read_bytes())

            def verify(error=None, expected=pin):
                result = subprocess.run(["bash", "-c", VERIFY], capture_output=True, text=True,
                                        env=dict(os.environ, DIST=str(dist), ANDROID_HOME=str(root),
                                                 GITHUB_ACTION_PATH=str(ACTION), EXPECTED=expected))
                output = result.stdout + result.stderr
                if error:
                    self.assertNotEqual(result.returncode, 0, output)
                    self.assertIn(error, output)
                else:
                    self.assertEqual(result.returncode, 0, output)

            verify("Expected exactly one APK")
            apk.write_bytes((root / "unsigned.apk").read_bytes())
            verify("APK signature verification failed")
            signer = ["--ks", "test.p12", "--ks-pass", "pass:fixture", "--ks-key-alias"]
            sign = ["java", "-jar", jar, "sign", "--v4-signing-enabled", "false", "--out", apk]
            tool(*sign, "--v3-signing-enabled", "false", *signer, "test",
                 "--next-signer", *signer, "other", "unsigned.apk")
            verify("Expected one APK signer, found 2")
            tool(*sign, *signer, "test", "unsigned.apk")
            verify("Unexpected APK signing certificate", expected="0" * 64)
            # Keep the signing block intact but change the content it authenticates.
            signed = apk.read_bytes()
            self.assertEqual(signed.count(b"original fixture payload"), 1)
            apk.write_bytes(signed.replace(b"original fixture payload", b"modified fixture payload"))
            verify("APK signature verification failed")
            apk.write_bytes(signed)
            with zipfile.ZipFile(bundle, "a") as z:
                z.writestr("base/assets/unsigned.txt", "unsigned")
            verify("Expected one signer per AAB entry")
            self.assertTrue(apk.is_file())
            bundle.write_bytes((root / "signed.aab").read_bytes())
            (dist / "test-unsigned.apk.buildinfo.json").write_text("{}")
            verify(expected=pin.upper())
            self.assertTrue((dist / "test.apk").is_file())
            self.assertTrue((dist / "test.apk.buildinfo.json").is_file())
