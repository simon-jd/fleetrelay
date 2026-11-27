package dev.fleetrelay.runtime;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeSet;

/**
 * Go 1.22 {@code ServeMux} decisions: exact and wildcard paths, HEAD via GET,
 * 405, 404, and 307 redirects. No host patterns and no {@code httpmuxgo121}.
 */
public final class GoMux {

    public enum Kind {
        MATCH,
        REDIRECT,
        NOT_FOUND,
        METHOD_NOT_ALLOWED
    }

    public static final class Decision {
        public final Kind kind;
        public final String pattern;
        public final String allow;
        public final String location;

        private Decision(Kind kind, String pattern, String allow, String location) {
            this.kind = kind;
            this.pattern = pattern == null ? "" : pattern;
            this.allow = allow == null ? "" : allow;
            this.location = location == null ? "" : location;
        }
    }

    private final Node tree = new Node();

    private GoMux() {}

    public static Builder builder() {
        return new Builder();
    }

    public Decision decide(String method, String escapedPath, String rawQuery) {
        String escaped = escapedPath == null || escapedPath.isEmpty() ? "/" : escapedPath;
        String cleaned = cleanPath(escaped);
        Found found = matchOrRedirect(method, cleaned, escaped, rawQuery);
        if (found.redirect != null) {
            return new Decision(Kind.REDIRECT, found.pattern, "", found.redirect);
        }
        if (!cleaned.equals(escaped)) {
            String pattern = found.node == null ? "" : found.node.pattern.original;
            return new Decision(Kind.REDIRECT, pattern, "", urlString(cleaned, rawQuery));
        }
        if (found.node == null) {
            String allow = String.join(", ", matchingMethods(cleaned));
            if (!allow.isEmpty()) {
                return new Decision(Kind.METHOD_NOT_ALLOWED, "", allow, "");
            }
            return new Decision(Kind.NOT_FOUND, "", "", "");
        }
        return new Decision(Kind.MATCH, found.node.pattern.original, "", "");
    }

    private Found matchOrRedirect(String method, String path, String originalEscaped, String rawQuery) {
        Node node = tree.match(method, path);
        if (!exactMatch(node, path) && !path.endsWith("/") && !path.isEmpty()) {
            String slashed = path + "/";
            Node node2 = tree.match(method, slashed);
            if (exactMatch(node2, slashed)) {
                String decoded = pathUnescape(originalEscaped);
                String location = urlString(cleanPath(decoded) + "/", rawQuery);
                String pattern = node2.pattern == null ? "" : node2.pattern.original;
                return new Found(node2, pattern, location);
            }
        }
        return new Found(node, node == null || node.pattern == null ? "" : node.pattern.original, null);
    }

    private List<String> matchingMethods(String path) {
        TreeSet<String> methods = new TreeSet<>();
        tree.matchingMethods(path, methods);
        if (!path.endsWith("/")) {
            tree.matchingMethods(path + "/", methods);
        }
        if (methods.contains("GET")) {
            methods.add("HEAD");
        }
        return List.copyOf(methods);
    }

    private static boolean exactMatch(Node node, String path) {
        if (node == null || node.pattern == null) {
            return false;
        }
        Segment last = node.pattern.segments.get(node.pattern.segments.size() - 1);
        if (!last.multi) {
            return true;
        }
        if (!path.isEmpty() && path.charAt(path.length() - 1) != '/') {
            return false;
        }
        int slashes = 0;
        for (int i = 0; i < path.length(); i++) {
            if (path.charAt(i) == '/') {
                slashes++;
            }
        }
        return node.pattern.segments.size() == slashes;
    }

    public static final class Builder {
        private final List<String> patterns = new ArrayList<>();

        public Builder handle(String pattern) {
            patterns.add(pattern);
            return this;
        }

        public GoMux build() {
            GoMux mux = new GoMux();
            for (String pattern : patterns) {
                mux.register(pattern);
            }
            return mux;
        }
    }

