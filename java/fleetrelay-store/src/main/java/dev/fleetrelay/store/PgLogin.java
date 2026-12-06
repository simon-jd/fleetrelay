package dev.fleetrelay.store;

import java.io.IOException;
import java.io.InputStream;
import java.lang.reflect.InvocationTargetException;
import java.net.URL;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.sql.SQLTimeoutException;
import java.util.Collections;
import java.util.List;
import java.util.Properties;
import java.util.regex.Pattern;
import org.postgresql.Driver;
import org.postgresql.jdbc.SslMode;
import org.postgresql.jdbcurlresolver.PgServiceConfParser;
import org.postgresql.util.URLCoder;

/**
 * The one login-option policy for a pooled connection and for {@link DispatcherLeadership#tryAcquire}. Driver
 * precedence is URL, then connection properties, then the service file, then classpath
 * {@code org/postgresql/driverconfig.properties}. {@link Driver#parseURL} omits that last layer, so this seeds it
 * the way the driver does: {@code user.name} when set, then each classpath resource from last to first, as the parent
 * of a fresh {@link Properties}. Flattening those defaults with {@code putAll} would put them above the service.
 *
 * <p>The public URL and the pool configuration keep their original options. The driver-only URL gets a canonical
 * {@code loginTimeout} (and {@code connectExecutor}, when the store's virtual executor is on) appended after any
 * duplicate, so a raw JDBC option cannot outrank the store. Nothing here logs the assembled properties.
 */
final class PgLogin {

    // pgJDBC handles the last service=name option, and URL-decodes its value.
    private static final Pattern NAMED_SERVICE = Pattern.compile("(?:^|&)service=([^&]*)");
    static final String PGX_HOST = "dev.fleetrelay.store=pgxHost";

    /** Keep the service's explicit fields separate from the defaults used to calculate the store bounds. */
    private static final class ServiceOptions extends Properties {
        final Properties service;
        final String url;

        ServiceOptions(Properties resolved, Properties service, String url) {
            super(resolved);
            this.service = service;
            this.url = url;
        }
    }

    private PgLogin() {}

    /** Effective driver properties: classpath defaults, then {@code caller}, then the URL. */
    static Properties effective(String url, Properties caller) throws SQLException {
        return effective(url, caller, classpathDefaults());
    }

    private static Properties classpathDefaults() throws SQLException {
        Properties defaults = new Properties();
        String userName = System.getProperty("user.name");
        if (userName != null) {
            defaults.setProperty("user", userName);
        }
        try {
            ClassLoader loader = Driver.class.getClassLoader();
            if (loader == null) {
                loader = ClassLoader.getSystemClassLoader();
            }
            if (loader != null) {
                List<URL> configs = Collections.list(
                        loader.getResources("org/postgresql/driverconfig.properties"));
                for (URL config : configs.reversed()) {
                    try (InputStream in = config.openStream()) {
                        defaults.load(in);
                    }
                }
            }
        } catch (IOException e) {
            throw new SQLException("loading JDBC defaults", e);
        }
        return defaults;
    }

    private static Properties effective(String url, Properties caller, Properties defaults) throws SQLException {
        Properties properties = new Properties(defaults);
        for (String key : caller.stringPropertyNames()) {
            properties.setProperty(key, caller.getProperty(key));
        }
        // The store ceiling is applied on the driver-only URL. A JDBC or classpath default may be shorter.
        if (caller.getProperty("loginTimeout") != null) {
            properties.remove("loginTimeout");
        }
        int query = url.indexOf('?');
        if (query >= 0) {
            String options = url.substring(query + 1);
            var selectors = NAMED_SERVICE.matcher(options);
            if (selectors.find()) {
                String name;
                try {
                    do {
                        name = URLCoder.decode(selectors.group(1));
                    } while (selectors.find());
                } catch (IllegalArgumentException e) {
                    throw new SQLException("invalid PostgreSQL URL", e);
                }
                Properties service = PgServiceConfParser.getServiceProperties(name);
                if (service == null) {
                    throw new SQLException("invalid PostgreSQL URL");
                }
                String remaining = selectors.replaceAll("");
                String plain = url.substring(0, query) + (remaining.isEmpty() ? "" : "?" + remaining);
                service.forEach(properties::putIfAbsent);
                return new ServiceOptions(parse(plain, properties), service, plain);
            }
        }
        return parse(url, properties);
    }

    private static Properties parse(String url, Properties properties) throws SQLException {
        Properties parsed = Driver.parseURL(url, properties);
        if (parsed == null) {
            throw new SQLException("invalid PostgreSQL URL");
        }
        return parsed;
    }

    /** Appends {@code name=value}, choosing {@code ?} or {@code &}. */
    static String param(String url, String name, String value) {
        return url + (url.contains("?") ? "&" : "?") + name + "=" + value;
    }

