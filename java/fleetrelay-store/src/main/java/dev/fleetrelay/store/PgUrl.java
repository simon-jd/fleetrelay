package dev.fleetrelay.store;

import java.io.IOException;
import java.net.InetAddress;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Properties;

/**
 * Converts the {@code DATABASE_URL} the Go services accept ({@code postgres://} or {@code postgresql://}, as parsed
 * by pgx {@code ParseConfig} / {@code parseURLSettings}) into a PgJDBC URL plus driver properties and pool sizing.
 *
 * <p>The authority is parsed by hand. {@link java.net.URI} rejects underscore hosts, multi-host lists and a raw
 * {@code '@'} in the password, all of which pgx accepts. Before the host list is split on commas it is checked the
 * way Go's {@code parseHost} checks a non-http URL, so {@code h1:5433,h2} is rejected. A query {@code host} replaces
 * the host list as literal names and is not split as {@code host:port}. Empty authority means {@code localhost}
 * (this port does not scan the pgx unix-socket directory). {@code PG*} environment variables, {@code .pgpass} and
 * keyword/value DSNs are not read.
 *
 * <ul>
 *   <li>user and password come from the URL user info, then from the query (percent-decoded; {@code '+'} in user
 *       info is not a space);
 *   <li>{@code sslmode}, {@code sslkey}, {@code sslcert}, {@code sslrootcert} and {@code sslpassword} are driver
 *       properties of the same name; {@code sslnegotiation} is the driver property {@code sslNegotiation};
 *   <li>{@code sslsni}, {@code krbspn}, {@code krbsrvname}, {@code passfile}, {@code service} and
 *       {@code servicefile} are rejected, as are {@code statement_cache_capacity},
 *       {@code description_cache_capacity} and {@code default_query_exec_mode};
 *   <li>{@code target_session_attrs} becomes {@code targetServerType};
 *   <li>{@code search_path} becomes {@code currentSchema}, {@code application_name} {@code ApplicationName},
 *       {@code connect_timeout} {@code connectTimeout};
 *   <li>{@code pool_max_conns}/{@code pool_min_conns} size the pool (pgxpool default max is max(4, CPUs from
 *       {@code Cpus_allowed_list}), min is 0); other {@code pool_*} settings are ignored;
 *   <li>{@code options} is merged into the driver {@code options} property; other runtime parameters are
 *       {@code -c key=value} in that property ({@code channel_binding} and {@code min_read_buffer_size} included);
 *   <li>{@code stringtype=unspecified} is always set.
 * </ul>
 *
 * A {@code jdbc:postgresql:} URL is accepted as is (with {@code stringtype=unspecified} added).
 */
public record PgUrl(String jdbcUrl, Properties properties, int maxPoolSize, int minPoolSize) {

    public PgUrl {
        Properties copy = new Properties();
        copy.putAll(properties);
        properties = copy;
    }

    /** The driver properties (a copy). */
    @Override
    public Properties properties() {
        Properties copy = new Properties();
        copy.putAll(properties);
        return copy;
    }

