package dev.fleetrelay.store;

import java.net.InetAddress;
import java.net.UnknownHostException;
import java.security.cert.Certificate;
import java.security.cert.X509Certificate;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Properties;
import javax.net.ssl.HostnameVerifier;
import javax.net.ssl.SSLSession;

/**
 * Go 1.26.8 {@code crypto/x509} {@code (*Certificate).VerifyHostname} ({@code src/crypto/x509/verify.go}), used as the
 * PostgreSQL JDBC {@code sslhostnameverifier} when the effective {@code sslmode} is {@code verify-full}.
 *
 * <p>An IP host, after one pair of square brackets is removed, is compared only with IP subject alternative names
 * ({@code net.ParseIP}, which is {@code netip.ParseAddr} with the zone rejected, and {@code IP.Equal}, so an IPv4
 * address equals its IPv4-mapped IPv6 form). Any other host is compared only with DNS subject alternative names.
 * The rules are {@code validHostname} ({@code validHostnameInput} trims one trailing dot, {@code validHostnamePattern}
 * does not), {@code splitHostname}, {@code matchHostnames}, {@code matchExactly} and {@code toLowerCaseASCII}. A
 * wildcard is only the whole left-most label of a valid pattern. The subject common name is never read.
 *
 * <p>Names come from the raw subjectAltName extension ({@code 2.5.29.17}), an OCTET STRING wrapping a SEQUENCE OF
 * GeneralName, read the way {@code parseSANExtension} does ({@code src/crypto/x509/parser.go}): DNS names must be
 * IA5, IP addresses must be 4 or 16 bytes, and a malformed email or URI name that would make Go reject the
 * certificate is a refusal. Email, URI and other names are not matches. No extension means no names.
 *
 * <p>The driver calls {@link #verify(String, SSLSession)} and treats {@code false} as a failure. This method does
 * not throw: a missing session, {@code SSLPeerUnverifiedException}, an empty chain, a non-X.509 leaf, a null host,
 * or any failure while reading the certificate is {@code false}.
 */
public final class GoHostnameVerifier implements HostnameVerifier {

    /** Subject alternative name, {@code id-ce-subjectAltName}. */
    private static final String SAN_OID = "2.5.29.17";

    private static final int NAME_EMAIL = 1;
    private static final int NAME_DNS = 2;
    private static final int NAME_URI = 6;
    private static final int NAME_IP = 7;

    private final String pgxHost;

    public GoHostnameVerifier() {
        pgxHost = null;
    }

    /** HostSpec already holds the JDBC authority when the driver constructs its socket factory. */
    public GoHostnameVerifier(Properties properties) {
        pgxHost = properties.getProperty(PgLogin.PGX_HOST);
    }

    @Override
    public boolean verify(String host, SSLSession session) {
        try {
            if (host == null || session == null) {
                return false;
            }
            Certificate[] chain = session.getPeerCertificates();
            if (chain == null || chain.length == 0 || !(chain[0] instanceof X509Certificate cert)) {
                return false;
            }
            if (pgxHost != null && host.equals("[" + pgxHost + "]")) {
                host = pgxHost;
            }
            return verifyHostname(cert, host);
        } catch (Exception e) {
            return false;
        }
    }

    /**
     * {@code (*Certificate).VerifyHostname}. Brackets are removed only to decide whether the host is an IP; a host
     * that is not an IP is matched with the brackets still in place.
     */
    private static boolean verifyHostname(X509Certificate cert, String host) throws UnknownHostException {
        Names names = readNames(cert);
        if (names.error) {
            return false;
        }
        String candidateIP = host;
        if (host.length() >= 3 && host.charAt(0) == '[' && host.charAt(host.length() - 1) == ']') {
            candidateIP = host.substring(1, host.length() - 1);
        }
        InetAddress ip = parseIP(candidateIP);
        if (ip != null) {
            for (byte[] candidate : names.ips) {
                if (ip.equals(InetAddress.getByAddress(candidate))) {
                    return true;
                }
            }
            return false;
        }

        String candidateName = toLowerCaseASCII(host);
        boolean validCandidateName = validHostname(candidateName, false);
        String[] hostParts = splitHostname(candidateName);
        for (String match : names.dns) {
            if (validCandidateName && validHostname(match, true)) {
                if (matchHostnames(match, hostParts)) {
                    return true;
                }
            } else if (matchExactly(match, candidateName)) {
                return true;
            }
        }
        return false;
    }

