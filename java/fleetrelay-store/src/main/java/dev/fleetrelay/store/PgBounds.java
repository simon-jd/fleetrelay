package dev.fleetrelay.store;

import java.math.BigDecimal;
import java.time.Duration;
import java.util.Properties;

/**
 * The store's bounds on a PostgreSQL path that stops answering (FU-4). Go bounds every store call with the caller's
 * context: pgconn sets the connection's deadline when the context ends, which fails a pending read or write at once,
 * TLS included. Java has no such deadline on a JDBC call, so the store applies these instead:
 *
 * <ul>
 *   <li>{@link #call}: a watchdog per public store call ({@link StoreDeadline}). On expiry it closes the connection's
 *       plain TCP socket (the one under TLS) and aborts the connection, so a blocked read or write fails and Hikari
 *       evicts the connection. The borrow is inside the call.
 *   <li>{@link #read}: pgjdbc {@code socketTimeout}, a floor for reads outside a store call (Hikari's own checks,
 *       login reads). On TLS a read it ends can take up to twice the floor: pgjdbc then closes the TLS socket, and the
 *       JDK's TLS close reads once more under the same timeout.
 *   <li>{@link #login}: pgjdbc {@code loginTimeout}, at most the URL's {@code connect_timeout}; each attempt runs on
 *       a virtual thread ({@link PgConnectExecutor}) so an abandoned login leaves no thread or socket.
 *   <li>{@link #leaderRead}: the leadership connection's read bound ({@code socketTimeout} plus
 *       {@code setNetworkTimeout}).
 * </ul>
 *
 * <p>A zero or negative duration disables that bound. {@link #fromSystemProperties()} lets tests and negative
 * controls lower or disable each one; production uses {@link #DEFAULT}.
 */
public record PgBounds(Duration call, Duration read, Duration login, Duration leaderRead, boolean virtualConnect) {

    /**
     * Smallest positive call budget. Checkout and validation each need Hikari's 250 ms floor, and a borrow can spend
     * another validation interval, so {@code 250 ms + 2 * 250 ms = 750 ms}.
     */
    public static final Duration MIN_POSITIVE_CALL = Duration.ofMillis(750);

    /**
     * Production bounds. The 35 s call bound is longer than Hikari's 30 s {@code connectionTimeout}, so a stopped
     * PostgreSQL still gives its error after 30 s, as before.
     */
    public static final PgBounds DEFAULT = new PgBounds(Duration.ofSeconds(35), Duration.ofSeconds(35),
            Duration.ofSeconds(10), Duration.ofSeconds(2), true);

    /** No bound at all, pgjdbc's own connect executor (test fixtures and negative controls). */
    public static final PgBounds NONE = new PgBounds(Duration.ZERO, Duration.ZERO, Duration.ZERO, Duration.ZERO,
            false);

    public static final String CALL_PROPERTY = "fleetrelay.store.call-bound-ms";
    public static final String READ_PROPERTY = "fleetrelay.store.read-bound-ms";
    public static final String LOGIN_PROPERTY = "fleetrelay.store.login-bound-ms";
    public static final String LEADER_READ_PROPERTY = "fleetrelay.store.leader-read-bound-ms";
    /** {@code driver} selects pgjdbc's platform-thread connect executor (negative controls only). */
    public static final String CONNECT_EXECUTOR_PROPERTY = "fleetrelay.store.connect-executor";

    /** Hikari's defaults, kept when the call bound is off. */
    static final Duration HIKARI_VALIDATION = Duration.ofSeconds(5);
    static final Duration HIKARI_CONNECTION_TIMEOUT = Duration.ofSeconds(30);
    /** Hikari's smallest accepted validation and connection timeout. */
    static final Duration HIKARI_FLOOR = Duration.ofMillis(250);
    static final Duration MAX_VALIDATION = Duration.ofSeconds(2);

    public PgBounds {
        call = nonNegative(call);
        read = nonNegative(read);
        login = nonNegative(login);
        leaderRead = nonNegative(leaderRead);
        if (call.isPositive() && call.compareTo(MIN_POSITIVE_CALL) < 0) {
            throw new IllegalArgumentException("positive PostgreSQL call bound must be at least 750 ms");
        }
    }

    /** {@link #DEFAULT}, with each bound replaced by its system property when that is set. */
    public static PgBounds fromSystemProperties() {
        return new PgBounds(
                millis(CALL_PROPERTY, DEFAULT.call),
                millis(READ_PROPERTY, DEFAULT.read),
                millis(LOGIN_PROPERTY, DEFAULT.login),
                millis(LEADER_READ_PROPERTY, DEFAULT.leaderRead),
                !"driver".equals(System.getProperty(CONNECT_EXECUTOR_PROPERTY)));
    }

