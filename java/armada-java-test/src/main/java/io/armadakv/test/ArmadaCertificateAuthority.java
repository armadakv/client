/*
 * Copyright Armada Contributors
 */

package io.armadakv.test;

import com.google.common.net.InetAddresses;
import org.bouncycastle.asn1.x500.X500Name;
import org.bouncycastle.asn1.x509.BasicConstraints;
import org.bouncycastle.asn1.x509.ExtendedKeyUsage;
import org.bouncycastle.asn1.x509.Extension;
import org.bouncycastle.asn1.x509.GeneralName;
import org.bouncycastle.asn1.x509.GeneralNames;
import org.bouncycastle.asn1.x509.KeyPurposeId;
import org.bouncycastle.asn1.x509.KeyUsage;
import org.bouncycastle.cert.CertIOException;
import org.bouncycastle.cert.X509v3CertificateBuilder;
import org.bouncycastle.cert.jcajce.JcaX509CertificateConverter;
import org.bouncycastle.cert.jcajce.JcaX509ExtensionUtils;
import org.bouncycastle.cert.jcajce.JcaX509v3CertificateBuilder;
import org.bouncycastle.openssl.jcajce.JcaPEMWriter;
import org.bouncycastle.operator.OperatorCreationException;
import org.bouncycastle.operator.jcajce.JcaContentSignerBuilder;

import java.io.IOException;
import java.io.StringWriter;
import java.io.UncheckedIOException;
import java.math.BigInteger;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.GeneralSecurityException;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.PrivateKey;
import java.security.SecureRandom;
import java.security.cert.X509Certificate;
import java.security.spec.ECGenParameterSpec;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Base64;
import java.util.Collection;
import java.util.Date;
import java.util.LinkedHashSet;
import java.util.List;

/**
 * A throwaway certificate authority for running Armada with TLS in tests.
 *
 * <p>It generates a self-signed CA on creation and issues server certificates signed by it. Clients trust the
 * server by trusting {@link #certificate()} (or the PEM file at {@link #certificatePath()}).
 */
public final class ArmadaCertificateAuthority {
    private static final Duration VALIDITY = Duration.ofDays(1);
    private static final String SIGNATURE_ALGORITHM = "SHA256withECDSA";

    private final KeyPair keyPair;
    private final X509Certificate certificate;
    private final Path certificatePath;

    private ArmadaCertificateAuthority(KeyPair keyPair, X509Certificate certificate, Path certificatePath) {
        this.keyPair = keyPair;
        this.certificate = certificate;
        this.certificatePath = certificatePath;
    }

    /**
     * Generates a new self-signed CA and writes its certificate to a temporary PEM file.
     *
     * @return the certificate authority
     */
    public static ArmadaCertificateAuthority generate() {
        try {
            KeyPair keyPair = newKeyPair();
            X500Name subject = new X500Name("CN=Armada Test CA");
            Instant now = Instant.now();
            JcaX509ExtensionUtils extensions = new JcaX509ExtensionUtils();
            X509v3CertificateBuilder builder = new JcaX509v3CertificateBuilder(
                    subject, serial(), notBefore(now), notAfter(now), subject, keyPair.getPublic())
                    .addExtension(Extension.basicConstraints, true, new BasicConstraints(true))
                    .addExtension(Extension.keyUsage, true, new KeyUsage(KeyUsage.keyCertSign | KeyUsage.cRLSign))
                    .addExtension(Extension.subjectKeyIdentifier, false, extensions.createSubjectKeyIdentifier(keyPair.getPublic()));
            X509Certificate certificate = sign(builder, keyPair.getPrivate());

            Path path = Files.createTempFile("armada-test-ca-", ".pem");
            path.toFile().deleteOnExit();
            Files.writeString(path, toPem(certificate), StandardCharsets.US_ASCII);
            return new ArmadaCertificateAuthority(keyPair, certificate, path);
        } catch (IOException e) {
            throw new UncheckedIOException("cannot write the test CA certificate", e);
        } catch (GeneralSecurityException | OperatorCreationException e) {
            throw new IllegalStateException("cannot generate the test CA", e);
        }
    }

