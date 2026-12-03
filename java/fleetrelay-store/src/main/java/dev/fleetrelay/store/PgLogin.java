package dev.fleetrelay.store;

import java.io.IOException;
import java.io.InputStream;
import java.net.URL;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.sql.SQLTimeoutException;
import java.util.Collections;
import java.util.List;
import java.util.Properties;
import org.postgresql.Driver;

/**
 * The one login-option policy for a pooled connection and for {@link DispatcherLeadership#tryAcquire}. Driver
 * precedence is URL, then connection properties, then the service file, then classpath
 * {@code org/postgresql/driverconfig.properties}. {@link Driver#parseURL} omits that last layer, so this seeds it
 * the way the driver does: {@code user.name} when set, then each classpath resource from last to first, as the parent
 * of a fresh {@link Properties}. Flattening those defaults with {@code putAll} would put them above the service.
 *
 * <p>The public URL and the caller's properties stay as they were. The driver-only URL gets a canonical
 * {@code loginTimeout} (and {@code connectExecutor}, when the store's virtual executor is on) appended after any
 * duplicate, so a raw JDBC option cannot outrank the store. Nothing here logs the assembled properties.
 */
final class PgLogin {

    private PgLogin() {}

    /** Effective driver properties: classpath defaults, then {@code caller}, then the URL. */
    static Properties effective(String url, Properties caller) throws SQLException {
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
        Properties properties = new Properties(defaults);
        for (String key : caller.stringPropertyNames()) {
            properties.setProperty(key, caller.getProperty(key));
        }
        // The store ceiling is applied on the driver-only URL. A JDBC or classpath default may be shorter.
        if (caller.getProperty("loginTimeout") != null) {
            properties.remove("loginTimeout");
        }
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
     * When {@code caller} names {@link PgConnectExecutor}, that class is appended too.
     */
    static String url(String url, Properties caller, Properties effective) throws SQLException {
        String bounded = url;
        String cap = caller.getProperty("loginTimeout");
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
        if (PgConnectExecutor.class.getName().equals(caller.getProperty("connectExecutor"))) {
            bounded = param(bounded, "connectExecutor", PgConnectExecutor.class.getName());
        }
        return bounded;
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