    public static PgUrl parse(String url) {
        if (url == null || url.isBlank()) {
            throw new IllegalArgumentException("database URL is empty");
        }
        int defaultMax = Math.max(4, cpuCount());
        Properties props = new Properties();
        props.setProperty("stringtype", "unspecified");
        if (url.startsWith("jdbc:postgresql:")) {
            return new PgUrl(url, props, defaultMax, 0);
        }
        if (!url.startsWith("postgres://") && !url.startsWith("postgresql://")) {
            throw new IllegalArgumentException("unsupported database URL scheme (want postgres:// or jdbc:postgresql:)");
        }
        int queryAt = url.indexOf('?');
        String before = queryAt < 0 ? url : url.substring(0, queryAt);
        String rawQuery = queryAt < 0 ? "" : url.substring(queryAt + 1);
        int scheme = before.indexOf("://");
        String rest = before.substring(scheme + 3);
        int slash = rest.indexOf('/');
        String authority = slash < 0 ? rest : rest.substring(0, slash);
        String path = slash < 0 ? "" : rest.substring(slash);
        String database = decodeUserinfo(trimLeft(path, '/'));

        int at = authority.lastIndexOf('@');
        String userinfo = at < 0 ? "" : authority.substring(0, at);
        String hostList = at < 0 ? authority : authority.substring(at + 1);
        if (!userinfo.isEmpty()) {
            String decoded = decodeUserinfo(userinfo);
            int colon = decoded.indexOf(':');
            props.setProperty("user", colon < 0 ? decoded : decoded.substring(0, colon));
            if (colon >= 0) {
                props.setProperty("password", decoded.substring(colon + 1));
            }
        }

        List<String> hosts = new ArrayList<>();
        List<String> ports = new ArrayList<>();
        if (hostList.isEmpty()) {
            hosts.add("localhost");
        } else {
            collectAuthority(decodeUserinfo(hostList), hosts, ports);
            if (hosts.isEmpty()) {
                hosts.add("localhost");
            }
        }

        Map<String, String> query = query(rawQuery);
        if (query.containsKey("user")) {
            props.setProperty("user", query.get("user"));
        }
        if (query.containsKey("password")) {
            props.setProperty("password", query.get("password"));
        }
        if (query.containsKey("host")) {
            hosts.clear();
            for (String token : query.get("host").split(",", -1)) {
                if (!token.isEmpty()) {
                    hosts.add(token);
                }
            }
            if (hosts.isEmpty()) {
                hosts.add("localhost");
            }
        }
        if (query.containsKey("port")) {
            ports.clear();
            for (String token : query.get("port").split(",", -1)) {
                if (!token.isEmpty()) {
                    ports.add(token);
                }
            }
        }
        for (Map.Entry<String, String> e : query.entrySet()) {
            if (e.getKey().equals("dbname") || e.getKey().equals("database")) {
                database = e.getValue();
            }
        }

        if (ports.isEmpty()) {
            ports.add("5432");
        }
        StringBuilder jdbc = new StringBuilder("jdbc:postgresql://");
        for (int i = 0; i < hosts.size(); i++) {
            if (i > 0) {
                jdbc.append(',');
            }
            String host = hosts.get(i);
            String port = Integer.toString(parsePort(i < ports.size() ? ports.get(i) : ports.get(0)));
            if (host.indexOf(':') >= 0) {
                jdbc.append('[').append(host).append(']');
            } else {
                jdbc.append(host);
            }
            jdbc.append(':').append(port);
        }
        jdbc.append('/').append(database);

        int max = defaultMax;
        int min = 0;
        StringBuilder options = new StringBuilder();
        for (Map.Entry<String, String> e : query.entrySet()) {
            String k = e.getKey();
            String v = e.getValue();
            switch (k) {
                case "host", "port", "user", "password", "database", "dbname" -> {
                    // applied above
                }
                case "sslmode", "sslkey", "sslcert", "sslrootcert", "sslpassword" -> props.setProperty(k, v);
                case "sslnegotiation" -> props.setProperty("sslNegotiation", v);
                case "sslsni", "krbspn", "krbsrvname", "passfile", "service", "servicefile",
                        "statement_cache_capacity", "description_cache_capacity", "default_query_exec_mode" ->
                        throw new IllegalArgumentException(k);
                case "target_session_attrs" -> props.setProperty("targetServerType", targetServerType(v));
                case "search_path" -> props.setProperty("currentSchema", v);
                case "application_name" -> props.setProperty("ApplicationName", v);
                case "connect_timeout" -> props.setProperty("connectTimeout", v);
                case "pool_max_conns" -> max = positive(k, v);
                case "pool_min_conns" -> min = Integer.parseInt(v);
                case "options" -> appendOption(options, v);
                default -> {
                    if (!k.startsWith("pool_")) {
                        appendOption(options, "-c " + k + "=" + v.replace(" ", "\\ "));
                    }
                }
            }
        }
        if (!options.isEmpty()) {
            props.setProperty("options", options.toString());
        }
        return new PgUrl(jdbc.toString(), props, max, min);
    }

