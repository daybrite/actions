// SPDX-License-Identifier: MPL-2.0
import java.io.File;
import java.io.OutputStream;
import java.security.MessageDigest;
import java.util.HexFormat;
import java.util.jar.JarFile;
import java.util.regex.Pattern;

// JAR verification checks entry digests while reading the entire entry. A bundle
// can contain a valid signature and additional unsigned files, so check each signer.
class VerifyBundle {
    private static final Pattern SIGNATURE = Pattern.compile(
        "META-INF/(MANIFEST[.]MF|[^/]+[.](SF|RSA|DSA|EC))", Pattern.CASE_INSENSITIVE);

    public static void main(String[] args) throws Exception {
        var sha = MessageDigest.getInstance("SHA-256");
        boolean manifest = false;
        try (var jar = new JarFile(new File(args[0]), true)) {
            var entries = jar.entries();
            while (entries.hasMoreElements()) {
                var entry = entries.nextElement();
                if (entry.isDirectory() || SIGNATURE.matcher(entry.getName()).matches()) continue;
                try (var stream = jar.getInputStream(entry)) {
                    stream.transferTo(OutputStream.nullOutputStream());
                }
                var signers = entry.getCodeSigners();
                if (signers == null || signers.length != 1) {
                    throw new SecurityException("Expected one signer per AAB entry");
                }
                var leaf = signers[0].getSignerCertPath().getCertificates().get(0);
                if (!HexFormat.of().formatHex(sha.digest(leaf.getEncoded())).equalsIgnoreCase(args[1])) {
                    throw new SecurityException("Unexpected AAB signing certificate");
                }
                if (entry.getName().equals("base/manifest/AndroidManifest.xml")) manifest = true;
            }
        }
        if (!manifest) throw new SecurityException("Missing signed AAB base manifest");
    }
}