    /**
     * The URL pgjdbc connects with. A positive store {@code loginTimeout} is the ceiling. A shorter positive JDBC
     * value, read as pgjdbc reads it ({@code (long) (floatSeconds * 1000)}), replaces it. An invalid value uses
     * {@link DriverManager#getLoginTimeout()} when that is positive, still under the ceiling. Zero, negative and
     * non-finite user values cannot lift the ceiling. A ceiling below one driver millisecond fails before any dial.
     * When {@code caller} names {@link PgConnectExecutor}, that class is appended too. The caller supplies a fresh
     * properties object for this physical connection. It and the returned URL go together to the driver.
     */
    static String url(String url, Properties caller, Properties effective) throws SQLException {
        String cap = caller.getProperty("loginTimeout");
        String pgxHost = caller.getProperty("PGHOST");
        boolean virtualConnect = PgConnectExecutor.class.getName().equals(caller.getProperty("connectExecutor"));
        String bounded = url;
        if (effective instanceof ServiceOptions options) {
            // The physical driver's own defaults still apply beneath the explicit service fields.
            options.service.forEach(caller::putIfAbsent);
            bounded = options.url;
        }
        if (pgxHost != null && ("[" + pgxHost + "]").equals(effective.getProperty("PGHOST"))) {
            if (caller.getProperty("sslmode") != null && SslMode.of(effective) == SslMode.VERIFY_FULL) {
                // pgx supplied the mode, so HostSpec can carry its original spelling before any factory runs.
                bounded = param(bounded, "PGHOST", URLCoder.encode(pgxHost));
            } else if (caller.getProperty("sslmode") == null) {
                // Only the physical driver knows an implicit mode. Keep its address and pass the original name
                // to our verifier if that driver subsequently selects verify-full.
                caller.setProperty(PGX_HOST, pgxHost);
            }
        }
        if (cap != null) {
            double seconds = Double.parseDouble(cap);
            if (!(seconds >= 0.001) || Double.isInfinite(seconds)) {
                throw new SQLTimeoutException("login bound below one driver millisecond");
            }
            String chosen = cap;
            String requested = effective.getProperty("loginTimeout");
            if (requested != null) {
                chosen = shorter(requested, seconds, chosen);
            }
            bounded = param(bounded, "loginTimeout", chosen);
        }
        if (virtualConnect) {
            bounded = param(bounded, "connectExecutor", PgConnectExecutor.class.getName());
        }
        return bounded;
    }

    /** Keep the dedicated driver's native socket factory and the live properties it passes to that factory. */
    static Connection connectDedicated(String jdbcUrl, Properties call) throws SQLException {
        // The store reads current defaults for its bounds. Keep endpoint defaults together for parseURL,
        // but let the registered driver's own cache supply the factory if no higher layer chooses one.
        Properties defaults = classpathDefaults();
        defaults.remove("socketFactory");
        Properties options = effective(jdbcUrl, call, defaults);
        String bounded = url(jdbcUrl, call, options);
        // A service-free URL selects the registered PostgreSQL driver without reopening a named service.
        java.sql.Driver driver = DriverManager.getDriver("jdbc:postgresql:///");
        String factory = options.getProperty("socketFactory");
        if (factory == null) {
            factory = cachedDefaults(driver).getProperty("socketFactory");
        }
        if (factory != null) {
            call.setProperty(PgTransportFactory.ORIGINAL, factory);
        } else {
            call.remove(PgTransportFactory.ORIGINAL);
        }
        call.setProperty(PgTransportFactory.DEDICATED, "true");
        bounded = param(bounded, "socketFactory", PgTransportFactory.class.getName());
        return driver.connect(bounded, call);
    }

    /**
     * The pinned driver has no public accessor for its instance defaults. getPropertyInfo omits them.
     * Invoke its synchronized loader so a previous login and a simultaneous first login see the same defaults.
     */
    private static Properties cachedDefaults(java.sql.Driver driver) throws SQLException {
        try {
            var getter = Driver.class.getDeclaredMethod("getDefaultProperties");
            if (!(driver instanceof Driver) || !getter.trySetAccessible()) {
                throw new SQLException("cannot access PostgreSQL driver defaults");
            }
            return (Properties) getter.invoke(driver);
        } catch (ReflectiveOperationException e) {
            Throwable cause = e instanceof InvocationTargetException failure ? failure.getCause() : e;
            throw new SQLException("loading PostgreSQL driver defaults", cause);
        }
    }

    /** The caller's original text when it is a shorter positive finite timeout; otherwise {@code chosen}. */
    private static String shorter(String requested, double seconds, String chosen) {
        try {
            float value = Float.parseFloat(requested);
            long millis = (long) (value * 1000f);
            if (Float.isFinite(value) && millis > 0 && value < seconds) {
                return requested;
            }
            return chosen;
        } catch (NumberFormatException invalid) {
            int fallback = DriverManager.getLoginTimeout();
            if (fallback > 0 && fallback < seconds) {
                return Integer.toString(fallback);
            }
            return chosen;
        }
    }
}
