package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;

import java.io.ByteArrayInputStream;
import java.io.InputStream;
import java.lang.reflect.Proxy;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.cert.Certificate;
import java.security.cert.CertificateException;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import javax.net.ssl.SSLPeerUnverifiedException;
import javax.net.ssl.SSLSession;
import org.junit.jupiter.api.Test;

/**
 * Every row of {@code hostnamegen.go.txt} is one certificate and one host, and Go's
 * {@code Certificate.VerifyHostname} answer. The first line of the golden is the SHA-256 of that helper.
 */
class GoHostnameVerifierTest {

    private static final String[] CATEGORIES = {
            "cn-name-", "cn-ip-", "cn-wild-", "nosan-",
            "email-", "uri-", "other-",
            "dns-exact-", "dns-case-", "dns-dot-",
            "wild-", "dns-ip-",
            "ip4-", "ip6-", "mapped-",
            "zone-", "leadzero-", "underscore-",
            "space-", "bang-", "nonascii-",
            "empty-dns", "empty-host", "host-dot",
            "bad-ip-", "bad-uri-", "multi-", "tab-"
    };

    @Test
    void everyRowMatchesGoVerifyHostname() throws Exception {
        byte[] helper = resource("/go-fixtures/hostnamegen.go.txt");
        String golden = new String(resource("/go-fixtures/hostname.txt"), StandardCharsets.UTF_8);
        List<String> lines = golden.lines().toList();
        String sum = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(helper));
        assertThat(lines.get(0)).isEqualTo("generator_sha256:" + sum);
        assertThat(lines.get(1)).isEqualTo("go:go1.26.8");
        int count = Integer.parseInt(lines.get(2).substring("count:".length()));
        List<Row> rows = rows(lines);
        assertThat(rows).hasSize(count);
        assertThat(rows.size()).isGreaterThanOrEqualTo(60);
        for (String prefix : CATEGORIES) {
            assertThat(rows).as(prefix).anyMatch(row -> row.id.startsWith(prefix));
        }
        GoHostnameVerifier verifier = new GoHostnameVerifier();
        CertificateFactory factory = CertificateFactory.getInstance("X.509");
        for (Row row : rows) {
            X509Certificate cert = parse(factory, row.pem);
            if (row.id.equals("nosan-empty") && cert == null) {
                // The JDK rejects this self-signed certificate's empty issuer before the hook.
                assertThat(row.accept).as(row.id).isFalse();
            } else if (row.parseError) {
                if (cert == null) {
                    continue;
                }
                assertThat(verifier.verify(row.host, session(new X509Certificate[] {cert}))).as(row.id).isFalse();
            } else {
                assertThat(cert).as(row.id + " JDK parsed a certificate Go parsed").isNotNull();
                assertThat(verifier.verify(row.host, session(new X509Certificate[] {cert}))).as(row.id).isEqualTo(row.accept);
            }
        }
    }

    @Test
    void scopedDsnPreservesGoHostAtTheDriverCallback() throws Exception {
        for (String id : List.of("zone-vs-dns", "zone-brackets-dns", "zone-vs-ip", "zone-brackets-ip")) {
            Row row = row(id);
            var sources = PgUrl.Sources.test(Map.of(), List.of())
                    .withFiles(Map.of("/ca.pem", row.pem.getBytes(StandardCharsets.US_ASCII)));
            var url = PgUrl.build("host=" + row.host + " port=5432 dbname=fleet sslmode=verify-full sslrootcert=/ca.pem",
                    sources).url;
            var driver = PgUrlAndSqlTest.driverAtLogin(url);
            assertThat(driver.getProperty("sslhostnameverifier")).isEqualTo(GoHostnameVerifier.class.getName());
            String driverHost = driver.getProperty("PGHOST");
            assertThat(driverHost).as(id).isEqualTo(row.host);
            assertThat(new GoHostnameVerifier().verify(driverHost, session(certificate(row)))).as(id)
                    .isEqualTo(row.accept);

            // With an implicit mode the authority has already been bracketed when the driver consults the
            // factory. Exercise the Properties constructor selected by MakeSSL with that HostSpec spelling.
            var implicit = PgUrl.build("host=" + row.host + " port=5432 dbname=fleet", sources).url;
            var call = PgBounds.DEFAULT.poolProperties(implicit);
            String bounded = PgLogin.url(implicit.jdbcUrl(), call, PgLogin.effective(implicit.jdbcUrl(), call));
            var cached = new java.util.Properties();
            cached.setProperty("sslmode", "verify-full");
            var properties = new java.util.Properties(cached);
            properties.putAll(call);
            var seen = org.postgresql.Driver.parseURL(bounded, properties);
            String hostSpec = seen.getProperty("PGHOST");
            new PgTransportFactory(seen);
            assertThat(hostSpec).as(id).isEqualTo("[" + row.host + "]");
            var verifier = org.postgresql.util.ObjectFactory.instantiate(javax.net.ssl.HostnameVerifier.class,
                    seen.getProperty("sslhostnameverifier"), seen, false, null);
            assertThat(verifier.verify(hostSpec, session(certificate(row)))).as(id).isEqualTo(row.accept);
        }
    }

    @Test
    void onlyTheLeafCanIdentifyTheHost() throws Exception {
        Row match = row("dns-exact-match");
        X509Certificate matching = certificate(match);
        X509Certificate other = certificate(row("cn-name-match"));
        GoHostnameVerifier verifier = new GoHostnameVerifier();
        assertThat(verifier.verify(match.host, session(matching, other))).as("matching leaf").isTrue();
        assertThat(verifier.verify(match.host, session(other, matching))).as("matching issuer only").isFalse();
    }

    @Test
    void missingPeerMaterialIsARefusal() throws Exception {
        GoHostnameVerifier verifier = new GoHostnameVerifier();
        X509Certificate cert = certificate(row("cn-name-match"));
        assertThat(verifier.verify(null, session(new X509Certificate[] {cert}))).isFalse();
        assertThat(verifier.verify("example.com", null)).isFalse();
        assertThat(verifier.verify("example.com", session())).isFalse();
        assertThat(verifier.verify("example.com", throwingSession())).isFalse();
        Certificate other = new Certificate("X.509") {
            @Override
            public byte[] getEncoded() {
                return new byte[0];
            }

            @Override
            public void verify(java.security.PublicKey key) {
            }

            @Override
            public void verify(java.security.PublicKey key, String sigProvider) {
            }

            @Override
            public String toString() {
                return "not an X509Certificate";
            }

            @Override
            public java.security.PublicKey getPublicKey() {
                return null;
            }
        };
        assertThat(verifier.verify("example.com", session(other))).isFalse();
    }

    private static Row row(String id) throws Exception {
        String golden = new String(resource("/go-fixtures/hostname.txt"), StandardCharsets.UTF_8);
        return rows(golden.lines().toList()).stream().filter(row -> row.id.equals(id)).findFirst().orElseThrow();
    }

    private static X509Certificate certificate(Row row) throws Exception {
        X509Certificate cert = parse(CertificateFactory.getInstance("X.509"), row.pem);
        assertThat(cert).isNotNull();
        return cert;
    }

    private static List<Row> rows(List<String> lines) {
        List<Row> rows = new ArrayList<>();
        int i = 3;
        while (i < lines.size() && lines.get(i).isEmpty()) {
            i++;
        }
        while (i < lines.size()) {
            assertThat(lines.get(i)).isEqualTo("ROW");
            i++;
            String id = value(lines.get(i++), "id:");
            String hostLine = lines.get(i++);
            String host;
            if (hostLine.startsWith("host_hex:")) {
                host = decode(hostLine.substring("host_hex:".length()));
            } else {
                host = value(hostLine, "host:");
            }
            boolean parseError = false;
            if (lines.get(i).equals("parse:error")) {
                parseError = true;
                i++;
            }
            StringBuilder pem = new StringBuilder();
            while (!lines.get(i).startsWith("go:")) {
                pem.append(lines.get(i++)).append('\n');
            }
            String outcome = value(lines.get(i++), "go:");
            assertThat(outcome).as(id).isIn("accept", "refuse");
            boolean accept = outcome.equals("accept");
            assertThat(lines.get(i++)).isEqualTo("END");
            rows.add(new Row(id, host, pem.toString(), accept, parseError));
        }
        return rows;
    }

    private static String decode(String hex) {
        byte[] bytes = HexFormat.of().parseHex(hex);
        try {
            return StandardCharsets.UTF_8.newDecoder()
                    .onMalformedInput(CodingErrorAction.REPORT)
                    .onUnmappableCharacter(CodingErrorAction.REPORT)
                    .decode(java.nio.ByteBuffer.wrap(bytes))
                    .toString();
        } catch (CharacterCodingException e) {
            return new String(bytes, StandardCharsets.ISO_8859_1);
        }
    }

    private static X509Certificate parse(CertificateFactory factory, String pem) {
        try {
            Certificate cert = factory.generateCertificate(
                    new ByteArrayInputStream(pem.getBytes(StandardCharsets.US_ASCII)));
            return cert instanceof X509Certificate x509 ? x509 : null;
        } catch (CertificateException e) {
            return null;
        }
    }

    private static SSLSession session(Certificate... chain) {
        return (SSLSession) Proxy.newProxyInstance(SSLSession.class.getClassLoader(),
                new Class<?>[] {SSLSession.class}, (proxy, method, args) -> {
                    if (method.getName().equals("getPeerCertificates")) {
                        return chain;
                    }
                    return defaultValue(method.getReturnType());
                });
    }

    private static SSLSession throwingSession() {
        return (SSLSession) Proxy.newProxyInstance(SSLSession.class.getClassLoader(),
                new Class<?>[] {SSLSession.class}, (proxy, method, args) -> {
                    if (method.getName().equals("getPeerCertificates")) {
                        throw new SSLPeerUnverifiedException("no peer");
                    }
                    return defaultValue(method.getReturnType());
                });
    }

    private static Object defaultValue(Class<?> type) {
        if (type == boolean.class) {
            return false;
        }
        if (type == int.class) {
            return 0;
        }
        if (type == long.class) {
            return 0L;
        }
        return null;
    }

    private static byte[] resource(String name) throws Exception {
        try (InputStream in = GoHostnameVerifierTest.class.getResourceAsStream(name)) {
            assertThat(in).as(name).isNotNull();
            return in.readAllBytes();
        }
    }

    private static String value(String line, String prefix) {
        assertThat(line).startsWith(prefix);
        return line.substring(prefix.length());
    }

    private record Row(String id, String host, String pem, boolean accept, boolean parseError) {
    }
}
