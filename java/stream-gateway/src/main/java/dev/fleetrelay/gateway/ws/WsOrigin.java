package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.config.GoConfig;
import jakarta.servlet.ServletRequest;
import jakarta.servlet.ServletRequestWrapper;
import jakarta.servlet.http.HttpServletRequest;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Base64;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * coder/websocket v1.8.15 {@code accept} decisions before the hijack (accept.go:109-260): {@code verifyClientRequest}
 * first, then {@code authenticateOrigin} with {@code OriginPatterns = strings.Fields(WS_ORIGINS)}. Header values are
 * the container's ISO-8859-1 strings, so each char is one wire byte, as Go sees them.
 */
final class WsOrigin {

    static final String DEFAULT_ORIGINS = "localhost:* 127.0.0.1:*";

    /** {@code status == 0} means upgrade. Otherwise Go's {@code http.Error(w, message, status)} plus headers. */
    record Decision(int status, String message, Map<String, String> headers) {

        static final Decision UPGRADE = new Decision(0, "", Map.of());

        boolean upgrade() {
            return status == 0;
        }
    }

    private WsOrigin() {}

    static Decision decide(HttpServletRequest request, String wsOrigins) {
        HttpServletRequest container = container(request);
        String proto = container.getProtocol();
        if (!protoAtLeast11(proto)) {
            return reject(426, "WebSocket protocol violation: handshake request must be at least HTTP/1.1: "
                    + quote(proto), Map.of());
        }
        Map<String, String> upgradeHeaders = new LinkedHashMap<>();
        upgradeHeaders.put("Connection", "Upgrade");
        upgradeHeaders.put("Upgrade", "websocket");
        if (!containsToken(container, "Connection", "Upgrade")) {
            return reject(426, "WebSocket protocol violation: Connection header " + quote(first(container, "Connection"))
                    + " does not contain Upgrade", upgradeHeaders);
        }
        if (!containsToken(container, "Upgrade", "websocket")) {
            return reject(426, "WebSocket protocol violation: Upgrade header " + quote(first(container, "Upgrade"))
                    + " does not contain websocket", upgradeHeaders);
        }
        String method = container.getMethod();
        if (!"GET".equals(method)) {
            return reject(405, "WebSocket protocol violation: handshake request method is not GET but "
                    + quote(method), Map.of());
        }
        String version = first(container, "Sec-WebSocket-Version");
        if (!"13".equals(version)) {
            return reject(400, "unsupported WebSocket protocol version (only 13 is supported): " + quote(version),
                    Map.of("Sec-WebSocket-Version", "13"));
        }
        List<String> keys = Collections.list(container.getHeaders("Sec-WebSocket-Key"));
        if (keys.isEmpty()) {
            return reject(400, "WebSocket protocol violation: missing Sec-WebSocket-Key", Map.of());
        }
        if (keys.size() > 1) {
            return reject(400, "WebSocket protocol violation: multiple Sec-WebSocket-Key headers", Map.of());
        }
        String key = trimSpace(keys.get(0));
        if (!validKey(key)) {
            return reject(400, "WebSocket protocol violation: invalid Sec-WebSocket-Key " + quote(key)
                    + ", must be a 16 byte base64 encoded string", Map.of());
        }
        String error = authenticateOrigin(container, GoConfig.fields(wsOrigins));
        if (error != null) {
            return reject(403, error, Map.of());
        }
        return Decision.UPGRADE;
    }

