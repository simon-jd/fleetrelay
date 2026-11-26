package dev.fleetrelay.store;

import java.net.URI;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Properties;

/**
 * Converts the {@code DATABASE_URL} the Go services accept ({@code postgres://} or {@code postgresql://} URL, as
 * parsed by pgxpool) into a PgJDBC URL plus driver properties and pool sizing.
 *
 * <ul>
 *   <li>user and password come from the URL user info (percent-decoded);
 *   <li>{@code sslmode} is passed through (PgJDBC accepts the libpq values);
 *   <li>{@code search_path} becomes {@code currentSchema}, {@code application_name} {@code ApplicationName},
 *       {@code connect_timeout} {@code connectTimeout};
 *   <li>{@code pool_max_conns}/{@code pool_min_conns} size the pool (pgxpool defaults: max(4, CPUs) and 0); other
 *       {@code pool_*} settings are ignored;
 *   <li>any other parameter is a server runtime parameter (pgx sends it in the startup message) and is passed as
 *       {@code options=-c key=value};
 *   <li>{@code stringtype=unspecified} is always set, so string parameters are typed by PostgreSQL the way pgx lets
 *       the server infer them (uuid, jsonb, text).
 * </ul>
 *
 * A {@code jdbc:postgresql:} URL is accepted as is (with {@code stringtype=unspecified} added). libpq keyword/value
 * strings ({@code host=... dbname=...}) and {@code PG*} environment defaults are not supported.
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
        int defaultMax = Math.max(4, Runtime.getRuntime().availableProcessors());
        Properties props = new Properties();
        props.setProperty("stringtype", "unspecified");
        if (url.startsWith("jdbc:postgresql:")) {
            return new PgUrl(url, props, defaultMax, 0);
        }
        if (!url.startsWith("postgres://") && !url.startsWith("postgresql://")) {
            throw new IllegalArgumentException("unsupported database URL scheme (want postgres:// or jdbc:postgresql:)");
        }
        URI uri = URI.create(url);
        String host = uri.getHost() == null ? "localhost" : uri.getHost();
        int port = uri.getPort() < 0 ? 5432 : uri.getPort();
        String path = uri.getPath() == null ? "" : uri.getPath();
        String database = path.startsWith("/") ? path.substring(1) : path;
        if (uri.getUserInfo() != null) {
            String info = uri.getUserInfo();
            int colon = info.indexOf(':');
            props.setProperty("user", colon < 0 ? info : info.substring(0, colon));
            if (colon >= 0) {
                props.setProperty("password", info.substring(colon + 1));
            }
        }
        int max = defaultMax;
        int min = 0;
        StringBuilder options = new StringBuilder();
        for (Map.Entry<String, String> e : query(uri.getRawQuery()).entrySet()) {
            String k = e.getKey();
            String v = e.getValue();
            switch (k) {
                case "sslmode" -> props.setProperty("sslmode", v);
                case "search_path" -> props.setProperty("currentSchema", v);
                case "application_name" -> props.setProperty("ApplicationName", v);
                case "connect_timeout" -> props.setProperty("connectTimeout", v);
                case "pool_max_conns" -> max = positive(k, v);
                case "pool_min_conns" -> min = Integer.parseInt(v);
                default -> {
                    if (!k.startsWith("pool_")) {
                        if (!options.isEmpty()) {
                            options.append(' ');
                        }
                        options.append("-c ").append(k).append('=').append(v.replace(" ", "\\ "));
                    }
                }
            }
        }
        if (!options.isEmpty()) {
            props.setProperty("options", options.toString());
        }
        String hostPart = host.contains(":") && !host.startsWith("[") ? "[" + host + "]" : host;
        return new PgUrl("jdbc:postgresql://" + hostPart + ":" + port + "/" + database, props, max, min);
    }

    private static int positive(String key, String value) {
        int n = Integer.parseInt(value);
        if (n < 1) {
            throw new IllegalArgumentException(key + " too small: " + n);
        }
        return n;
    }

    private static Map<String, String> query(String raw) {
        Map<String, String> out = new LinkedHashMap<>();
        if (raw == null || raw.isEmpty()) {
            return out;
        }
        for (String pair : raw.split("&")) {
            if (pair.isEmpty()) {
                continue;
            }
            int eq = pair.indexOf('=');
            String k = URLDecoder.decode(eq < 0 ? pair : pair.substring(0, eq), StandardCharsets.UTF_8);
            String v = eq < 0 ? "" : URLDecoder.decode(pair.substring(eq + 1), StandardCharsets.UTF_8);
            out.put(k, v);
        }
        return out;
    }
}