    /**
     * pgxpool {@code max(4, runtime.NumCPU())}. Counts {@code Cpus_allowed_list} in {@code /proc/self/status}. An
     * unreadable file, a missing line or a garbage token falls back to {@link Runtime#availableProcessors()} for the
     * whole result.
     */
    static int cpuCount() {
        try {
            for (String line : Files.readAllLines(Path.of("/proc/self/status"))) {
                if (line.startsWith("Cpus_allowed_list:")) {
                    return countCpus(line.substring("Cpus_allowed_list:".length()).trim());
                }
            }
        } catch (IOException e) {
            return Runtime.getRuntime().availableProcessors();
        }
        return Runtime.getRuntime().availableProcessors();
    }

    /** {@code "0-31"} is 32 and {@code "0,2-3"} is 3. Any token that is not an integer or an inclusive range falls back. */
    static int countCpus(String list) {
        if (list == null || list.isBlank()) {
            return Runtime.getRuntime().availableProcessors();
        }
        int n = 0;
        for (String token : list.split(",")) {
            token = token.trim();
            int dash = token.indexOf('-');
            try {
                if (dash < 0) {
                    Integer.parseInt(token);
                    n += 1;
                } else {
                    int lo = Integer.parseInt(token.substring(0, dash));
                    int hi = Integer.parseInt(token.substring(dash + 1));
                    if (hi < lo || token.indexOf('-', dash + 1) >= 0) {
                        return Runtime.getRuntime().availableProcessors();
                    }
                    n += hi - lo + 1;
                }
            } catch (NumberFormatException e) {
                return Runtime.getRuntime().availableProcessors();
            }
        }
        return n == 0 ? Runtime.getRuntime().availableProcessors() : n;
    }

    private static void collectAuthority(String hostList, List<String> hosts, List<String> ports) {
        validateHostList(hostList);
        for (String token : hostList.split(",", -1)) {
            if (token.isEmpty()) {
                continue;
            }
            if (isIpOnly(token)) {
                hosts.add(trimCutset(token, "[]"));
                continue;
            }
            String[] hp = splitHostPort(token);
            if (!hp[0].isEmpty()) {
                hosts.add(hp[0]);
            }
            if (!hp[1].isEmpty()) {
                ports.add(hp[1]);
            }
        }
    }

    /** Go {@code url.parseHost} for a non-http scheme, applied to the whole host list before the comma split. */
    private static void validateHostList(String host) {
        // LastIndex, not the first '['. "[::1],[::2]" starts with '[' and still has a later bracket.
        if (host.lastIndexOf('[') > 0) {
            throw new IllegalArgumentException("invalid host: " + host);
        }
        if (host.startsWith("[")) {
            int end = host.lastIndexOf(']');
            if (end < 0) {
                throw new IllegalArgumentException("missing ']' in host: " + host);
            }
            String rest = host.substring(end + 1);
            if (!rest.isEmpty() && !colonDigits(rest)) {
                throw new IllegalArgumentException("invalid host: " + host);
            }
            return;
        }
        int colon = host.lastIndexOf(':');
        if (colon >= 0 && !colonDigits(host.substring(colon))) {
            throw new IllegalArgumentException("invalid host: " + host);
        }
    }

    /** Go {@code validOptionalPort}: {@code :} plus zero or more digits. A bare colon is an absent port. */
    private static boolean colonDigits(String s) {
        if (s.isEmpty() || s.charAt(0) != ':') {
            return false;
        }
        for (int i = 1; i < s.length(); i++) {
            if (!Character.isDigit(s.charAt(i))) {
                return false;
            }
        }
        return true;
    }

    /** pgx {@code isIPOnly}: a literal IP (brackets trimmed) or a token with no colon. No DNS lookup. */
    private static boolean isIpOnly(String host) {
        if (host.indexOf(':') < 0) {
            return true;
        }
        try {
            InetAddress.ofLiteral(trimCutset(host, "[]"));
            return true;
        } catch (IllegalArgumentException e) {
            return false;
        }
    }