    /** Returns null when allowed, else the 403 body text (without the newline). */
    static String authenticateOrigin(HttpServletRequest request, List<String> patterns) {
        String origin = first(request, "Origin");
        if (origin.isEmpty()) {
            return null;
        }
        GoUrl url;
        try {
            url = GoUrl.parse(origin);
        } catch (GoUrl.UrlError e) {
            return "failed to parse Origin header " + quote(origin) + ": " + e.getMessage();
        }
        String host = first(request, "Host");
        if (GoText.equalFold(latin1(host), latin1(url.host()))) {
            return null;
        }
        for (String pattern : patterns) {
            String target = url.host();
            if (pattern.contains("://")) {
                target = url.scheme() + "://" + url.host();
            }
            // strings.ToLower and path.Match work on UTF-8 runes; header bytes arrive as ISO-8859-1 chars.
            Boolean matched = GoPath.match(GoText.toLower(pattern.getBytes(StandardCharsets.UTF_8)),
                    GoText.toLower(latin1(target)));
            if (matched == null) {
                // path.ErrBadPattern: Go logs it and answers with http.StatusText(403).
                return "Forbidden";
            }
            if (matched) {
                return null;
            }
        }
        if (url.host().isEmpty()) {
            return "request Origin " + quote(origin) + " is not a valid URL with a host";
        }
        return "request Origin " + quote(url.host()) + " is not authorized for Host " + quote(host);
    }

    static HttpServletRequest container(HttpServletRequest request) {
        ServletRequest r = request;
        while (r instanceof ServletRequestWrapper wrapper) {
            r = wrapper.getRequest();
        }
        return r instanceof HttpServletRequest http ? http : request;
    }

    private static boolean protoAtLeast11(String proto) {
        if (proto == null || !proto.startsWith("HTTP/")) {
            return false;
        }
        String v = proto.substring(5);
        int dot = v.indexOf('.');
        try {
            int major = Integer.parseInt(dot < 0 ? v : v.substring(0, dot));
            int minor = dot < 0 ? 0 : Integer.parseInt(v.substring(dot + 1));
            return major > 1 || (major == 1 && minor >= 1);
        } catch (NumberFormatException e) {
            return false;
        }
    }

    /** {@code headerContainsTokenIgnoreCase}: every value, trimmed, split on commas, each token trimmed. */
    private static boolean containsToken(HttpServletRequest request, String name, String token) {
        for (String value : Collections.list(request.getHeaders(name))) {
            for (String t : trimSpace(value).split(",", -1)) {
                if (trimSpace(t).equalsIgnoreCase(token)) {
                    return true;
                }
            }
        }
        return false;
    }

    private static String first(HttpServletRequest request, String name) {
        String v = request.getHeader(name);
        return v == null ? "" : v;
    }

    /** {@code base64.StdEncoding.DecodeString}: padding is required (the JDK decoder accepts unpadded input). */
    private static boolean validKey(String key) {
        byte[] b = latin1(key);
        if (b.length % 4 != 0) {
            return false;
        }
        try {
            return Base64.getDecoder().decode(b).length == 16;
        } catch (IllegalArgumentException e) {
            return false;
        }
    }

    /** Go {@code strings.TrimSpace} on the wire bytes of an ISO-8859-1 header string. */
    static String trimSpace(String latin1) {
        return new String(GoText.trimSpace(latin1(latin1)), StandardCharsets.ISO_8859_1);
    }

    static byte[] latin1(String s) {
        return s.getBytes(StandardCharsets.ISO_8859_1);
    }

    private static Decision reject(int status, String message, Map<String, String> headers) {
        return new Decision(status, message, headers);
    }