    public PgBounds withCall(Duration bound) {
        return new PgBounds(bound, read, login, leaderRead, virtualConnect);
    }

    public PgBounds withRead(Duration bound) {
        return new PgBounds(call, bound, login, leaderRead, virtualConnect);
    }

    public PgBounds withLogin(Duration bound) {
        return new PgBounds(call, read, bound, leaderRead, virtualConnect);
    }

    public PgBounds withLeaderRead(Duration bound) {
        return new PgBounds(call, read, login, bound, virtualConnect);
    }

    public PgBounds withVirtualConnect(boolean virtual) {
        return new PgBounds(call, read, login, leaderRead, virtual);
    }

    /**
     * Driver properties of a pooled connection: the URL's properties, {@code socketTimeout} (the read floor in whole
     * seconds, rounded up), {@code loginTimeout} and {@code connectExecutor}. A {@code jdbc:postgresql:} URL keeps
     * precedence for keys it sets, as pgjdbc gives URL parameters precedence over properties.
     */
    Properties poolProperties(PgUrl url) {
        Properties props = url.properties();
        if (read.isPositive()) {
            props.setProperty("socketTimeout", Long.toString(ceilSeconds(read)));
        }
        addLogin(props);
        return props;
    }

    /** Driver properties of the leadership connection: {@code socketTimeout} is {@link #leaderRead}. */
    Properties leaderProperties(PgUrl url) {
        Properties props = url.properties();
        if (leaderRead.isPositive()) {
            props.setProperty("socketTimeout", Long.toString(ceilSeconds(leaderRead)));
        }
        addLogin(props);
        return props;
    }

    /**
     * The login bound in effect: {@link #login}, at most the URL's {@code connect_timeout} when that is above 0 (pgx
     * treats 0 as unset). Zero when the login bound is off.
     */
    Duration effectiveLogin(Properties urlProperties) {
        if (!login.isPositive()) {
            return Duration.ZERO;
        }
        String connect = urlProperties.getProperty("connectTimeout");
        if (connect != null) {
            long seconds = Long.parseLong(connect);
            if (seconds > 0 && Duration.ofSeconds(seconds).compareTo(login) < 0) {
                return Duration.ofSeconds(seconds);
            }
        }
        return login;
    }

    private void addLogin(Properties props) {
        Duration effective = effectiveLogin(props);
        if (effective.isPositive()) {
            props.setProperty("loginTimeout", seconds(effective));
        }
        if (virtualConnect) {
            props.setProperty("connectExecutor", PgConnectExecutor.class.getName());
        }
    }

    /**
     * Hikari's {@code validationTimeout} V: min(2 s, call / 4), at least Hikari's 250 ms. A borrow can start one last
     * validation just before {@link #connectionTimeout()} runs out, and on TLS a validation read that times out takes
     * up to 2V, so a borrow ends within {@code connectionTimeout + 2V}, which this keeps within the call bound.
     */
    Duration validation() {
        if (!call.isPositive()) {
            return HIKARI_VALIDATION;
        }
        Duration quarter = call.dividedBy(4);
        Duration v = quarter.compareTo(MAX_VALIDATION) < 0 ? quarter : MAX_VALIDATION;
        return v.compareTo(HIKARI_FLOOR) < 0 ? HIKARI_FLOOR : v;
    }

    /** Hikari's {@code connectionTimeout}: min(30 s, call - 2V), at least 250 ms. */
    Duration connectionTimeout() {
        if (!call.isPositive()) {
            return HIKARI_CONNECTION_TIMEOUT;
        }
        Duration rest = call.minus(validation().multipliedBy(2));
        Duration ct = rest.compareTo(HIKARI_CONNECTION_TIMEOUT) < 0 ? rest : HIKARI_CONNECTION_TIMEOUT;
        return ct.compareTo(HIKARI_FLOOR) < 0 ? HIKARI_FLOOR : ct;
    }

    static long ceilSeconds(Duration d) {
        long s = d.getSeconds();
        return d.getNano() > 0 ? s + 1 : s;
    }

    /** Seconds as a plain decimal ("10", "1.5"); pgjdbc parses {@code loginTimeout} as a float. */
    static String seconds(Duration d) {
        return BigDecimal.valueOf(d.toMillis(), 3).stripTrailingZeros().toPlainString();
    }

    private static Duration millis(String property, Duration fallback) {
        String v = System.getProperty(property);
        if (v == null || v.isBlank()) {
            return fallback;
        }
        long ms = Long.parseLong(v.trim());
        return ms <= 0 ? Duration.ZERO : Duration.ofMillis(ms);
    }

    private static Duration nonNegative(Duration d) {
        if (d == null || d.isNegative()) {
            return Duration.ZERO;
        }
        return d;
    }
}