    private void register(String text) {
        Pattern pattern = Pattern.parse(text);
        Node node = tree.addChild("");
        if (!pattern.method.isEmpty()) {
            node = node.addChild(pattern.method);
        } else {
            node = node.addChild("");
        }
        node.addSegments(pattern.segments, 0, pattern);
    }

    private static final class Found {
        private final Node node;
        private final String pattern;
        private final String redirect;

        private Found(Node node, String pattern, String redirect) {
            this.node = node;
            this.pattern = pattern;
            this.redirect = redirect;
        }
    }

    private static final class Node {
        private Pattern pattern;
        private final Map<String, Node> children = new LinkedHashMap<>();
        private Node emptyChild;
        private Node multiChild;

        private Node addChild(String key) {
            if (key.isEmpty()) {
                if (emptyChild == null) {
                    emptyChild = new Node();
                }
                return emptyChild;
            }
            return children.computeIfAbsent(key, ignored -> new Node());
        }

        private Node findChild(String key) {
            if (key.isEmpty()) {
                return emptyChild;
            }
            return children.get(key);
        }

        private void addSegments(List<Segment> segments, int index, Pattern pattern) {
            if (index == segments.size()) {
                if (this.pattern != null) {
                    throw new IllegalArgumentException("conflicting pattern " + pattern.original);
                }
                this.pattern = pattern;
                return;
            }
            Segment segment = segments.get(index);
            if (segment.multi) {
                if (index != segments.size() - 1) {
                    throw new IllegalArgumentException("multi wildcard not last");
                }
                if (multiChild == null) {
                    multiChild = new Node();
                }
                multiChild.addSegments(segments, index + 1, pattern);
                return;
            }
            if (segment.wild) {
                addChild("").addSegments(segments, index + 1, pattern);
                return;
            }
            addChild(segment.text).addSegments(segments, index + 1, pattern);
        }

        private Node match(String method, String path) {
            Node host = emptyChild;
            if (host == null) {
                return null;
            }
            Node exact = host.findChild(method);
            Node matched = exact == null ? null : exact.matchPath(path, new ArrayList<>());
            if (matched != null) {
                return matched;
            }
            if ("HEAD".equals(method)) {
                Node get = host.findChild("GET");
                matched = get == null ? null : get.matchPath(path, new ArrayList<>());
                if (matched != null) {
                    return matched;
                }
            }
            Node any = host.emptyChild;
            return any == null ? null : any.matchPath(path, new ArrayList<>());
        }

        private Node matchPath(String path, List<String> matches) {
            if (path.isEmpty()) {
                return pattern == null ? null : this;
            }
            Seg split = firstSegment(path);
            Node literal = findChild(split.segment);
            if (literal != null) {
                Node matched = literal.matchPath(split.rest, matches);
                if (matched != null) {
                    return matched;
                }
            }
            if (!"/".equals(split.segment) && emptyChild != null) {
                List<String> wild = new ArrayList<>(matches);
                wild.add(split.segment);
                Node matched = emptyChild.matchPath(split.rest, wild);
                if (matched != null) {
                    return matched;
                }
            }
            if (multiChild != null) {
                return multiChild;
            }
            return null;
        }

        private void matchingMethods(String path, TreeSet<String> methods) {
            if (emptyChild == null) {
                return;
            }
            for (Map.Entry<String, Node> entry : emptyChild.children.entrySet()) {
                if (entry.getValue().matchPath(path, new ArrayList<>()) != null) {
                    methods.add(entry.getKey());
                }
            }
        }
    }

    private record Seg(String segment, String rest) {}

    private static Seg firstSegment(String path) {
        if ("/".equals(path)) {
            return new Seg("/", "");
        }
        String body = path.substring(1);
        int slash = body.indexOf('/');
        if (slash < 0) {
            return new Seg(pathUnescape(body), "");
        }
        return new Seg(pathUnescape(body.substring(0, slash)), body.substring(slash));
    }