    /** Go {@code strconv.Quote} of the wire bytes of an ISO-8859-1 header string. */
    static String quote(String latin1) {
        byte[] b = latin1 == null ? new byte[0] : latin1.getBytes(StandardCharsets.ISO_8859_1);
        StringBuilder out = new StringBuilder(b.length + 2);
        out.append('"');
        int i = 0;
        while (i < b.length) {
            int c = b[i] & 0xFF;
            if (c < 0x80) {
                switch (c) {
                    case '"' -> out.append("\\\"");
                    case '\\' -> out.append("\\\\");
                    case 7 -> out.append("\\a");
                    case '\b' -> out.append("\\b");
                    case '\f' -> out.append("\\f");
                    case '\n' -> out.append("\\n");
                    case '\r' -> out.append("\\r");
                    case '\t' -> out.append("\\t");
                    case 11 -> out.append("\\v");
                    default -> {
                        if (c < 0x20 || c == 0x7F) {
                            out.append(String.format("\\x%02x", c));
                        } else {
                            out.append((char) c);
                        }
                    }
                }
                i++;
                continue;
            }
            int n = GoUtf8.runeSize(b, i, b.length);
            if (n == 0) {
                out.append(String.format("\\x%02x", c));
                i++;
                continue;
            }
            int cp = GoUtf8.decode(b, i, n);
            if (printable(cp)) {
                out.appendCodePoint(cp);
            } else if (cp < 0x10000) {
                out.append(String.format("\\u%04x", cp));
            } else {
                out.append(String.format("\\U%08x", cp));
            }
            i += n;
        }
        out.append('"');
        return out.toString();
    }

    /** {@code strconv.IsPrint} from Go's Unicode 15 tables. */
    private static boolean printable(int cp) {
        return GoText.isPrint(cp);
    }

    /** Minimal port of Go 1.26 {@code net/url.Parse}: enough for {@code Scheme}, {@code Host} and its errors. */
    record GoUrl(String scheme, String host) {

        static final class UrlError extends Exception {
            UrlError(String message) {
                super(message, null, false, false);
            }
        }

        static GoUrl parse(String raw) throws UrlError {
            int hash = raw.indexOf('#');
            String u = hash < 0 ? raw : raw.substring(0, hash);
            GoUrl url;
            try {
                url = parseInner(u);
            } catch (Inner e) {
                throw new UrlError("parse " + quote(u) + ": " + e.getMessage());
            }
            if (hash >= 0) {
                // setFragment: unescape(frag, encodeFragment); a bad escape fails the whole Parse.
                try {
                    unescapeMode(raw.substring(hash + 1), MODE_FRAGMENT);
                } catch (Inner e) {
                    throw new UrlError("parse " + quote(raw) + ": " + e.getMessage());
                }
            }
            return url;
        }

        private static final class Inner extends Exception {
            Inner(String message) {
                super(message, null, false, false);
            }
        }

        private static GoUrl parseInner(String raw) throws Inner {
            for (int i = 0; i < raw.length(); i++) {
                char c = raw.charAt(i);
                if (c < 0x20 || c == 0x7F) {
                    throw new Inner("net/url: invalid control character in URL");
                }
            }
            if (raw.equals("*")) {
                return new GoUrl("", "");
            }
            String scheme = "";
            String rest = raw;
            for (int i = 0; i < raw.length(); i++) {
                char c = raw.charAt(i);
                if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')) {
                    continue;
                }
                if ((c >= '0' && c <= '9') || c == '+' || c == '-' || c == '.') {
                    if (i == 0) {
                        break;
                    }
                    continue;
                }
                if (c == ':') {
                    if (i == 0) {
                        throw new Inner("missing protocol scheme");
                    }
                    scheme = raw.substring(0, i);
                    rest = raw.substring(i + 1);
                }
                break;
            }
            scheme = scheme.toLowerCase(Locale.ROOT);
            int q = rest.indexOf('?');
            if (rest.endsWith("?") && q == rest.length() - 1) {
                rest = rest.substring(0, rest.length() - 1);
            } else if (q >= 0) {
                rest = rest.substring(0, q);
            }
            if (!rest.startsWith("/")) {
                if (!scheme.isEmpty()) {
                    return new GoUrl(scheme, "");
                }
                int slash = rest.indexOf('/');
                String segment = slash < 0 ? rest : rest.substring(0, slash);
                if (segment.contains(":")) {
                    throw new Inner("first path segment in URL cannot contain colon");
                }
            }
            String host = "";
            if ((!scheme.isEmpty() || !rest.startsWith("///")) && rest.startsWith("//")) {
                String authority = rest.substring(2);
                int slash = authority.indexOf('/');
                String path = "";
                if (slash >= 0) {
                    path = authority.substring(slash);
                    authority = authority.substring(0, slash);
                }
                int at = authority.lastIndexOf('@');
                host = parseHost(scheme, at < 0 ? authority : authority.substring(at + 1));
                if (at >= 0) {
                    String userinfo = authority.substring(0, at);
                    for (int i = 0; i < userinfo.length(); i++) {
                        char c = userinfo.charAt(i);
                        boolean ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')
                                || "-._:~!$&'()*+,;=%@".indexOf(c) >= 0;
                        if (!ok) {
                            throw new Inner("net/url: invalid userinfo");
                        }
                    }
                    // parseAuthority: username and password are unescaped separately.
                    int colon = userinfo.indexOf(':');
                    if (colon < 0) {
                        unescape(userinfo, false);
                    } else {
                        unescape(userinfo.substring(0, colon), false);
                        unescape(userinfo.substring(colon + 1), false);
                    }
                }
                unescape(path, false);
            } else {
                unescape(rest, false);
            }
            return new GoUrl(scheme, host);
        }

