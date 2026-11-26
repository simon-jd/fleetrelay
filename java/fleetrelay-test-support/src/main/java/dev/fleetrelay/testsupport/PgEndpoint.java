package dev.fleetrelay.testsupport;

import java.net.URI;
import java.net.URISyntaxException;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.testcontainers.postgresql.PostgreSQLContainer;

/**
 * A reachable PostgreSQL server plus the {@code postgres://} URL shape {@code PgUrl} accepts. The container path
 * keeps {@code sslmode=disable} on that URL. JDBC itself gets {@code stringtype=unspecified} and, for the schema
 * pool, {@code currentSchema}.
 */
final class PgEndpoint {

    final String jdbcUrl;
    final String user;
    final String password;
    private final Properties properties;

    String property(String key) {
        return properties.getProperty(key);
    }
    private final String baseDsn;

    private PgEndpoint(String jdbcUrl, String user, String password, Properties properties, String baseDsn) {
        this.jdbcUrl = jdbcUrl;
        this.user = user;
        this.password = password;
        this.properties = properties;
        this.baseDsn = baseDsn;
    }

    static PgEndpoint parse(String dsn) {
        if (dsn == null || dsn.isBlank()) {
            throw new IllegalArgumentException("database URL is empty");
        }
        if (!dsn.startsWith("postgres://") && !dsn.startsWith("postgresql://")) {
            throw new IllegalArgumentException("unsupported database URL scheme (want postgres:// or postgresql://)");
        }
        URI uri = URI.create(dsn);
        String host = uri.getHost() == null ? "localhost" : uri.getHost();
        int port = uri.getPort() < 0 ? 5432 : uri.getPort();
        String path = uri.getPath() == null ? "" : uri.getPath();
        String database = path.startsWith("/") ? path.substring(1) : path;
        if (database.isEmpty()) {
            throw new IllegalArgumentException("database URL has no database name");
        }
        String user = null;
        String password = null;
        if (uri.getUserInfo() != null) {
            String info = uri.getUserInfo();
            int colon = info.indexOf(':');
            user = colon < 0 ? info : info.substring(0, colon);
            if (colon >= 0) {
                password = info.substring(colon + 1);
            }
        }
        Properties props = new Properties();
        for (Map.Entry<String, String> e : query(uri.getRawQuery()).entrySet()) {
            switch (e.getKey()) {
                case "sslmode" -> props.setProperty("sslmode", e.getValue());
                case "connect_timeout" -> props.setProperty("connectTimeout", e.getValue());
                default -> {
                    // search_path and pool_* stay on the postgres:// URL. PostgresStore.open maps them.
                }
            }
        }
        String hostPart = host.contains(":") && !host.startsWith("[") ? "[" + host + "]" : host;
        String jdbc = "jdbc:postgresql://" + hostPart + ":" + port + "/" + database;
        return new PgEndpoint(jdbc, user, password, props, dsn);
    }

    static PgEndpoint fromContainer(PostgreSQLContainer container) {
        String user = container.getUsername();
        String password = container.getPassword();
        String host = container.getHost();
        int port = container.getMappedPort(5432);
        String database = container.getDatabaseName();
        String base = "postgres://" + encodeUserInfo(user) + ":" + encodeUserInfo(password) + "@" + bracket(host)
                + ":" + port + "/" + encodeUserInfo(database) + "?sslmode=disable";
        return new PgEndpoint(container.getJdbcUrl(), user, password, new Properties(), base);
    }

    DriverManagerDataSource adminDataSource() {
        return dataSource(null);
    }

    DriverManagerDataSource poolDataSource(String schema) {
        return dataSource(schema);
    }

    String dsn(String schema) {
        return withSearchPath(baseDsn, schema);
    }

    /**
     * Go's {@code url.Parse} plus {@code Query().Set("search_path", schema)} and {@code Encode} (keys sorted, space
     * as {@code +}).
     */
    static String withSearchPath(String dsn, String schema) {
        URI uri = URI.create(dsn);
        Map<String, String> query = query(uri.getRawQuery());
        query.put("search_path", schema);
        List<String> keys = new ArrayList<>(query.keySet());
        Collections.sort(keys);
        StringBuilder encoded = new StringBuilder();
        for (String key : keys) {
            if (!encoded.isEmpty()) {
                encoded.append('&');
            }
            encoded.append(encodeQuery(key)).append('=').append(encodeQuery(query.get(key)));
        }
        try {
            URI base = new URI(uri.getScheme(), uri.getUserInfo(), uri.getHost(), uri.getPort(), uri.getPath(),
                    null, null);
            return base.toASCIIString() + "?" + encoded;
        } catch (URISyntaxException e) {
            throw new IllegalArgumentException(dsn, e);
        }
    }

    private DriverManagerDataSource dataSource(String schema) {
        DriverManagerDataSource ds = new DriverManagerDataSource();
        ds.setUrl(jdbcUrl);
        if (user != null) {
            ds.setUsername(user);
        }
        if (password != null) {
            ds.setPassword(password);
        }
        Properties props = new Properties();
        props.putAll(properties);
        props.setProperty("stringtype", "unspecified");
        if (schema != null) {
            props.setProperty("currentSchema", schema);
        }
        ds.setConnectionProperties(props);
        return ds;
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
            String k = decode(eq < 0 ? pair : pair.substring(0, eq));
            String v = eq < 0 ? "" : decode(pair.substring(eq + 1));
            out.put(k, v);
        }
        return out;
    }

    private static String decode(String value) {
        return URLDecoder.decode(value, StandardCharsets.UTF_8);
    }

    static String encodeUserInfo(String raw) {
        return percentEncode(raw, false);
    }

    private static String encodeQuery(String raw) {
        return percentEncode(raw, true);
    }

    private static String percentEncode(String raw, boolean querySpace) {
        StringBuilder sb = new StringBuilder();
        for (byte b : raw.getBytes(StandardCharsets.UTF_8)) {
            int c = b & 0xff;
            if (isUnreserved(c)) {
                sb.append((char) c);
            } else if (querySpace && c == ' ') {
                sb.append('+');
            } else {
                sb.append(String.format("%%%02X", c));
            }
        }
        return sb.toString();
    }

    private static boolean isUnreserved(int c) {
        return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-' || c == '_'
                || c == '.' || c == '~';
    }

    private static String bracket(String host) {
        if (host.contains(":") && !host.startsWith("[")) {
            return "[" + host + "]";
        }
        return host;
    }
}