    /** {@code validHostname}. {@code isPattern} is false for the host ({@code validHostnameInput}). */
    private static boolean validHostname(String host, boolean isPattern) {
        if (!isPattern && host.endsWith(".")) {
            host = host.substring(0, host.length() - 1);
        }
        if (host.isEmpty() || host.equals("*")) {
            return false;
        }
        String[] parts = host.split("\\.", -1);
        for (int i = 0; i < parts.length; i++) {
            String part = parts[i];
            if (part.isEmpty()) {
                return false;
            }
            if (isPattern && i == 0 && part.equals("*")) {
                continue;
            }
            int index = 0;
            for (int at = 0; at < part.length(); ) {
                int c = part.codePointAt(at);
                boolean ok = (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z')
                        || (c == '-' && index != 0) || c == '_';
                if (!ok) {
                    return false;
                }
                index++;
                at += Character.charCount(c);
            }
        }
        return true;
    }

    /** {@code matchExactly}. */
    private static boolean matchExactly(String hostA, String hostB) {
        if (hostA.isEmpty() || hostA.equals(".") || hostB.isEmpty() || hostB.equals(".")) {
            return false;
        }
        return toLowerCaseASCII(hostA).equals(toLowerCaseASCII(hostB));
    }

    /** {@code matchHostnames}. The host labels are already split and lower-cased. */
    private static boolean matchHostnames(String pattern, String[] hostParts) {
        pattern = toLowerCaseASCII(pattern);
        if (pattern.isEmpty() || hostParts.length == 0) {
            return false;
        }
        String[] patternParts = pattern.split("\\.", -1);
        if (patternParts.length != hostParts.length) {
            return false;
        }
        for (int i = 0; i < patternParts.length; i++) {
            if (i == 0 && patternParts[i].equals("*")) {
                continue;
            }
            if (!patternParts[i].equals(hostParts[i])) {
                return false;
            }
        }
        return true;
    }

    /**
     * {@code toLowerCaseASCII}. Only ASCII letters change, and there is no locale. A Java string has no invalid
     * UTF-8 sequence, so the {@code utf8.RuneError} rescan in Go does not arise.
     */
    private static String toLowerCaseASCII(String in) {
        for (int i = 0; i < in.length(); i++) {
            char c = in.charAt(i);
            if (c >= 'A' && c <= 'Z') {
                char[] out = in.toCharArray();
                for (int j = i; j < out.length; j++) {
                    if (out[j] >= 'A' && out[j] <= 'Z') {
                        out[j] += 'a' - 'A';
                    }
                }
                return new String(out);
            }
        }
        return in;
    }

    /** {@code splitHostname}: one trailing dot, then ASCII lower-case, then {@code strings.Split}. */
    private static String[] splitHostname(String host) {
        if (host.endsWith(".")) {
            host = host.substring(0, host.length() - 1);
        }
        return toLowerCaseASCII(host).split("\\.", -1);
    }

    /** Validate with the same netip syntax as PgUrl before converting the literal to address bytes. */
    private static InetAddress parseIP(String text) {
        return text.indexOf('%') < 0 && PgUrl.GoAddr.parseAddr(text) ? InetAddress.ofLiteral(text) : null;
    }

    /** DNS and IP names, or {@code error} when Go would have failed to parse the certificate. */
    private record Names(List<String> dns, List<byte[]> ips, boolean error) {
        static Names none() {
            return new Names(List.of(), List.of(), false);
        }

        static Names invalid() {
            return new Names(List.of(), List.of(), true);
        }
    }

    /**
     * {@code parseSANExtension} over {@code getExtensionValue}: the OCTET STRING's contents are the SEQUENCE OF
     * GeneralName. A missing extension is an empty name set, not an error.
     */
    private static Names readNames(X509Certificate cert) {
        byte[] ext = cert.getExtensionValue(SAN_OID);
        if (ext == null) {
            return Names.none();
        }
        Der outer = new Der(ext);
        int[] tag = new int[1];
        byte[] inner = outer.readAny(tag);
        if (inner == null || tag[0] != 0x04 || !outer.empty()) {
            return Names.invalid();
        }
        Der seq = new Der(inner);
        byte[] body = seq.readAny(tag);
        if (body == null || tag[0] != 0x30) {
            return Names.invalid();
        }
        Der names = new Der(body);
        List<String> dns = new ArrayList<>();
        List<byte[]> ips = new ArrayList<>();
        while (!names.empty()) {
            byte[] content = names.readAny(tag);
            if (content == null) {
                return Names.invalid();
            }
            int nameType = tag[0] ^ 0x80;
            switch (nameType) {
                case NAME_EMAIL -> {
                    if (!isIA5(content)) {
                        return Names.invalid();
                    }
                }
                case NAME_DNS -> {
                    if (!isIA5(content)) {
                        return Names.invalid();
                    }
                    dns.add(new String(content, java.nio.charset.StandardCharsets.ISO_8859_1));
                }
                case NAME_URI -> {
                    if (!isIA5(content) || uriRejected(new String(content, java.nio.charset.StandardCharsets.ISO_8859_1))) {
                        return Names.invalid();
                    }
                }
                case NAME_IP -> {
                    if (content.length != 4 && content.length != 16) {
                        return Names.invalid();
                    }
                    ips.add(content);
                }
                default -> {
                    // otherName, directoryName, and any tag Go does not collect.
                }
            }
        }
        return new Names(List.copyOf(dns), List.copyOf(ips), false);
    }

    /** {@code isIA5String}: every rune is at most ASCII 127. */
    private static boolean isIA5(byte[] content) {
        for (byte b : content) {
            if ((b & 0xff) > 127) {
                return false;
            }
        }
        return true;
    }

    /**
     * The failures {@code parseSANExtension} reports for a URI: {@code url.Parse}, then {@code domainNameValid} on a
     * non-empty host. A URI that parses is ignored for the host-name match.
     */
    private static boolean uriRejected(String s) {
        int hash = s.indexOf('#');
        String raw = hash < 0 ? s : s.substring(0, hash);
        if (hasControl(raw) || (hash >= 0 && !validEscapes(s.substring(hash + 1)))) {
            return true;
        }
        int schemeColon = schemeSplit(raw);
        if (schemeColon == -2) {
            return true;
        }
        String rest = schemeColon >= 0 ? raw.substring(schemeColon + 1) : raw;
        int query = rest.indexOf('?');
        if (query >= 0) {
            rest = rest.substring(0, query);
        }
        if (schemeColon >= 0 && !rest.startsWith("/")) {
            return false; // Opaque URI.
        }
        if (!rest.startsWith("//") || (schemeColon < 0 && rest.startsWith("///"))) {
            int slash = rest.indexOf('/');
            String first = slash < 0 ? rest : rest.substring(0, slash);
            return (schemeColon < 0 && first.indexOf(':') >= 0) || !validEscapes(rest);
        }
        String authority = rest.substring(2);
        int slash = authority.indexOf('/');
        if (slash >= 0) {
            if (!validEscapes(authority.substring(slash))) {
                return true;
            }
            authority = authority.substring(0, slash);
        }
        int at = authority.lastIndexOf('@');
        if (at >= 0) {
            String user = authority.substring(0, at);
            if (!PgUrl.validUserinfo(user) || !validEscapes(user)) {
                return true;
            }
        }
        String host = authority.substring(at + 1);
        String scheme = schemeColon < 0 ? "" : raw.substring(0, schemeColon);
        if (("http".equalsIgnoreCase(scheme) || "https".equalsIgnoreCase(scheme))
                && !host.startsWith("[") && host.indexOf(':') != host.lastIndexOf(':')) {
            return true;
        }
        return !domainNameValid(PgUrl.parseHost(host));
    }

    /** Go validates escaped bytes in paths, fragments and user information without requiring UTF-8. */
    private static boolean validEscapes(String value) {
        for (int i = value.indexOf('%'); i >= 0; i = value.indexOf('%', i + 3)) {
            if (i + 2 >= value.length() || Character.digit(value.charAt(i + 1), 16) < 0
                    || Character.digit(value.charAt(i + 2), 16) < 0) {
                return false;
            }
        }
        return true;
    }

    /** {@code domainNameValid} with {@code constraint} false, as the URI check calls it. */
    private static boolean domainNameValid(String s) {
        if (s.isEmpty()) {
            return true;
        }
        if (s.charAt(s.length() - 1) == '.') {
            return false;
        }
        int lastDot = -1;
        for (int i = 0; i <= s.length(); i++) {
            if (i < s.length()) {
                char c = s.charAt(i);
                if (c < 33 || c > 126) {
                    return false;
                }
            }
            if (i == s.length() || s.charAt(i) == '.') {
                int labelLen = lastDot >= 0 ? i - (lastDot + 1) : i;
                if (labelLen == 0) {
                    return false;
                }
                lastDot = i;
            }
        }
        return true;
    }

    /** ASCII control byte, which {@code url.Parse} rejects. */
    private static boolean hasControl(String s) {
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c < ' ' || c == 0x7f) {
                return true;
            }
        }
        return false;
    }

    /**
     * {@code url.getScheme}. {@code -2} is a leading colon ({@code missing protocol scheme}); {@code -1} means there
     * is no scheme.
     */
    private static int schemeSplit(String raw) {
        for (int i = 0; i < raw.length(); i++) {
            char c = raw.charAt(i);
            if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')) {
                continue;
            }
            if ((c >= '0' && c <= '9') || c == '+' || c == '-' || c == '.') {
                if (i == 0) {
                    return -1;
                }
                continue;
            }
            if (c == ':') {
                return i == 0 ? -2 : i;
            }
            return -1;
        }
        return -1;
    }

    /**
     * The low-tag-number DER reader {@code cryptobyte.String.readASN1} uses: short and minimal long lengths, no
     * high-tag-number form, no indefinite length.
     */
    private static final class Der {
        private final byte[] buf;
        private int pos;

        Der(byte[] buf) {
            this.buf = buf;
        }

        boolean empty() {
            return pos >= buf.length;
        }

        /** Contents of the next element, or null. {@code tagOut[0]} is the raw tag byte. */
        byte[] readAny(int[] tagOut) {
            if (buf.length - pos < 2) {
                return null;
            }
            int tag = buf[pos] & 0xff;
            int lenByte = buf[pos + 1] & 0xff;
            if ((tag & 0x1f) == 0x1f) {
                return null;
            }
            int headerLen;
            int contentLen;
            if ((lenByte & 0x80) == 0) {
                contentLen = lenByte;
                headerLen = 2;
            } else {
                int lenLen = lenByte & 0x7f;
                if (lenLen == 0 || lenLen > 4 || buf.length - pos < 2 + lenLen) {
                    return null;
                }
                int len32 = 0;
                for (int i = 0; i < lenLen; i++) {
                    len32 = (len32 << 8) | (buf[pos + 2 + i] & 0xff);
                }
                if (len32 < 128 || (len32 >>> ((lenLen - 1) * 8)) == 0) {
                    return null;
                }
                headerLen = 2 + lenLen;
                contentLen = len32;
            }
            long total = (long) headerLen + contentLen;
            if (contentLen < 0 || total > buf.length - pos) {
                return null;
            }
            tagOut[0] = tag;
            int start = pos + headerLen;
            byte[] content = Arrays.copyOfRange(buf, start, start + contentLen);
            pos += (int) total;
            return content;
        }
    }
}