    /**
     * @return the CA certificate clients should trust
     */
    public X509Certificate certificate() {
        return certificate;
    }

    /**
     * @return a PEM file holding the CA certificate
     */
    public Path certificatePath() {
        return certificatePath;
    }

    /**
     * Issues a server certificate signed by this CA. Each name becomes a subject alternative name, as an IP
     * address SAN when it is an IP literal and as a DNS SAN otherwise.
     *
     * @param commonName the subject common name
     * @param names      the host names and IP addresses the certificate is valid for
     * @return the certificate and its private key in PEM format
     */
    public ServerCertificate issueServerCertificate(String commonName, Collection<String> names) {
        try {
            KeyPair serverKeyPair = newKeyPair();
            Instant now = Instant.now();
            List<GeneralName> sans = new ArrayList<>();
            for (String name : new LinkedHashSet<>(names)) {
                sans.add(InetAddresses.isInetAddress(name)
                        ? new GeneralName(GeneralName.iPAddress, name)
                        : new GeneralName(GeneralName.dNSName, name));
            }
            JcaX509ExtensionUtils extensions = new JcaX509ExtensionUtils();
            X509v3CertificateBuilder builder = new JcaX509v3CertificateBuilder(
                    certificate, serial(), notBefore(now), notAfter(now), new X500Name("CN=" + commonName), serverKeyPair.getPublic())
                    .addExtension(Extension.basicConstraints, true, new BasicConstraints(false))
                    .addExtension(Extension.keyUsage, true, new KeyUsage(KeyUsage.digitalSignature))
                    .addExtension(Extension.extendedKeyUsage, false, new ExtendedKeyUsage(KeyPurposeId.id_kp_serverAuth))
                    .addExtension(Extension.subjectAlternativeName, false, new GeneralNames(sans.toArray(new GeneralName[0])))
                    .addExtension(Extension.authorityKeyIdentifier, false, extensions.createAuthorityKeyIdentifier(certificate));
            X509Certificate serverCertificate = sign(builder, keyPair.getPrivate());
            return new ServerCertificate(toPem(serverCertificate), toPkcs8Pem(serverKeyPair.getPrivate()));
        } catch (CertIOException e) {
            throw new UncheckedIOException("cannot encode the server certificate", e);
        } catch (GeneralSecurityException | OperatorCreationException e) {
            throw new IllegalStateException("cannot issue the server certificate", e);
        }
    }

    /**
     * A server certificate and its private key, both PEM encoded.
     *
     * @param certificatePem the certificate
     * @param privateKeyPem  the PKCS#8 private key
     */
    public record ServerCertificate(String certificatePem, String privateKeyPem) {
    }

    private static KeyPair newKeyPair() throws GeneralSecurityException {
        KeyPairGenerator generator = KeyPairGenerator.getInstance("EC");
        generator.initialize(new ECGenParameterSpec("secp256r1"));
        return generator.generateKeyPair();
    }

    private static X509Certificate sign(X509v3CertificateBuilder builder, PrivateKey signer)
            throws OperatorCreationException, GeneralSecurityException {
        var contentSigner = new JcaContentSignerBuilder(SIGNATURE_ALGORITHM).build(signer);
        return new JcaX509CertificateConverter().getCertificate(builder.build(contentSigner));
    }

    private static BigInteger serial() {
        return new BigInteger(64, new SecureRandom());
    }

    private static Date notBefore(Instant now) {
        // Tolerate clock skew between the test JVM and the container.
        return Date.from(now.minus(Duration.ofHours(1)));
    }

    private static Date notAfter(Instant now) {
        return Date.from(now.plus(VALIDITY));
    }

    private static String toPkcs8Pem(PrivateKey key) {
        String body = Base64.getMimeEncoder(64, "\n".getBytes(StandardCharsets.US_ASCII)).encodeToString(key.getEncoded());
        return "-----BEGIN PRIVATE KEY-----\n" + body + "\n-----END PRIVATE KEY-----\n";
    }

    private static String toPem(Object object) {
        StringWriter out = new StringWriter();
        try (JcaPEMWriter writer = new JcaPEMWriter(out)) {
            writer.writeObject(object);
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
        return out.toString();
    }
}
