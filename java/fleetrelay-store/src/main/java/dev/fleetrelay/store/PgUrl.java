package dev.fleetrelay.store;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.net.URLEncoder;
import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.security.cert.CertificateException;
import java.security.cert.CertificateFactory;
import java.util.ArrayList;
import java.util.Base64;
import java.util.Collections;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Properties;
import java.util.Set;
import java.util.TreeMap;

/**
 * Converts a {@code DATABASE_URL} accepted by pgx v5.7.6 {@code pgxpool.ParseConfig} into a PgJDBC URL, driver
 * properties and the pool values Hikari can express.
 *
 * <p>The string is a URL when it starts with {@code postgres://} or {@code postgresql://}, and a keyword/value
 * string otherwise (pgconn {@code ParseConfigWithOptions}). An empty string is the environment and the pgconn
 * defaults. A {@code jdbc:postgresql:} URL uses driver settings with {@code stringtype=unspecified} and is
 * not merged with the environment; Go rejects that form.
 *
 * <p>The URL form follows Go's {@code net/url} {@code Parse}: the fragment is cut off first, control characters are
 * rejected, the user info is checked and split on its first colon before it is unescaped, the host is checked and
 * unescaped with the host rules (no escaped ASCII except {@code %25}), and the query follows {@code url.Query}
 * (pairs with a {@code ';'} or a bad escape are dropped, the first value of a repeated key wins).
 *
 * <p>Settings come from the pgconn defaults, then non-empty {@code PG*} variables, then the connection string.
 * Later values win. The default host is the first existing directory among {@code /var/run/postgresql},
 * {@code /private/tmp} and {@code /tmp}, otherwise {@code localhost} (pgconn {@code defaultHost}). Which of those
 * directories exist, and which files can be read, is chosen by {@link Sources}; production uses the filesystem.
 *
 * <p>Settings the JDBC connection cannot reproduce fail closed with a message that names the setting: an absolute-path
 * host (a unix socket), several hosts (the driver's fallback rules differ from pgconn's), {@code passfile},
 * {@code service}, {@code servicefile}, {@code sslsni}, {@code krbspn}, {@code krbsrvname},
 * {@code sslrootcert=system}, {@code verify-ca} or {@code verify-full} without {@code sslrootcert} (pgx then verifies
 * against Go's system pool), a client certificate ({@code sslcert} and {@code sslkey} outside {@code disable}, or the
 * driver's own default pair {@code postgresql.crt} with {@code postgresql.pk8}), a {@code connect_timeout} whose
 * milliseconds overflow the driver's {@code int}, {@code target_session_attrs} {@code primary}, {@code standby} and
 * {@code prefer-standby} (pgx checks
 * {@code pg_is_in_recovery()}), the three pgx cache and exec-mode keys, an empty user, runtime parameters the driver
 * overrides ({@code timezone}, {@code client_encoding}, {@code DateStyle}) or cannot carry in {@code options}, and a
 * host or database the JDBC URL does not reproduce. A default {@code .pgpass} that exists, with no password in the
 * string or the environment, fails closed without reading it.
 *
 * <ul>
 *   <li>a non-empty {@code sslrootcert} is read while parsing, before the mode is checked, and must hold a PEM
 *       certificate, as in pgconn {@code configTLS}; {@code require} with a root certificate is {@code verify-ca}.
 *       {@link PgTransportFactory} selects {@link GoHostnameVerifier} for each physical verify-full login. A pgx key
 *       named {@code sslhostnameverifier} stays a server runtime parameter;
 *   <li>{@code target_session_attrs} {@code read-write} and {@code read-only} become {@code targetServerType}
 *       {@code primary} and {@code secondary}, which test {@code transaction_read_only} as pgx does;
 *   <li>{@code search_path} becomes {@code currentSchema}, {@code application_name} {@code ApplicationName} (empty
 *       when unset, so the driver does not report its own name), {@code connect_timeout} {@code connectTimeout};
 *   <li>{@code pool_max_conns} and {@code pool_min_conns} size the pool (pgxpool's default max is max(4, CPUs from
 *       {@code Cpus_allowed_list}), min is 0). {@code pool_max_conn_lifetime} of at least 30 s and
 *       {@code pool_max_conn_idle_time} of at least 10 s are applied to Hikari. Shorter, zero and negative durations
 *       are accepted and left at Hikari's own default, because Hikari's 0 means "forever", not "expire now".
 *       {@code pool_min_idle_conns}, {@code pool_health_check_period} and {@code pool_max_conn_lifetime_jitter} are
 *       validated and not applied. Any other {@code pool_*} key is a server parameter;
 *   <li>the driver {@code options} property is the {@code options} value, then the other runtime parameters as
 *       {@code -c key=value} with backslash and white space escaped, so an explicit parameter overrides a
 *       {@code -c} inside {@code options}, as the server does for separate startup parameters;
 *   <li>{@code stringtype=unspecified} is always set.
 * </ul>
 */