    private static final class Segment {
        private final String text;
        private final boolean wild;
        private final boolean multi;

        private Segment(String text, boolean wild, boolean multi) {
            this.text = text;
            this.wild = wild;
            this.multi = multi;
        }
    }

    private static final class Pattern {
        private final String original;
        private final String method;
        private final List<Segment> segments;

        private Pattern(String original, String method, List<Segment> segments) {
            this.original = original;
            this.method = method;
            this.segments = segments;
        }

        private static Pattern parse(String text) {
            if (text == null || text.isEmpty()) {
                throw new IllegalArgumentException("empty pattern");
            }
            String method = "";
            String rest = text;
            int space = indexOfWs(text);
            if (space >= 0) {
                method = text.substring(0, space);
                rest = text.substring(space + 1).stripLeading();
                if (!validMethod(method)) {
                    throw new IllegalArgumentException("invalid method \"" + method + "\"");
                }
            }
            int slash = rest.indexOf('/');
            if (slash < 0) {
                throw new IllegalArgumentException("host/path missing /");
            }
            if (rest.substring(0, slash).indexOf('{') >= 0) {
                throw new IllegalArgumentException("host contains '{' (missing initial '/'?)");
            }
            String path = rest.substring(slash);
            if (!method.isEmpty() && !"CONNECT".equals(method) && !path.equals(cleanPath(path))) {
                throw new IllegalArgumentException("non-CONNECT pattern with unclean path can never match");
            }
            List<Segment> segments = new ArrayList<>();
            while (!path.isEmpty()) {
                path = path.substring(1);
                if (path.isEmpty()) {
                    segments.add(new Segment("", true, true));
                    break;
                }
                int next = path.indexOf('/');
                String seg = next < 0 ? path : path.substring(0, next);
                path = next < 0 ? "" : path.substring(next);
                if (seg.indexOf('{') < 0) {
                    segments.add(new Segment(pathUnescape(seg), false, false));
                    continue;
                }
                if (!seg.startsWith("{") || !seg.endsWith("}")) {
                    throw new IllegalArgumentException("bad wildcard segment");
                }
                String name = seg.substring(1, seg.length() - 1);
                if ("$".equals(name)) {
                    if (!path.isEmpty()) {
                        throw new IllegalArgumentException("{$} not at end");
                    }
                    segments.add(new Segment("/", false, false));
                    break;
                }
                boolean multi = name.endsWith("...");
                if (multi) {
                    name = name.substring(0, name.length() - 3);
                    if (!path.isEmpty()) {
                        throw new IllegalArgumentException("{...} wildcard not at end");
                    }
                }
                if (name.isEmpty() || !validWildcard(name)) {
                    throw new IllegalArgumentException("bad wildcard name \"" + name + "\"");
                }
                segments.add(new Segment(name, true, multi));
            }
            return new Pattern(text, method, segments);
        }
    }