        private static String parseHost(String scheme, String host) throws Inner {
            int open = host.lastIndexOf('[');
            if (open > 0) {
                throw new Inner("invalid IP-literal");
            }
            if (open == 0) {
                int close = host.lastIndexOf(']');
                if (close < 0) {
                    throw new Inner("missing ']' in host");
                }
                String colonPort = host.substring(close + 1);
                if (!validOptionalPort(colonPort)) {
                    throw new Inner("invalid port " + quote(colonPort) + " after host");
                }
                String unescapedColonPort = unescape(colonPort, true);
                String hostname = host.substring(1, close);
                String unescapedHostname;
                int zone = hostname.indexOf("%25");
                if (zone >= 0) {
                    unescapedHostname = unescapeMode(hostname.substring(0, zone), MODE_HOST)
                            + unescapeMode(hostname.substring(zone), MODE_ZONE);
                } else {
                    unescapedHostname = unescapeMode(hostname, MODE_HOST);
                }
                String error = GoNetip.parseAddr(unescapedHostname);
                if (error != null) {
                    throw new Inner("invalid host: " + error);
                }
                if (GoNetip.is4(unescapedHostname)) {
                    throw new Inner("invalid IP-literal");
                }
                return "[" + unescapedHostname + "]" + unescapedColonPort;
            }
            int i = host.indexOf(':');
            if (i >= 0) {
                int last = host.lastIndexOf(':');
                if (last != i && !("http".equals(scheme) || "https".equals(scheme))) {
                    i = last;
                }
                String colonPort = host.substring(i);
                if (!validOptionalPort(colonPort)) {
                    throw new Inner("invalid port " + quote(colonPort) + " after host");
                }
            }
            return unescape(host, true);
        }

        private static boolean validOptionalPort(String port) {
            if (port.isEmpty()) {
                return true;
            }
            if (port.charAt(0) != ':') {
                return false;
            }
            for (int i = 1; i < port.length(); i++) {
                char c = port.charAt(i);
                if (c < '0' || c > '9') {
                    return false;
                }
            }
            return true;
        }

        static final int MODE_OTHER = 0;
        static final int MODE_HOST = 1;
        static final int MODE_ZONE = 2;
        static final int MODE_FRAGMENT = 3;

        private static String unescape(String s, boolean hostMode) throws Inner {
            return unescapeMode(s, hostMode ? MODE_HOST : MODE_OTHER);
        }

