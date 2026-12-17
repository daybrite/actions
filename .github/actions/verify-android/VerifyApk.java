// SPDX-License-Identifier: MPL-2.0
import com.android.apksig.ApkVerifier;
import java.io.File;
import java.security.MessageDigest;
import java.util.HexFormat;

// Build Tools 37 changed the human-readable signer labels. Use the verified
// signer certificates from the SDK directly, independent of its CLI output.
class VerifyApk {
    public static void main(String[] args) throws Exception {
        var result = new ApkVerifier.Builder(new File(args[0])).build().verify();
        if (!result.isVerified()) {
            throw new SecurityException("APK signature verification failed");
        }
        var signers = result.getSignerCertificates();
        if (signers.size() != 1) {
            throw new SecurityException("Expected one APK signer, found " + signers.size());
        }
        var sha = MessageDigest.getInstance("SHA-256");
        var actual = HexFormat.of().formatHex(sha.digest(signers.get(0).getEncoded()));
        if (!actual.equalsIgnoreCase(args[1])) {
            throw new SecurityException("Unexpected APK signing certificate SHA-256 " + actual);
        }
    }
}