    private static int indexOfWs(String text) {
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (c == ' ' || c == '\t') {
                return i;
            }
        }
        return -1;
    }

    private static boolean validMethod(String method) {
        if (method.isEmpty()) {
            return false;
        }
        for (int i = 0; i < method.length(); i++) {
            char c = method.charAt(i);
            if (c <= ' ' || c >= 127) {
                return false;
            }
        }
        return true;
    }

    private static boolean validWildcard(String name) {
        for (int i = 0; i < name.length(); i++) {
            char c = name.charAt(i);
            boolean letter = Character.isLetter(c) || c == '_';
            if (i == 0 && !letter) {
                return false;
            }
            if (!letter && !Character.isDigit(c)) {
                return false;
            }
        }
        return true;
    }

    static String cleanPath(String path) {
        if (path.isEmpty()) {
            return "/";
        }
        if (path.charAt(0) != '/') {
            path = "/" + path;
        }
        String cleaned = pathClean(path);
        if (path.charAt(path.length() - 1) == '/' && !"/".equals(cleaned)) {
            if (path.length() == cleaned.length() + 1 && path.startsWith(cleaned)) {
                return path;
            }
            return cleaned + "/";
        }
        return cleaned;
    }

    private static String pathClean(String path) {
        int n = path.length();
        if (n == 0) {
            return ".";
        }
        boolean rooted = path.charAt(0) == '/';
        StringBuilder out = new StringBuilder(n);
        int r = 0;
        int dotdot = 0;
        if (rooted) {
            out.append('/');
            r = 1;
            dotdot = 1;
        }
        while (r < n) {
            if (path.charAt(r) == '/') {
                r++;
            } else if (path.charAt(r) == '.' && (r + 1 == n || path.charAt(r + 1) == '/')) {
                r++;
            } else if (path.charAt(r) == '.' && r + 1 < n && path.charAt(r + 1) == '.'
                    && (r + 2 == n || path.charAt(r + 2) == '/')) {
                r += 2;
                int w = out.length();
                if (w > dotdot) {
                    w--;
                    while (w > dotdot && out.charAt(w) != '/') {
                        w--;
                    }
                    out.setLength(w);
                }
            } else {
                if ((rooted && out.length() != 1) || (!rooted && out.length() != 0)) {
                    out.append('/');
                }
                while (r < n && path.charAt(r) != '/') {
                    out.append(path.charAt(r));
                    r++;
                }
            }
        }
        if (out.length() == 0) {
            return ".";
        }
        return out.toString();
    }

    static String pathUnescape(String value) {
        int percent = 0;
        for (int i = 0; i < value.length(); i++) {
            if (value.charAt(i) != '%') {
                continue;
            }
            if (i + 2 >= value.length() || !isHex(value.charAt(i + 1)) || !isHex(value.charAt(i + 2))) {
                return value;
            }
            percent++;
            i += 2;
        }
        if (percent == 0) {
            return value;
        }
        byte[] out = new byte[value.length() - 2 * percent];
        int w = 0;
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            if (c == '%') {
                out[w++] = (byte) ((unhex(value.charAt(i + 1)) << 4) | unhex(value.charAt(i + 2)));
                i += 2;
            } else {
                out[w++] = (byte) c;
            }
        }
        return new String(out, java.nio.charset.StandardCharsets.ISO_8859_1);
    }

    private static String urlString(String path, String rawQuery) {
        String escaped = escapePath(path);
        if (rawQuery == null || rawQuery.isEmpty()) {
            return escaped;
        }
        return escaped + "?" + rawQuery;
    }

    private static String escapePath(String path) {
        StringBuilder out = null;
        for (int i = 0; i < path.length(); i++) {
            char c = path.charAt(i);
            if (c > 255) {
                throw new IllegalArgumentException("non-latin1 path");
            }
            if (!shouldEscape((byte) c)) {
                if (out != null) {
                    out.append(c);
                }
                continue;
            }
            if (out == null) {
                out = new StringBuilder(path.length() + 8);
                out.append(path, 0, i);
            }
            out.append('%');
            out.append(Character.toUpperCase(Character.forDigit((c >> 4) & 0xf, 16)));
            out.append(Character.toUpperCase(Character.forDigit(c & 0xf, 16)));
        }
        return out == null ? path : out.toString();
    }

    private static boolean shouldEscape(byte value) {
        int c = value & 0xff;
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) {
            return false;
        }
        if (c == '-' || c == '_' || c == '.' || c == '~') {
            return false;
        }
        return switch (c) {
            case '$', '&', '+', ',', '/', ':', ';', '=', '@' -> false;
            default -> true;
        };
    }

    private static boolean isHex(char c) {
        return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
    }

    private static int unhex(char c) {
        if (c >= '0' && c <= '9') {
            return c - '0';
        }
        if (c >= 'a' && c <= 'f') {
            return c - 'a' + 10;
        }
        return c - 'A' + 10;
    }
}