        /** Go {@code unescape}: escape validation per mode, then percent-decoding (bytes as ISO-8859-1 chars). */
        private static String unescapeMode(String s, int mode) throws Inner {
            boolean hostMode = mode == MODE_HOST || mode == MODE_ZONE;
            for (int i = 0; i < s.length(); ) {
                char c = s.charAt(i);
                if (c == '%') {
                    if (i + 2 >= s.length() || GoScanner.hex(s.charAt(i + 1)) < 0
                            || GoScanner.hex(s.charAt(i + 2)) < 0) {
                        String bad = s.substring(i, Math.min(s.length(), i + 3));
                        throw new Inner("invalid URL escape " + quote(bad));
                    }
                    if (mode == MODE_HOST && GoScanner.hex(s.charAt(i + 1)) < 8 && !s.startsWith("%25", i)) {
                        throw new Inner("invalid URL escape " + quote(s.substring(i, i + 3)));
                    }
                    if (mode == MODE_ZONE) {
                        int v = (GoScanner.hex(s.charAt(i + 1)) << 4) | GoScanner.hex(s.charAt(i + 2));
                        if (!s.startsWith("%25", i) && v != ' ' && (v >= 0x80 || !hostSafe((char) v))) {
                            throw new Inner("invalid URL escape " + quote(s.substring(i, i + 3)));
                        }
                    }
                    i += 3;
                    continue;
                }
                if (hostMode && c < 0x80 && !hostSafe(c)) {
                    throw new Inner("invalid character " + quote(String.valueOf(c)) + " in host name");
                }
                i++;
            }
            if (s.indexOf('%') < 0) {
                return s;
            }
            List<Byte> out = new ArrayList<>();
            for (int i = 0; i < s.length(); ) {
                char c = s.charAt(i);
                if (c == '%') {
                    out.add((byte) ((GoScanner.hex(s.charAt(i + 1)) << 4) | GoScanner.hex(s.charAt(i + 2))));
                    i += 3;
                } else {
                    out.add((byte) c);
                    i++;
                }
            }
            byte[] bytes = new byte[out.size()];
            for (int k = 0; k < bytes.length; k++) {
                bytes[k] = out.get(k);
            }
            return new String(bytes, StandardCharsets.ISO_8859_1);
        }