    private static String[] splitHostPort(String host) {
        if (host.startsWith("[")) {
            int end = host.indexOf(']');
            if (end < 0) {
                throw new IllegalArgumentException("invalid host: " + host);
            }
            String rest = host.substring(end + 1);
            if (rest.equals(":")) {
                return new String[] {host.substring(1, end), ""};
            }
            if (!rest.startsWith(":") || rest.length() < 2) {
                throw new IllegalArgumentException("invalid host: " + host);
            }
            return new String[] {host.substring(1, end), rest.substring(1)};
        }
        int colon = host.lastIndexOf(':');
        if (colon < 0) {
            throw new IllegalArgumentException("invalid host: " + host);
        }
        // pgx SplitHostPort: a name that still contains ':' is "too many colons". A bare trailing
        // colon has an empty port and a name with no colon, so localhost: stays valid.
        String name = host.substring(0, colon);
        if (name.indexOf(':') >= 0) {
            throw new IllegalArgumentException("invalid host: " + host);
        }
        return new String[] {name, host.substring(colon + 1)};
    }

    /** pgx {@code parsePort}: {@code ParseUint} bit size 16, then reject 0. */
    private static int parsePort(String s) {
        if (s == null || s.isEmpty() || s.length() > 5) {
            throw new IllegalArgumentException("invalid port: " + s);
        }
        int n = 0;
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c < '0' || c > '9') {
                throw new IllegalArgumentException("invalid port: " + s);
            }
            n = n * 10 + (c - '0');
        }
        if (n < 1 || n > 65535) {
            throw new IllegalArgumentException("invalid port: " + s);
        }
        return n;
    }

    private static String targetServerType(String v) {
        return switch (v) {
            case "any" -> "any";
            case "read-write", "primary" -> "primary";
            case "read-only", "standby" -> "secondary";
            case "prefer-standby" -> "preferSecondary";
            default -> throw new IllegalArgumentException("target_session_attrs: " + v);
        };
    }

    private static void appendOption(StringBuilder options, String part) {
        if (part == null || part.isEmpty()) {
            return;
        }
        if (!options.isEmpty()) {
            options.append(' ');
        }
        options.append(part);
    }

    private static int positive(String key, String value) {
        int n = Integer.parseInt(value);
        if (n < 1) {
            throw new IllegalArgumentException(key + " too small: " + n);
        }
        return n;
    }

    /** Userinfo and path: {@code '+'} is not a space. Query values use {@link #query}. */
    private static String decodeUserinfo(String raw) {
        return URLDecoder.decode(raw.replace("+", "%2B"), StandardCharsets.UTF_8);
    }

    private static String trimLeft(String s, char c) {
        int i = 0;
        while (i < s.length() && s.charAt(i) == c) {
            i++;
        }
        return s.substring(i);
    }

    private static String trimCutset(String s, String cut) {
        int start = 0;
        int end = s.length();
        while (start < end && cut.indexOf(s.charAt(start)) >= 0) {
            start++;
        }
        while (end > start && cut.indexOf(s.charAt(end - 1)) >= 0) {
            end--;
        }
        return s.substring(start, end);
    }

    private static Map<String, String> query(String raw) {
        Map<String, String> out = new LinkedHashMap<>();
        if (raw == null || raw.isEmpty()) {
            return out;
        }
        for (String pair : raw.split("&", -1)) {
            if (pair.isEmpty()) {
                continue;
            }
            int eq = pair.indexOf('=');
            String k = URLDecoder.decode(eq < 0 ? pair : pair.substring(0, eq), StandardCharsets.UTF_8);
            String v = eq < 0 ? "" : URLDecoder.decode(pair.substring(eq + 1), StandardCharsets.UTF_8);
            out.remove(k);
            out.put(k, v);
        }
        return out;
    }
}