public record PgUrl(String jdbcUrl, Properties properties, int maxPoolSize, int minPoolSize, long maxLifetimeMs,
        long idleTimeoutMs) {

    /** pgconn {@code defaultHost} candidates, in order. */
    static final List<String> DEFAULT_HOST_CANDIDATES = List.of("/var/run/postgresql", "/private/tmp", "/tmp");

    private static final Map<String, String> ENV_KEYS = Map.ofEntries(
            Map.entry("PGHOST", "host"),
            Map.entry("PGPORT", "port"),
            Map.entry("PGDATABASE", "database"),
            Map.entry("PGUSER", "user"),
            Map.entry("PGPASSWORD", "password"),
            Map.entry("PGPASSFILE", "passfile"),
            Map.entry("PGAPPNAME", "application_name"),
            Map.entry("PGCONNECT_TIMEOUT", "connect_timeout"),
            Map.entry("PGSSLMODE", "sslmode"),
            Map.entry("PGSSLKEY", "sslkey"),
            Map.entry("PGSSLCERT", "sslcert"),
            Map.entry("PGSSLSNI", "sslsni"),
            Map.entry("PGSSLROOTCERT", "sslrootcert"),
            Map.entry("PGSSLPASSWORD", "sslpassword"),
            Map.entry("PGSSLNEGOTIATION", "sslnegotiation"),
            Map.entry("PGTARGETSESSIONATTRS", "target_session_attrs"),
            Map.entry("PGSERVICE", "service"),
            Map.entry("PGSERVICEFILE", "servicefile"),
            Map.entry("PGTZ", "timezone"),
            Map.entry("PGOPTIONS", "options"));

    private static final Set<String> NOT_RUNTIME = Set.of(
            "host", "port", "database", "user", "password", "passfile", "connect_timeout", "sslmode", "sslkey",
            "sslcert", "sslrootcert", "sslnegotiation", "sslpassword", "sslsni", "krbspn", "krbsrvname",
            "target_session_attrs", "service", "servicefile");

    private static final Set<String> POOL_KEYS = Set.of(
            "pool_max_conns", "pool_min_conns", "pool_min_idle_conns", "pool_max_conn_lifetime",
            "pool_max_conn_idle_time", "pool_health_check_period", "pool_max_conn_lifetime_jitter");

    private static final Set<String> PGX_KEYS = Set.of(
            "statement_cache_capacity", "description_cache_capacity", "default_query_exec_mode");

    private static final Set<String> SSL_MODES = Set.of(
            "disable", "allow", "prefer", "require", "verify-ca", "verify-full");

    /**
     * Startup parameters the JDBC driver always sends itself (lower case). The server applies them after
     * {@code options}, so a value for them in {@code options} would be overridden.
     */
    private static final Set<String> DRIVER_STARTUP_KEYS = Set.of("timezone", "client_encoding", "datestyle");

    /** pgconn's keyword white space; also C {@code isspace} in the C locale, which the server's options split uses. */
    private static final String KEYWORD_SPACE = " \t\n\r\u000B\f";

    /** Go {@code url.Query}: a query with more parameters than this is parsed as empty. */
    private static final int MAX_QUERY_PARAMS = 10_000;

    /** Hikari rejects a max lifetime below 30 s, and uses 0 for "never expire". pgx uses 0 as "expire immediately". */
    private static final long MIN_LIFETIME_NS = 30_000_000_000L;

    /** Hikari rejects an idle timeout below 10 s, and uses 0 to disable idle eviction. */
    private static final long MIN_IDLE_NS = 10_000_000_000L;

    private static final long DEFAULT_LIFETIME_NS = 3_600_000_000_000L;

    private static final long DEFAULT_IDLE_NS = 1_800_000_000_000L;

    private static final long DEFAULT_HEALTH_NS = 60_000_000_000L;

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

    /** Parse {@code url} with the process environment, the real default-host directories, files and the OS user. */
    public static PgUrl parse(String url) {
        return build(url, Sources.system()).url;
    }

    /**
     * Parse {@code url} against {@code sources}. {@code canonical} is the differential snapshot (empty for a
     * {@code jdbc:} URL).
     */
    static Built build(String url, Sources sources) {
        if (url == null) {
            throw new IllegalArgumentException("database URL is empty");
        }
        int defaultMax = Math.max(4, cpuCount());
        Properties props = new Properties();
        props.setProperty("stringtype", "unspecified");
        if (url.startsWith("jdbc:postgresql:")) {
            return new Built(new PgUrl(url, props, defaultMax, 0, 0L, 0L), "");
        }

        LinkedHashMap<String, String> conn = new LinkedHashMap<>();
        if (url.startsWith("postgres://") || url.startsWith("postgresql://")) {
            parseUrlInto(url, conn);
        } else if (!url.isEmpty()) {
            parseKeywordInto(url, conn);
        }
        Map<String, String> env = translateEnv(sources.env);
        Map<String, String> defaults = defaults(sources);
        Map<String, String> merged = new LinkedHashMap<>();
        merged.putAll(defaults);
        merged.putAll(env);
        merged.putAll(conn);

        // pgconn reads the service file as soon as the key is present, before ports and TLS.
        if (merged.containsKey("service")) {
            throw new ParseFailure("service", "service");
        }

        int connectTimeout = 0;
        boolean connectSet = merged.containsKey("connect_timeout");
        if (connectSet) {
            connectTimeout = parseConnectTimeout(merged.get("connect_timeout"));
            props.setProperty("connectTimeout", Integer.toString(connectTimeout));
        }

        String hostSetting = merged.getOrDefault("host", "");
        String portSetting = merged.getOrDefault("port", "5432");
        List<String> hosts = splitComma(hostSetting);
        List<String> portTokens = splitComma(portSetting);
        if (portTokens.isEmpty()) {
            throw new ParseFailure("port", "invalid port");
        }
        int[] portNums = new int[hosts.size()];
        for (int i = 0; i < hosts.size(); i++) {
            String token = i < portTokens.size() ? portTokens.get(i) : portTokens.get(0);
            portNums[i] = parsePort(token);
        }
        // pgconn tries each host in turn and stops on a wrong password, a missing database or a missing privilege;
        // the JDBC driver moves on to the next host. A host list is therefore not something JDBC can reproduce.
        if (hosts.size() > 1) {
            throw new ParseFailure("host", "host: several hosts (" + hosts.size() + ") are not supported");
        }
        String host = hosts.get(0);
        int port = portNums[0];
        if (absolutePath(host)) {
            throw new ParseFailure("host", "host");
        }

        // pgconn configTLS, in its order.
        String sslmode = merged.getOrDefault("sslmode", "");
        if (sslmode.isEmpty()) {
            sslmode = "prefer";
        }
        String negotiation = merged.getOrDefault("sslnegotiation", "");
        if (negotiation.equals("direct") && sslmode.equals("prefer")) {
            sslmode = "require";
        }
        String sslrootcert = merged.getOrDefault("sslrootcert", "");
        if (!sslrootcert.isEmpty()) {
            if (sslrootcert.equals("system")) {
                // pgx loads Go's system certificate pool; the driver's trust store is a different set of roots.
                throw new ParseFailure("sslrootcert", "sslrootcert=system is not supported");
            }
            requireCaFile(sources, sslrootcert);
        }
        if (!SSL_MODES.contains(sslmode)) {
            throw new ParseFailure("sslmode", "sslmode is invalid");
        }
        if (sslmode.equals("require") && !sslrootcert.isEmpty()) {
            sslmode = "verify-ca";
        }
        String sslcert = merged.getOrDefault("sslcert", "");
        String sslkey = merged.getOrDefault("sslkey", "");
        if (!sslmode.equals("disable")) {
            if (sslcert.isEmpty() != sslkey.isEmpty()) {
                throw new ParseFailure("tls", "both \"sslcert\" and \"sslkey\" are required");
            }
            if (!sslcert.isEmpty()) {
                // pgconn reads a PEM key (decrypting it with sslpassword) and the certificate while parsing; the
                // driver reads its own key formats when the server asks. Equal behaviour cannot be shown.
                throw new ParseFailure("tls", "sslcert and sslkey: client certificates are not supported");
            }
        }

        String target = merged.getOrDefault("target_session_attrs", "any");
        String targetJdbc = targetServerType(target);

        int statementCache = 512;
        int descriptionCache = 512;
        String queryMode = "cache_statement";
        if (explicit(conn, env, "statement_cache_capacity")) {
            parseInt32(merged.get("statement_cache_capacity"), "statement-cache-parse", "statement_cache_capacity");
            throw new ParseFailure("statement-cache-parse", "statement_cache_capacity");
        }
        if (explicit(conn, env, "description_cache_capacity")) {
            parseInt32(merged.get("description_cache_capacity"), "description-cache-parse",
                    "description_cache_capacity");
            throw new ParseFailure("description-cache-parse", "description_cache_capacity");
        }
        if (explicit(conn, env, "default_query_exec_mode")) {
            String mode = merged.get("default_query_exec_mode");
            if (!mode.equals("cache_statement") && !mode.equals("cache_describe") && !mode.equals("describe_exec")
                    && !mode.equals("exec") && !mode.equals("simple_protocol")) {
                throw new ParseFailure("query-exec-mode", "default_query_exec_mode");
            }
            throw new ParseFailure("query-exec-mode", "default_query_exec_mode");
        }

        boolean maxSet = explicit(conn, env, "pool_max_conns");
        int max = defaultMax;
        if (maxSet) {
            max = parsePoolMax(merged.get("pool_max_conns"));
        }
        int min = 0;
        if (explicit(conn, env, "pool_min_conns")) {
            min = parseInt32(merged.get("pool_min_conns"), "pool-min-conns-parse", "pool_min_conns");
        }
        int minIdle = 0;
        if (explicit(conn, env, "pool_min_idle_conns")) {
            minIdle = parseInt32(merged.get("pool_min_idle_conns"), "pool-min-idle-parse", "pool_min_idle_conns");
        }
        long lifetimeNs = DEFAULT_LIFETIME_NS;
        if (explicit(conn, env, "pool_max_conn_lifetime")) {
            lifetimeNs = parseDuration(merged.get("pool_max_conn_lifetime"), "pool-lifetime-parse",
                    "pool_max_conn_lifetime");
        }
        long idleNs = DEFAULT_IDLE_NS;
        if (explicit(conn, env, "pool_max_conn_idle_time")) {
            idleNs = parseDuration(merged.get("pool_max_conn_idle_time"), "pool-idle-parse", "pool_max_conn_idle_time");
        }
        long healthNs = DEFAULT_HEALTH_NS;
        if (explicit(conn, env, "pool_health_check_period")) {
            healthNs = parseDuration(merged.get("pool_health_check_period"), "pool-health-parse",
                    "pool_health_check_period");
        }
        long jitterNs = 0;
        if (explicit(conn, env, "pool_max_conn_lifetime_jitter")) {
            jitterNs = parseDuration(merged.get("pool_max_conn_lifetime_jitter"), "pool-jitter-parse",
                    "pool_max_conn_lifetime_jitter");
        }

        // Settings pgx accepts and the driver cannot reproduce. They come after every setting pgx parses itself, so
        // an input pgx rejects fails with pgx's class.
        rejectIfExplicit(conn, env, "passfile");
        rejectIfExplicit(conn, env, "servicefile");
        rejectIfExplicit(conn, env, "sslsni");
        rejectIfExplicit(conn, env, "krbspn");
        rejectIfExplicit(conn, env, "krbsrvname");
        boolean verifying = sslmode.equals("verify-ca") || sslmode.equals("verify-full");
        if (verifying && sslrootcert.isEmpty()) {
            // pgconn leaves tls.Config.RootCAs nil, so Go verifies against the system certificate pool; the driver
            // reads root.crt from the account's .postgresql directory instead and never uses a system pool.
            throw new ParseFailure("sslrootcert",
                    "sslrootcert: sslmode=" + sslmode + " without sslrootcert is not supported");
        }
        if (!sslmode.equals("disable") && sources.driverClientPair) {
            // The driver presents postgresql.crt with postgresql.pk8 from the account's .postgresql directory when the
            // server asks for a certificate; pgconn's default pair is postgresql.crt with postgresql.key.
            throw new ParseFailure("tls",
                    "sslcert: the driver's default client certificate (postgresql.crt with postgresql.pk8) "
                            + "is not supported");
        }

        String password = merged.getOrDefault("password", "");
        if (password.isEmpty() && sources.passfile != null && !explicit(conn, env, "passfile")) {
            throw new ParseFailure("passfile", "passfile");
        }

        String user = merged.getOrDefault("user", "");
        if (user.isEmpty()) {
            // pgconn sends no user and the server refuses the startup; the driver would pick a user of its own.
            throw new ParseFailure("user", "user is empty");
        }

        boolean appSet = explicit(conn, env, "application_name");
        List<String> runtimeKeys = runtimeOrder(conn, env, false);
        for (String key : runtimeKeys) {
            if (key.equals("options")) {
                checkRawOptions(merged.getOrDefault("options", ""), appSet);
            } else {
                checkRuntimeKey(key);
            }
        }

        props.setProperty("user", user);
        if (!password.isEmpty()) {
            props.setProperty("password", password);
        }
        boolean sslExplicit = explicit(conn, env, "sslmode");
        if (sslExplicit || !sslmode.equals("prefer")) {
            props.setProperty("sslmode", sslmode);
        }
        copyIfPresent(props, "sslrootcert", sslrootcert);
        if (!negotiation.isEmpty()) {
            props.setProperty("sslNegotiation", negotiation);
        }
        if (explicit(conn, env, "target_session_attrs")) {
            props.setProperty("targetServerType", targetJdbc);
        }
        if (explicit(conn, env, "search_path")) {
            props.setProperty("currentSchema", merged.get("search_path"));
        }
        props.setProperty("ApplicationName", merged.getOrDefault("application_name", ""));

        StringBuilder options = new StringBuilder();
        if (runtimeKeys.contains("options")) {
            appendOption(options, merged.getOrDefault("options", ""));
        }
        for (String key : runtimeKeys) {
            if (!key.equals("options")) {
                appendOption(options, "-c " + key + "=" + escapeOptionValue(merged.getOrDefault(key, "")));
            }
        }
        if (!options.isEmpty()) {
            props.setProperty("options", options.toString());
        }

        String database = merged.getOrDefault("database", "");
        String hostPart = host.indexOf(':') >= 0 ? "[" + host + "]" : host;
        String jdbc = "jdbc:postgresql://" + hostPart + ":" + port + "/" + URLEncoder.encode(database,
                StandardCharsets.UTF_8);
        requireDriverSees(jdbc, hostPart, port, database);
        if (host.indexOf(':') >= 0) {
            // The JDBC authority outranks this property. The verifier needs the original spelling for scoped names.
            props.setProperty("PGHOST", host);
        }

        long lifeMs = lifetimeNs >= MIN_LIFETIME_NS ? lifetimeNs / 1_000_000L : 0L;
        long idleMs = idleNs >= MIN_IDLE_NS ? idleNs / 1_000_000L : 0L;
        PgUrl parsed = new PgUrl(jdbc, props, max, min, lifeMs, idleMs);
        String canonical = canonical(host, port, database, user, !explicit(conn, env, "user"), password, sslmode,
                verifying ? "file" : "none", connectTimeout, merged.getOrDefault("application_name", ""), target,
                maxSet, max, min, minIdle,
                lifetimeNs, idleNs, healthNs, jitterNs, statementCache, descriptionCache, queryMode, conn, env, merged);
        return new Built(parsed, canonical);
    }

    /** First existing candidate, or {@code localhost} when {@code existing} contains none of them. */
    static String defaultHost(List<String> existing) {
        for (String candidate : DEFAULT_HOST_CANDIDATES) {
            if (existing.contains(candidate)) {
                return candidate;
            }
        }
        return "localhost";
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

    /**
     * {@code "0-31"} is 32 and {@code "0,2-3"} is 3. Any token that is not an integer or an inclusive range falls
     * back.
     */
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

    /**
     * The server's {@code pg_split_opts} reads a backslash as "take the next byte literally" and splits on
     * {@code isspace}, so both are escaped.
     */
    static String escapeOptionValue(String value) {
        StringBuilder b = new StringBuilder(value.length());
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            if (c == '\\' || KEYWORD_SPACE.indexOf(c) >= 0) {
                b.append('\\');
            }
            b.append(c);
        }
        return b.toString();
    }

    /** The server's {@code pg_split_opts}. */
    static List<String> splitOptions(String options) {
        List<String> out = new ArrayList<>();
        int i = 0;
        while (i < options.length()) {
            while (i < options.length() && KEYWORD_SPACE.indexOf(options.charAt(i)) >= 0) {
                i++;
            }
            if (i >= options.length()) {
                break;
            }
            StringBuilder arg = new StringBuilder();
            boolean escaped = false;
            while (i < options.length()) {
                char c = options.charAt(i);
                if (KEYWORD_SPACE.indexOf(c) >= 0 && !escaped) {
                    break;
                }
                if (!escaped && c == '\\') {
                    escaped = true;
                } else {
                    escaped = false;
                    arg.append(c);
                }
                i++;
            }
            out.add(arg.toString());
        }
        return out;
    }

    /**
     * A runtime parameter travels as {@code -c key=value} inside {@code options}. The server turns {@code '-'} in the
     * name into {@code '_'} and splits at the first {@code '='}; pgconn sends the name as it is.
     */
    private static void checkRuntimeKey(String key) {
        if (key.isEmpty()) {
            throw new ParseFailure("runtime-key", "runtime parameter with an empty name");
        }
        for (int i = 0; i < key.length(); i++) {
            char c = key.charAt(i);
            if (c == '-' || c == '=' || c == '\\' || KEYWORD_SPACE.indexOf(c) >= 0) {
                throw new ParseFailure("runtime-key", "runtime parameter " + key + " cannot be sent in options");
            }
        }
        if (DRIVER_STARTUP_KEYS.contains(key.toLowerCase(Locale.ROOT))) {
            throw new ParseFailure("runtime-key", key + " is set by the JDBC driver and cannot be overridden");
        }
    }

    /**
     * A {@code -c} inside {@code options} for a parameter the driver sends itself is overridden by the driver, and so
     * is {@code application_name} unless the connection string sets it.
     */
    private static void checkRawOptions(String raw, boolean appSet) {
        List<String> args = splitOptions(raw);
        for (int i = 0; i < args.size(); i++) {
            String arg = args.get(i);
            String setting = null;
            if (arg.equals("-c") && i + 1 < args.size()) {
                setting = args.get(++i);
            } else if (arg.startsWith("-c") && arg.length() > 2) {
                setting = arg.substring(2);
            } else if (arg.startsWith("--") && arg.length() > 2) {
                setting = arg.substring(2);
            }
            if (setting == null) {
                continue;
            }
            int eq = setting.indexOf('=');
            String name = (eq < 0 ? setting : setting.substring(0, eq)).replace('-', '_').toLowerCase(Locale.ROOT);
            if (DRIVER_STARTUP_KEYS.contains(name) || (name.equals("application_name") && !appSet)) {
                throw new ParseFailure("runtime-key", "options sets " + name + ", which the JDBC driver overrides");
            }
        }
    }

    /** pgconn {@code configTLS}: read the CA file and require at least one PEM certificate it can parse. */
    private static void requireCaFile(Sources sources, String path) {
        byte[] data;
        try {
            data = sources.files.read(path);
        } catch (IOException e) {
            throw new ParseFailure("tls", "sslrootcert: unable to read CA file");
        }
        if (!hasPemCertificate(data)) {
            throw new ParseFailure("tls", "sslrootcert: unable to add CA to cert pool");
        }
    }

    /**
     * Go {@code CertPool.AppendCertsFromPEM}: true when a {@code CERTIFICATE} block without headers decodes and
     * parses as X.509.
     */
    static boolean hasPemCertificate(byte[] data) {
        String text = new String(data, StandardCharsets.ISO_8859_1);
        String begin = "-----BEGIN CERTIFICATE-----";
        String end = "-----END CERTIFICATE-----";
        int from = 0;
        while (true) {
            int b = text.indexOf(begin, from);
            if (b < 0) {
                return false;
            }
            int e = text.indexOf(end, b + begin.length());
            if (e < 0) {
                return false;
            }
            String body = text.substring(b + begin.length(), e);
            from = e + end.length();
            if (body.indexOf(':') >= 0) {
                continue;
            }
            byte[] der;
            try {
                der = Base64.getDecoder().decode(body.replaceAll("[ \t\r\n]", ""));
            } catch (IllegalArgumentException ex) {
                continue;
            }
            try {
                CertificateFactory.getInstance("X.509").generateCertificate(new ByteArrayInputStream(der));
                return true;
            } catch (CertificateException ex) {
                continue;
            }
        }
    }

    /** The URL's host, port and database must be what the driver reads back, or the driver would dial elsewhere. */
    private static void requireDriverSees(String jdbc, String hostPart, int port, String database) {
        Properties seen;
        try {
            seen = org.postgresql.Driver.parseURL(jdbc, new Properties());
        } catch (RuntimeException e) {
            seen = null;
        }
        if (seen == null || !hostPart.equals(seen.getProperty("PGHOST"))
                || !Integer.toString(port).equals(seen.getProperty("PGPORT"))) {
            throw new ParseFailure("host", "host cannot be written in a JDBC URL");
        }
        String db = seen.getProperty("PGDBNAME");
        if (!database.equals(db == null ? "" : db)) {
            throw new ParseFailure("database", "database cannot be written in a JDBC URL");
        }
    }

    private static Map<String, String> defaults(Sources sources) {
        Map<String, String> settings = new LinkedHashMap<>();
        settings.put("host", defaultHost(sources.hostDirs));
        settings.put("port", "5432");
        if (sources.osUser != null && !sources.osUser.isEmpty()) {
            settings.put("user", sources.osUser);
        }
        if (sources.sslCert != null && sources.sslKey != null) {
            settings.put("sslcert", sources.sslCert);
            settings.put("sslkey", sources.sslKey);
        }
        if (sources.sslRoot != null) {
            settings.put("sslrootcert", sources.sslRoot);
        }
        settings.put("target_session_attrs", "any");
        return settings;
    }

    private static Map<String, String> translateEnv(Map<String, String> env) {
        Map<String, String> out = new LinkedHashMap<>();
        if (env == null || env.isEmpty()) {
            return out;
        }
        List<String> keys = new ArrayList<>(env.keySet());
        Collections.sort(keys);
        for (String key : keys) {
            String value = env.get(key);
            if (value == null || value.isEmpty()) {
                continue;
            }
            String real = ENV_KEYS.get(key);
            if (real != null) {
                out.put(real, value);
            }
        }
        return out;
    }

    /** pgconn {@code parseURLSettings} on Go's {@code url.Parse}. */
    private static void parseUrlInto(String url, Map<String, String> out) {
        int hash = url.indexOf('#');
        String u = hash < 0 ? url : url.substring(0, hash);
        String frag = hash < 0 ? "" : url.substring(hash + 1);
        for (int i = 0; i < u.length(); i++) {
            char c = u.charAt(i);
            if (c < 0x20 || c == 0x7f) {
                throw new ParseFailure("url", "invalid control character in URL");
            }
        }
        String rest = u.substring(u.indexOf(':') + 1);
        String rawQuery;
        if (rest.endsWith("?") && rest.indexOf('?') == rest.length() - 1) {
            rest = rest.substring(0, rest.length() - 1);
            rawQuery = "";
        } else {
            int q = rest.indexOf('?');
            rawQuery = q < 0 ? "" : rest.substring(q + 1);
            rest = q < 0 ? rest : rest.substring(0, q);
        }
        // rest starts with "//": the prefix check made sure of it.
        String authority = rest.substring(2);
        String path = "";
        int slash = authority.indexOf('/');
        if (slash >= 0) {
            path = authority.substring(slash);
            authority = authority.substring(0, slash);
        }

        int at = authority.lastIndexOf('@');
        String host = parseHost(at < 0 ? authority : authority.substring(at + 1));
        if (at >= 0) {
            String userinfo = authority.substring(0, at);
            if (!validUserinfo(userinfo)) {
                throw new ParseFailure("url", "invalid userinfo");
            }
            int colon = userinfo.indexOf(':');
            out.put("user", unescape(colon < 0 ? userinfo : userinfo.substring(0, colon), Mode.USER));
            if (colon >= 0) {
                out.put("password", unescape(userinfo.substring(colon + 1), Mode.USER));
            }
        }
        String decodedPath = unescape(path, Mode.PATH);
        if (!frag.isEmpty()) {
            unescape(frag, Mode.FRAGMENT);
        }

        List<String> hosts = new ArrayList<>();
        List<String> ports = new ArrayList<>();
        for (String token : host.split(",", -1)) {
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
        if (!hosts.isEmpty()) {
            out.put("host", String.join(",", hosts));
        }
        if (!ports.isEmpty()) {
            out.put("port", String.join(",", ports));
        }
        String database = trimLeft(decodedPath, '/');
        if (!database.isEmpty()) {
            out.put("database", database);
        }
        for (Map.Entry<String, String> e : query(rawQuery).entrySet()) {
            String key = e.getKey().equals("dbname") ? "database" : e.getKey();
            out.put(key, e.getValue());
        }
    }

    /** Go {@code url.parseHost} for a scheme that is not http or https. Returns the unescaped host. */
    static String parseHost(String host) {
        int open = host.lastIndexOf('[');
        if (open > 0) {
            throw new ParseFailure("url", "invalid IP-literal");
        }
        if (open == 0) {
            int close = host.lastIndexOf(']');
            if (close < 0) {
                throw new ParseFailure("url", "missing ']' in host");
            }
            String colonPort = host.substring(close + 1);
            if (!validOptionalPort(colonPort)) {
                throw new ParseFailure("url", "invalid port after host");
            }
            String hostname = host.substring(1, close);
            int zone = hostname.indexOf("%25");
            String unescaped = zone >= 0
                    ? unescape(hostname.substring(0, zone), Mode.HOST) + unescape(hostname.substring(zone), Mode.ZONE)
                    : unescape(hostname, Mode.HOST);
            if (!GoAddr.parseAddr(unescaped) || GoAddr.parseIPv4(unescaped)) {
                throw new ParseFailure("url", "invalid IP-literal");
            }
            return "[" + unescaped + "]" + colonPort;
        }
        int colon = host.lastIndexOf(':');
        if (colon >= 0 && !validOptionalPort(host.substring(colon))) {
            throw new ParseFailure("url", "invalid port after host");
        }
        return unescape(host, Mode.HOST);
    }

    /** Go {@code validOptionalPort}: empty, or {@code :} plus zero or more digits. */
    private static boolean validOptionalPort(String s) {
        if (s.isEmpty()) {
            return true;
        }
        if (s.charAt(0) != ':') {
            return false;
        }
        for (int i = 1; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c < '0' || c > '9') {
                return false;
            }
        }
        return true;
    }

    /** Go {@code validUserinfo}: ASCII letters, digits and {@code -._:~!$&'()*+,;=%@} only. */
    static boolean validUserinfo(String s) {
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9')) {
                continue;
            }
            if ("-._:~!$&'()*+,;=%@".indexOf(c) < 0) {
                return false;
            }
        }
        return true;
    }

    private enum Mode { HOST, ZONE, USER, PATH, QUERY, FRAGMENT }

    /** Go {@code shouldEscape(c, encodeHost)} for ASCII. */
    private static boolean hostMustEscape(int c) {
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) {
            return false;
        }
        return "!$&'()*+,;=:[]<>\"-_.~".indexOf(c) < 0;
    }

    /**
     * Go {@code url.unescape}. Escapes must be {@code %} and two hex digits; the host allows no escaped ASCII except
     * {@code %25} and no ASCII byte that must be escaped; a query turns {@code '+'} into a space. The decoded bytes
     * must be UTF-8 (Go keeps invalid bytes; Java fails closed instead of guessing a replacement).
     */
    private static String unescape(String s, Mode mode) {
        ByteArrayOutputStream out = new ByteArrayOutputStream(s.length());
        byte[] raw = s.getBytes(StandardCharsets.UTF_8);
        for (int i = 0; i < raw.length; i++) {
            int c = raw[i] & 0xff;
            if (c == '%') {
                if (i + 2 >= raw.length || hex(raw[i + 1]) < 0 || hex(raw[i + 2]) < 0) {
                    throw new ParseFailure("url", "invalid URL escape");
                }
                int v = hex(raw[i + 1]) << 4 | hex(raw[i + 2]);
                boolean pct25 = raw[i + 1] == '2' && raw[i + 2] == '5';
                if (mode == Mode.HOST && hex(raw[i + 1]) < 8 && !pct25) {
                    throw new ParseFailure("url", "invalid URL escape in host");
                }
                if (mode == Mode.ZONE && !pct25 && v != ' ' && (v >= 0x80 || hostMustEscape(v))) {
                    throw new ParseFailure("url", "invalid URL escape in zone");
                }
                out.write(v);
                i += 2;
            } else if (c == '+') {
                out.write(mode == Mode.QUERY ? ' ' : '+');
            } else {
                if ((mode == Mode.HOST || mode == Mode.ZONE) && c < 0x80 && hostMustEscape(c)) {
                    throw new ParseFailure("url", "invalid character in host name");
                }
                out.write(c);
            }
        }
        if (mode == Mode.FRAGMENT) {
            // Go keeps the bytes and pgconn drops the fragment, so they are never decoded.
            return "";
        }
        try {
            return StandardCharsets.UTF_8.newDecoder()
                    .onMalformedInput(CodingErrorAction.REPORT)
                    .onUnmappableCharacter(CodingErrorAction.REPORT)
                    .decode(ByteBuffer.wrap(out.toByteArray()))
                    .toString();
        } catch (CharacterCodingException e) {
            throw new ParseFailure("url", "escape is not UTF-8");
        }
    }

    private static int hex(byte b) {
        if (b >= '0' && b <= '9') {
            return b - '0';
        }
        if (b >= 'a' && b <= 'f') {
            return b - 'a' + 10;
        }
        if (b >= 'A' && b <= 'F') {
            return b - 'A' + 10;
        }
        return -1;
    }

    /** Go {@code url.Query}: {@code ';'} or a bad escape drops the pair; the first value of a repeated key wins. */
    private static Map<String, String> query(String raw) {
        Map<String, String> out = new LinkedHashMap<>();
        if (raw.isEmpty()) {
            return out;
        }
        int pairs = 1;
        for (int i = 0; i < raw.length(); i++) {
            if (raw.charAt(i) == '&') {
                pairs++;
            }
        }
        if (pairs > MAX_QUERY_PARAMS) {
            return out;
        }
        for (String pair : raw.split("&", -1)) {
            if (pair.indexOf(';') >= 0 || pair.isEmpty()) {
                continue;
            }
            int eq = pair.indexOf('=');
            String k;
            String v;
            try {
                k = unescape(eq < 0 ? pair : pair.substring(0, eq), Mode.QUERY);
                v = eq < 0 ? "" : unescape(pair.substring(eq + 1), Mode.QUERY);
            } catch (ParseFailure e) {
                if (e.getMessage().equals("escape is not UTF-8")) {
                    throw e;
                }
                continue;
            }
            // pgconn copies v[0] from url.Query(): the first value of a repeated key wins (config.go:534-540).
            out.putIfAbsent(k, v);
        }
        return out;
    }

    /** pgconn {@code parseKeywordValueSettings}. {@code dbname} is stored as {@code database}. */
    private static void parseKeywordInto(String s, Map<String, String> out) {
        while (!s.isEmpty()) {
            int eq = s.indexOf('=');
            if (eq < 0) {
                throw new ParseFailure("keyword", "invalid keyword/value");
            }
            String key = trimCutset(s.substring(0, eq), KEYWORD_SPACE);
            s = trimLeftCutset(s.substring(eq + 1), KEYWORD_SPACE);
            String val;
            if (s.isEmpty()) {
                val = "";
            } else if (s.charAt(0) != '\'') {
                int end = 0;
                for (; end < s.length(); end++) {
                    char c = s.charAt(end);
                    if (KEYWORD_SPACE.indexOf(c) >= 0) {
                        break;
                    }
                    if (c == '\\') {
                        end++;
                        if (end >= s.length()) {
                            throw new ParseFailure("keyword", "invalid backslash");
                        }
                    }
                }
                val = unescapeKeyword(s.substring(0, end));
                s = end >= s.length() ? "" : s.substring(end + 1);
            } else {
                s = s.substring(1);
                int end = 0;
                for (; end < s.length(); end++) {
                    if (s.charAt(end) == '\'') {
                        break;
                    }
                    if (s.charAt(end) == '\\') {
                        end++;
                    }
                }
                if (end >= s.length()) {
                    throw new ParseFailure("keyword", "unterminated quoted string in connection info string");
                }
                val = unescapeKeyword(s.substring(0, end));
                s = s.substring(end + 1);
            }
            if (key.equals("dbname")) {
                key = "database";
            }
            if (key.isEmpty()) {
                throw new ParseFailure("keyword", "invalid keyword/value");
            }
            out.put(key, val);
        }
    }

    /** Backslash escapes, in pgconn's order: {@code \\} then {@code \'}. */
    private static String unescapeKeyword(String raw) {
        return raw.replace("\\\\", "\\").replace("\\'", "'");
    }

    /** pgx {@code isIPOnly}: Go {@code net.ParseIP} of the token with brackets trimmed, or a token with no colon. */
    private static boolean isIpOnly(String host) {
        if (host.indexOf(':') < 0) {
            return true;
        }
        String trimmed = trimCutset(host, "[]");
        return GoAddr.parseAddr(trimmed) && trimmed.indexOf('%') < 0;
    }

    /** Go {@code net.SplitHostPort}. */
    private static String[] splitHostPort(String hostport) {
        int i = hostport.lastIndexOf(':');
        if (i < 0) {
            throw new ParseFailure("url", "missing port in address");
        }
        String host;
        int j = 0;
        int k = 0;
        if (hostport.charAt(0) == '[') {
            int end = hostport.indexOf(']');
            if (end < 0) {
                throw new ParseFailure("url", "missing ']' in address");
            }
            if (end + 1 == hostport.length()) {
                throw new ParseFailure("url", "missing port in address");
            } else if (end + 1 != i) {
                throw new ParseFailure("url", hostport.charAt(end + 1) == ':' ? "too many colons in address"
                        : "missing port in address");
            }
            host = hostport.substring(1, end);
            j = 1;
            k = end + 1;
        } else {
            host = hostport.substring(0, i);
            if (host.indexOf(':') >= 0) {
                throw new ParseFailure("url", "too many colons in address");
            }
        }
        if (hostport.indexOf('[', j) >= 0) {
            throw new ParseFailure("url", "unexpected '[' in address");
        }
        if (hostport.indexOf(']', k) >= 0) {
            throw new ParseFailure("url", "unexpected ']' in address");
        }
        return new String[] {host, hostport.substring(i + 1)};
    }

    /** pgconn {@code parsePort}: {@code ParseUint} base 10 bit size 16 (leading zeros allowed), then reject 0. */
    private static int parsePort(String s) {
        if (s == null || s.isEmpty()) {
            throw new ParseFailure("port", "invalid port: " + s);
        }
        int n = 0;
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c < '0' || c > '9') {
                throw new ParseFailure("port", "invalid port: " + s);
            }
            n = n * 10 + (c - '0');
            if (n > 65535) {
                throw new ParseFailure("port", "invalid port: " + s);
            }
        }
        if (n < 1) {
            throw new ParseFailure("port", "invalid port: " + s);
        }
        return n;
    }

    /**
     * pgconn {@code parseConnectTimeoutSetting}: {@code ParseInt} seconds, reject a negative. The driver multiplies
     * {@code connectTimeout} by 1000 in an {@code int}, so a value above {@link #MAX_CONNECT_TIMEOUT_S} would wrap to
     * a different timeout; it fails closed.
     */
    private static int parseConnectTimeout(String s) {
        long n;
        try {
            n = Long.parseLong(s);
        } catch (NumberFormatException e) {
            throw new ParseFailure("connect-timeout", "invalid connect_timeout");
        }
        if (n < 0) {
            throw new ParseFailure("connect-timeout", "invalid connect_timeout");
        }
        if (n > MAX_CONNECT_TIMEOUT_S) {
            throw new ParseFailure("connect-timeout",
                    "connect_timeout: more than " + MAX_CONNECT_TIMEOUT_S + " seconds is not supported");
        }
        return (int) n;
    }

    /** The largest {@code connectTimeout} whose milliseconds fit the driver's {@code int}. */
    static final int MAX_CONNECT_TIMEOUT_S = Integer.MAX_VALUE / 1000;

    /**
     * {@code read-write} and {@code read-only}: pgx runs {@code SHOW transaction_read_only}, and the driver's
     * {@code primary} and {@code secondary} test the same value. pgx's {@code primary}, {@code standby} and
     * {@code prefer-standby} run {@code select pg_is_in_recovery()}, which the driver does not.
     */
    private static String targetServerType(String v) {
        return switch (v) {
            case "any" -> "any";
            case "read-write" -> "primary";
            case "read-only" -> "secondary";
            case "primary", "standby", "prefer-standby" -> throw new ParseFailure("target_session_attrs",
                    "target_session_attrs=" + v + " is not supported");
            default -> throw new ParseFailure("target-session-attrs", "target_session_attrs: " + v);
        };
    }

    private static boolean explicit(Map<String, String> conn, Map<String, String> env, String key) {
        return conn.containsKey(key) || env.containsKey(key);
    }

    private static void rejectIfExplicit(Map<String, String> conn, Map<String, String> env, String key) {
        if (explicit(conn, env, key)) {
            throw new ParseFailure(key, key);
        }
    }

    /** {@code strconv.ParseInt} base 10, bit size 32. */
    private static int parseInt32(String s, String errorClass, String key) {
        try {
            long n = Long.parseLong(s);
            if (n < Integer.MIN_VALUE || n > Integer.MAX_VALUE) {
                throw new NumberFormatException(s);
            }
            return (int) n;
        } catch (NumberFormatException e) {
            throw new ParseFailure(errorClass, "cannot parse " + key);
        }
    }

    private static int parsePoolMax(String s) {
        int n = parseInt32(s, "pool-max-conns-parse", "pool_max_conns");
        if (n < 1) {
            throw new ParseFailure("pool-max-conns-small", "pool_max_conns too small");
        }
        return n;
    }

    /** Go {@code time.ParseDuration}. */
    private static long parseDuration(String orig, String errorClass, String key) {
        try {
            return parseGoDuration(orig);
        } catch (IllegalArgumentException e) {
            throw new ParseFailure(errorClass, "cannot parse " + key);
        }
    }

    private static final long U63 = Long.MIN_VALUE; // 1<<63 as an unsigned value

    /** Go 1.26 {@code time.ParseDuration}, with its unsigned 64-bit arithmetic. */
    static long parseGoDuration(String orig) {
        String s = orig;
        boolean neg = false;
        if (!s.isEmpty() && (s.charAt(0) == '-' || s.charAt(0) == '+')) {
            neg = s.charAt(0) == '-';
            s = s.substring(1);
        }
        if (s.equals("0")) {
            return 0L;
        }
        if (s.isEmpty()) {
            throw new IllegalArgumentException(orig);
        }
        long d = 0;
        while (!s.isEmpty()) {
            char lead = s.charAt(0);
            if (lead != '.' && (lead < '0' || lead > '9')) {
                throw new IllegalArgumentException(orig);
            }
            int i = 0;
            long v = 0;
            while (i < s.length() && s.charAt(i) >= '0' && s.charAt(i) <= '9') {
                if (Long.compareUnsigned(v, Long.divideUnsigned(U63, 10)) > 0) {
                    throw new IllegalArgumentException(orig);
                }
                v = v * 10 + (s.charAt(i) - '0');
                if (Long.compareUnsigned(v, U63) > 0) {
                    throw new IllegalArgumentException(orig);
                }
                i++;
            }
            boolean pre = i > 0;
            s = s.substring(i);
            long f = 0;
            double scale = 1;
            boolean post = false;
            if (!s.isEmpty() && s.charAt(0) == '.') {
                s = s.substring(1);
                int j = 0;
                boolean overflow = false;
                while (j < s.length() && s.charAt(j) >= '0' && s.charAt(j) <= '9') {
                    char c = s.charAt(j++);
                    if (overflow) {
                        continue;
                    }
                    if (Long.compareUnsigned(f, Long.MAX_VALUE / 10) > 0) {
                        overflow = true;
                        continue;
                    }
                    long y = f * 10 + (c - '0');
                    if (Long.compareUnsigned(y, U63) > 0) {
                        overflow = true;
                        continue;
                    }
                    f = y;
                    scale *= 10;
                }
                post = j > 0;
                s = s.substring(j);
            }
            if (!pre && !post) {
                throw new IllegalArgumentException(orig);
            }
            int u = 0;
            while (u < s.length()) {
                char c = s.charAt(u);
                if (c == '.' || (c >= '0' && c <= '9')) {
                    break;
                }
                u++;
            }
            if (u == 0) {
                throw new IllegalArgumentException(orig);
            }
            long unit = durationUnit(s.substring(0, u));
            s = s.substring(u);
            if (Long.compareUnsigned(v, Long.divideUnsigned(U63, unit)) > 0) {
                throw new IllegalArgumentException(orig);
            }
            v *= unit;
            if (f != 0) {
                double fd = f < 0 ? 9.223372036854775808E18 : (double) f;
                v += (long) (fd * ((double) unit / scale));
                if (Long.compareUnsigned(v, U63) > 0) {
                    throw new IllegalArgumentException(orig);
                }
            }
            d += v;
            if (Long.compareUnsigned(d, U63) > 0) {
                throw new IllegalArgumentException(orig);
            }
        }
        if (neg) {
            return -d;
        }
        if (d < 0) {
            throw new IllegalArgumentException(orig);
        }
        return d;
    }

    private static long durationUnit(String unit) {
        return switch (unit) {
            case "ns" -> 1L;
            case "us", "µs", "μs" -> 1_000L;
            case "ms" -> 1_000_000L;
            case "s" -> 1_000_000_000L;
            case "m" -> 60_000_000_000L;
            case "h" -> 3_600_000_000_000L;
            default -> throw new IllegalArgumentException(unit);
        };
    }

    private static boolean absolutePath(String host) {
        if (host.startsWith("/")) {
            return true;
        }
        return host.length() >= 3
                && host.charAt(0) >= 'A' && host.charAt(0) <= 'Z'
                && host.charAt(1) == ':'
                && host.charAt(2) == '\\';
    }

    private static List<String> splitComma(String value) {
        if (value.isEmpty()) {
            return List.of("");
        }
        String[] parts = value.split(",", -1);
        List<String> out = new ArrayList<>(parts.length);
        Collections.addAll(out, parts);
        return out;
    }

    /**
     * {@code searchPath} includes {@code search_path} (the differential snapshot). The driver {@code options}
     * property omits it, because that key is {@code currentSchema}.
     */
    private static boolean runtimeKey(String key, boolean searchPath) {
        if (NOT_RUNTIME.contains(key) || POOL_KEYS.contains(key) || PGX_KEYS.contains(key)
                || key.equals("application_name")) {
            return false;
        }
        return searchPath || !key.equals("search_path");
    }

    /** Connection-string keys in their order, then environment-only keys sorted. */
    private static List<String> runtimeOrder(Map<String, String> conn, Map<String, String> env, boolean searchPath) {
        LinkedHashSet<String> keys = new LinkedHashSet<>();
        for (String key : conn.keySet()) {
            if (runtimeKey(key, searchPath)) {
                keys.add(key);
            }
        }
        List<String> envOnly = new ArrayList<>();
        for (String key : env.keySet()) {
            if (runtimeKey(key, searchPath) && !conn.containsKey(key)) {
                envOnly.add(key);
            }
        }
        Collections.sort(envOnly);
        keys.addAll(envOnly);
        return new ArrayList<>(keys);
    }

    private static void copyIfPresent(Properties props, String key, String value) {
        if (value != null && !value.isEmpty()) {
            props.setProperty(key, value);
        }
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

    private static String canonical(String host, int port, String database, String user, boolean maskUser,
            String password, String sslmode, String tlsRoots, int connectTimeout, String applicationName, String target,
            boolean maxSet,
            int max, int min, int minIdle, long lifetimeNs, long idleNs, long healthNs, long jitterNs,
            int statementCache,
            int descriptionCache, String queryMode, Map<String, String> conn, Map<String, String> env,
            Map<String, String> merged) {
        StringBuilder b = new StringBuilder();
        line(b, "host", host);
        line(b, "port", Integer.toString(port));
        line(b, "database", database);
        line(b, "user", maskUser ? "os-user" : user);
        line(b, "password_set", password.isEmpty() ? "false" : "true");
        line(b, "password_sha256", password.isEmpty() ? "" : sha256(password));
        line(b, "sslmode", sslmode);
        line(b, "tls_roots", tlsRoots);
        line(b, "connect_timeout_s", Integer.toString(connectTimeout));
        line(b, "application_name", applicationName);
        line(b, "target_session_attrs", target);
        line(b, "pool_max_conns", maxSet ? Integer.toString(max) : "default");
        line(b, "pool_min_conns", Integer.toString(min));
        line(b, "pool_min_idle_conns", Integer.toString(minIdle));
        line(b, "pool_max_conn_lifetime_ns", Long.toString(lifetimeNs));
        line(b, "pool_max_conn_idle_time_ns", Long.toString(idleNs));
        line(b, "pool_health_check_period_ns", Long.toString(healthNs));
        line(b, "pool_max_conn_lifetime_jitter_ns", Long.toString(jitterNs));
        line(b, "statement_cache_capacity", Integer.toString(statementCache));
        line(b, "description_cache_capacity", Integer.toString(descriptionCache));
        line(b, "default_query_exec_mode", queryMode);
        TreeMap<String, String> runtime = new TreeMap<>();
        for (String key : runtimeOrder(conn, env, true)) {
            runtime.put(key, merged.getOrDefault(key, ""));
        }
        for (Map.Entry<String, String> e : runtime.entrySet()) {
            b.append("runtime ").append(e.getKey()).append('=').append(e.getValue()).append('\n');
        }
        return b.toString();
    }

    private static void line(StringBuilder b, String key, String value) {
        b.append(key).append('=').append(value).append('\n');
    }

    static String sha256(String value) {
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(value.getBytes(StandardCharsets.UTF_8));
            return HexFormat.of().formatHex(digest);
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static String trimLeft(String s, char c) {
        int i = 0;
        while (i < s.length() && s.charAt(i) == c) {
            i++;
        }
        return s.substring(i);
    }

    private static String trimLeftCutset(String s, String cut) {
        int i = 0;
        while (i < s.length() && cut.indexOf(s.charAt(i)) >= 0) {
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

    /** Go {@code net/netip} literal parsers (syntax only). */
    static final class GoAddr {
        private GoAddr() {
        }

        /** {@code netip.ParseAddr}: IPv4, or IPv6 with an optional non-empty zone. */
        static boolean parseAddr(String s) {
            for (int i = 0; i < s.length(); i++) {
                char c = s.charAt(i);
                if (c == '.') {
                    return parseIPv4(s);
                }
                if (c == ':') {
                    return parseIPv6(s);
                }
                if (c == '%') {
                    return false;
                }
            }
            return false;
        }

        static boolean parseIPv4(String s) {
            return ipv4Fields(s, 0, s.length());
        }

        private static boolean ipv4Fields(String in, int off, int end) {
            int val = 0;
            int pos = 0;
            int digits = 0;
            for (int i = off; i < end; i++) {
                char c = in.charAt(i);
                if (c >= '0' && c <= '9') {
                    if (digits == 1 && val == 0) {
                        return false;
                    }
                    val = val * 10 + (c - '0');
                    digits++;
                    if (val > 255) {
                        return false;
                    }
                } else if (c == '.') {
                    if (i == off || i == end - 1 || in.charAt(i - 1) == '.') {
                        return false;
                    }
                    if (pos == 3) {
                        return false;
                    }
                    pos++;
                    val = 0;
                    digits = 0;
                } else {
                    return false;
                }
            }
            return pos >= 3;
        }

        static boolean parseIPv6(String in) {
            String s = in;
            String zone = "";
            int pct = s.indexOf('%');
            if (pct >= 0) {
                zone = s.substring(pct + 1);
                s = s.substring(0, pct);
                if (zone.isEmpty()) {
                    return false;
                }
            }
            int ellipsis = -1;
            if (s.length() >= 2 && s.charAt(0) == ':' && s.charAt(1) == ':') {
                ellipsis = 0;
                s = s.substring(2);
                if (s.isEmpty()) {
                    return true;
                }
            }
            int i = 0;
            while (i < 16) {
                int off = 0;
                int acc = 0;
                for (; off < s.length(); off++) {
                    int h = hex((byte) s.charAt(off));
                    if (s.charAt(off) > 0x7f || h < 0) {
                        break;
                    }
                    acc = (acc << 4) + h;
                    if (off > 3 || acc > 0xffff) {
                        return false;
                    }
                }
                if (off == 0) {
                    return false;
                }
                if (off < s.length() && s.charAt(off) == '.') {
                    if (ellipsis < 0 && i != 12) {
                        return false;
                    }
                    if (i + 4 > 16) {
                        return false;
                    }
                    int end = in.length() - (zone.isEmpty() ? 0 : zone.length() + 1);
                    if (!ipv4Fields(in, end - s.length(), end)) {
                        return false;
                    }
                    s = "";
                    i += 4;
                    break;
                }
                i += 2;
                s = s.substring(off);
                if (s.isEmpty()) {
                    break;
                }
                if (s.charAt(0) != ':' || s.length() == 1) {
                    return false;
                }
                s = s.substring(1);
                if (s.charAt(0) == ':') {
                    if (ellipsis >= 0) {
                        return false;
                    }
                    ellipsis = i;
                    s = s.substring(1);
                    if (s.isEmpty()) {
                        break;
                    }
                }
            }
            if (!s.isEmpty()) {
                return false;
            }
            if (i < 16) {
                return ellipsis >= 0;
            }
            return ellipsis < 0;
        }
    }

    /** Reads a file named by a setting. */
    @FunctionalInterface
    interface FileReader {
        byte[] read(String path) throws IOException;
    }

    /** Where a parse reads the machine: environment, default-host directories, OS user, files, optional home files. */
    static final class Sources {
        final Map<String, String> env;
        final List<String> hostDirs;
        final String osUser;
        /** Set only when a {@code .pgpass} file is present. The path is never copied into an error. */
        final String passfile;
        final String sslCert;
        final String sslKey;
        final String sslRoot;
        /**
         * The driver's own default client pair exists: {@code postgresql.crt} and {@code postgresql.pk8} in the
         * account's {@code .postgresql} directory. Never a path, so it cannot reach an error.
         */
        final boolean driverClientPair;
        final FileReader files;

        Sources(Map<String, String> env, List<String> hostDirs, String osUser, String passfile, String sslCert,
                String sslKey, String sslRoot) {
            this(env, hostDirs, osUser, passfile, sslCert, sslKey, sslRoot, false, path -> {
                throw new NoSuchFileException(path);
            });
        }

        Sources(Map<String, String> env, List<String> hostDirs, String osUser, String passfile, String sslCert,
                String sslKey, String sslRoot, FileReader files) {
            this(env, hostDirs, osUser, passfile, sslCert, sslKey, sslRoot, false, files);
        }

        Sources(Map<String, String> env, List<String> hostDirs, String osUser, String passfile, String sslCert,
                String sslKey, String sslRoot, boolean driverClientPair, FileReader files) {
            this.env = env;
            this.hostDirs = hostDirs;
            this.osUser = osUser;
            this.passfile = passfile;
            this.sslCert = sslCert;
            this.sslKey = sslKey;
            this.sslRoot = sslRoot;
            this.driverClientPair = driverClientPair;
            this.files = files;
        }

        /** The same sources, reading files only from {@code contents} (any other path does not exist). */
        Sources withFiles(Map<String, byte[]> contents) {
            return new Sources(env, hostDirs, osUser, passfile, sslCert, sslKey, sslRoot, driverClientPair, path -> {
                byte[] data = contents.get(path);
                if (data == null) {
                    throw new NoSuchFileException(path);
                }
                return data.clone();
            });
        }

        /** The same sources with the driver's default client pair present. */
        Sources withDriverClientPair() {
            return new Sources(env, hostDirs, osUser, passfile, sslCert, sslKey, sslRoot, true, files);
        }

        /** The process environment, the account's home directory ({@code user.home}) and the OS user. */
        static Sources system() {
            String home = System.getProperty("user.home", "");
            return system(home.isEmpty() ? null : Path.of(home), System.getenv());
        }

        /**
         * The machine's sources with an explicit home directory and environment (tests use a temporary home and an
         * empty environment). {@code home} null means no home files.
         */
        static Sources system(Path home, Map<String, String> processEnv) {
            Map<String, String> env = new LinkedHashMap<>();
            for (String name : ENV_KEYS.keySet()) {
                String value = processEnv.get(name);
                if (value != null && !value.isEmpty()) {
                    env.put(name, value);
                }
            }
            List<String> dirs = new ArrayList<>();
            for (String candidate : DEFAULT_HOST_CANDIDATES) {
                if (Files.exists(Path.of(candidate))) {
                    dirs.add(candidate);
                }
            }
            String user = System.getProperty("user.name", "");
            String passfile = null;
            String sslCert = null;
            String sslKey = null;
            String sslRoot = null;
            boolean driverPair = false;
            if (home != null) {
                Path pgpass = home.resolve(".pgpass");
                if (Files.exists(pgpass)) {
                    passfile = pgpass.toString();
                }
                Path cert = home.resolve(".postgresql").resolve("postgresql.crt");
                Path key = home.resolve(".postgresql").resolve("postgresql.key");
                if (Files.exists(cert) && Files.exists(key)) {
                    sslCert = cert.toString();
                    sslKey = key.toString();
                }
                driverPair = driverDefaultPair(home.resolve(".postgresql"));
                Path root = home.resolve(".postgresql").resolve("root.crt");
                if (Files.exists(root)) {
                    sslRoot = root.toString();
                }
            }
            return new Sources(env, dirs, user, passfile, sslCert, sslKey, sslRoot, driverPair,
                    path -> Files.readAllBytes(Path.of(path)));
        }

        /**
         * The driver's {@code LibPQFactory} defaults when no {@code sslcert} or {@code sslkey} property is set (PgUrl
         * never sets them): {@code postgresql.crt} with the key {@code postgresql.pk8}. The driver presents them only
         * when both exist.
         */
        static boolean driverDefaultPair(Path dir) {
            return Files.exists(dir.resolve("postgresql.crt")) && Files.exists(dir.resolve("postgresql.pk8"));
        }

        /**
         * Fixed user {@code dbuser}, no home files, no readable files. {@code hostDirs} are the candidates that
         * exist.
         */
        static Sources test(Map<String, String> env, List<String> hostDirs) {
            return new Sources(env, hostDirs, "dbuser", null, null, null, null);
        }
    }

    static final class Built {
        final PgUrl url;
        final String canonical;

        Built(PgUrl url, String canonical) {
            this.url = url;
            this.canonical = canonical;
        }
    }

    /** A rejected connection string. {@link #errorClass} is the shared class name; the message names the setting. */
    static final class ParseFailure extends IllegalArgumentException {
        final String errorClass;

        ParseFailure(String errorClass, String message) {
            super(message);
            this.errorClass = errorClass;
        }

        String errorClass() {
            return errorClass;
        }
    }
}