        private static boolean hostSafe(char c) {
            return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')
                    || "-_.~!$&'()*+,;=:[]<>\"".indexOf(c) >= 0;
        }
    }

    /**
     * Go {@code path.Match} on bytes, step for step: {@code *} retries at every byte offset, {@code ?} and character
     * classes decode one rune ({@code utf8.DecodeRune}, so an invalid byte is U+FFFD of width 1), literals compare
     * bytes. Returns null for {@code ErrBadPattern}.
     */
    static final class GoPath {

        private GoPath() {}

        private static final int[] BAD = new int[0];
        private static final int[] NO = new int[0];

        static Boolean match(byte[] pattern, byte[] name) {
            int p = 0;
            int n = 0;
            pattern:
            while (p < pattern.length) {
                int[] sc = scanChunk(pattern, p); // {star, chunkStart, chunkEnd}
                boolean star = sc[0] == 1;
                int cs = sc[1];
                int ce = sc[2];
                p = ce;
                if (star && cs == ce) {
                    for (int i = n; i < name.length; i++) {
                        if (name[i] == '/') {
                            return false;
                        }
                    }
                    return true;
                }
                int[] r = matchChunk(pattern, cs, ce, name, n);
                if (r == BAD) {
                    return null;
                }
                if (r != NO && (r[0] == name.length || p < pattern.length)) {
                    n = r[0];
                    continue;
                }
                if (star) {
                    for (int i = n; i < name.length && name[i] != '/'; i++) {
                        int[] t = matchChunk(pattern, cs, ce, name, i + 1);
                        if (t == BAD) {
                            return null;
                        }
                        if (t != NO) {
                            if (p >= pattern.length && t[0] < name.length) {
                                continue;
                            }
                            n = t[0];
                            continue pattern;
                        }
                    }
                }
                while (p < pattern.length) {
                    int[] next = scanChunk(pattern, p);
                    p = next[2];
                    if (matchChunk(pattern, next[1], next[2], new byte[0], 0) == BAD) {
                        return null;
                    }
                }
                return false;
            }
            return n == name.length;
        }

        private static int[] scanChunk(byte[] pattern, int p) {
            int star = 0;
            while (p < pattern.length && pattern[p] == '*') {
                p++;
                star = 1;
            }
            boolean inrange = false;
            int i;
            scan:
            for (i = p; i < pattern.length; i++) {
                switch (pattern[i]) {
                    case '\\' -> {
                        if (i + 1 < pattern.length) {
                            i++;
                        }
                    }
                    case '[' -> inrange = true;
                    case ']' -> inrange = false;
                    case '*' -> {
                        if (!inrange) {
                            break scan;
                        }
                    }
                    default -> {}
                }
            }
            return new int[] {star, p, i};
        }

        /** Decoded rune and its width at {@code i} (invalid byte: U+FFFD, width 1). */
        private static int[] rune(byte[] b, int i, int end) {
            int n = GoUtf8.runeSize(b, i, end);
            return n == 0 ? new int[] {0xFFFD, 1} : new int[] {GoUtf8.decode(b, i, n), n};
        }

        /** {rest offset} on a match, {@link #NO} on no match, {@link #BAD} on a bad pattern. */
        private static int[] matchChunk(byte[] chunk, int c, int ce, byte[] s, int si) {
            boolean failed = false;
            while (c < ce) {
                if (!failed && si >= s.length) {
                    failed = true;
                }
                int c0 = chunk[c];
                if (c0 == '[') {
                    int r = 0;
                    if (!failed) {
                        int[] rr = rune(s, si, s.length);
                        r = rr[0];
                        si += rr[1];
                    }
                    c++;
                    boolean negated = false;
                    if (c < ce && chunk[c] == '^') {
                        negated = true;
                        c++;
                    }
                    boolean match = false;
                    int nrange = 0;
                    while (true) {
                        if (c < ce && chunk[c] == ']' && nrange > 0) {
                            c++;
                            break;
                        }
                        int[] lo = getEsc(chunk, c, ce);
                        if (lo == null) {
                            return BAD;
                        }
                        int l = lo[0];
                        int h = l;
                        c = lo[1];
                        if (chunk[c] == '-') {
                            int[] hi = getEsc(chunk, c + 1, ce);
                            if (hi == null) {
                                return BAD;
                            }
                            h = hi[0];
                            c = hi[1];
                        }
                        if (l <= r && r <= h) {
                            match = true;
                        }
                        nrange++;
                    }
                    if (match == negated) {
                        failed = true;
                    }
                } else if (c0 == '?') {
                    if (!failed) {
                        if (s[si] == '/') {
                            failed = true;
                        }
                        si += rune(s, si, s.length)[1];
                    }
                    c++;
                } else {
                    if (c0 == '\\') {
                        c++;
                        if (c >= ce) {
                            return BAD;
                        }
                    }
                    if (!failed) {
                        if (chunk[c] != s[si]) {
                            failed = true;
                        }
                        si++;
                    }
                    c++;
                }
            }
            return failed ? NO : new int[] {si};
        }

        /** {rune, next offset}, or null for {@code ErrBadPattern}. */
        private static int[] getEsc(byte[] chunk, int c, int ce) {
            if (c >= ce || chunk[c] == '-' || chunk[c] == ']') {
                return null;
            }
            if (chunk[c] == '\\') {
                c++;
                if (c >= ce) {
                    return null;
                }
            }
            int n = GoUtf8.runeSize(chunk, c, ce);
            if (n == 0) {
                return null;
            }
            int r = GoUtf8.decode(chunk, c, n);
            int next = c + n;
            if (next >= ce) {
                return null;
            }
            return new int[] {r, next};
        }
    }
}
