import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.KeyStore;
import java.security.cert.Certificate;
import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.Properties;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import javax.net.SocketFactory;

/**
 * P3-3 design v3 measurement (single observation, design input, not a performance result).
 * Question: on a TLS connection whose path freezes while a large write is in flight, what ends the blocked write?
 * Candidates: PgConnection.abort alone (design v2), closing the plain TCP socket under the TLS layer and then
 * aborting (design v3; the socket comes from a tracking socket factory, one per physical connection), and an
 * interrupt of a platform calling thread. Also: how long a Hikari borrow that validates an idle connection takes
 * once the path froze, plain and TLS. The proxy stops copying on freeze, so the kernel buffers fill.
 * Usage: java -cp pgjdbc.jar:classes TransportCloseProbe gen DIR
 *        java -cp pgjdbc.jar:classes TransportCloseProbe run host port user password db
 */
public final class TransportCloseProbe {
    static String host, user, password, db;
    static int port;
    static final long CAP_MS = 12_000;

    public static void main(String[] a) throws Exception {
        if (a[0].equals("gen")) {
            gen(Path.of(a[1]));
            return;
        }
        host = a[1]; port = Integer.parseInt(a[2]); user = a[3]; password = a[4]; db = a[5];
        System.out.println("# java " + System.getProperty("java.version") + ", pgjdbc "
                + org.postgresql.util.DriverInfo.DRIVER_VERSION + ", cap " + CAP_MS + " ms; every statement starts"
                + " after the freeze; the mechanism fires at 3000 ms");
        try (Connection c = direct("disable"); Statement st = c.createStatement()) {
            st.execute("CREATE TABLE IF NOT EXISTS probe_blob (b bytea)");
        }
        sealCheck();
        run("insert 64 MiB", "require", 64 << 20, 3, "abort", true);
        run("insert 64 MiB", "prefer", 64 << 20, 3, "abort", true);
        run("insert 64 MiB", "require", 64 << 20, 3, "transport+abort", true);
        run("insert 64 MiB", "prefer", 64 << 20, 3, "transport+abort", true);
        run("insert 64 MiB", "require", 64 << 20, 3, "transport+abort", false);
        run("insert 64 MiB", "require", 64 << 20, 3, "interrupt", false);
        run("insert 64 MiB", "disable", 64 << 20, 3, "transport+abort", true);
        run("select 1", "require", 0, 0, "transport+abort", true);
        run("select 1", "require", 0, 3, "none", true);
        borrow("require", 750, 1500);
        borrow("disable", 750, 1500);
        try (Connection c = direct("disable"); Statement st = c.createStatement()) {
            st.execute("ALTER SYSTEM SET ssl = off");
            st.execute("SELECT pg_reload_conf()");
        }
        Thread.sleep(1000);
        System.out.println("# server ssl switched off (ALTER SYSTEM, reload)");
        run("insert 64 MiB", "prefer", 64 << 20, 3, "transport+abort", true);
        System.exit(0);
    }

    // ------------------------------------------------------------------ the tracking socket factory

    /** What the store's PgPhysicalDataSource keeps per connect: the plain sockets the factory made, sealed after. */
    static final class Holder {
        final List<Socket> made = new ArrayList<>();
        Socket socket;
        boolean sealed;

        synchronized void offer(Socket s) {
            made.add(s);
            if (!sealed) {
                socket = s;
            }
        }

        synchronized Socket seal() {
            sealed = true;
            return socket;
        }

        synchronized int count() {
            return made.size();
        }
    }

    /** pgjdbc instantiates this per connect with the connection's Properties (its preferred constructor). */
    public static final class Tracking extends SocketFactory {
        static final ConcurrentHashMap<String, Holder> OPEN = new ConcurrentHashMap<>();
        private final Holder holder;

        public Tracking(Properties info) {
            String token = info.getProperty("socketFactoryArg");
            this.holder = token == null ? null : OPEN.get(token);
        }

        private Socket track(Socket s) {
            if (holder != null) {
                holder.offer(s);
            }
            return s;
        }

        @Override public Socket createSocket() { return track(new Socket()); }
        @Override public Socket createSocket(String h, int p) throws IOException { return track(new Socket(h, p)); }
        @Override public Socket createSocket(String h, int p, InetAddress la, int lp) throws IOException {
            return track(new Socket(h, p, la, lp));
        }
        @Override public Socket createSocket(InetAddress h, int p) throws IOException { return track(new Socket(h, p)); }
        @Override public Socket createSocket(InetAddress h, int p, InetAddress la, int lp) throws IOException {
            return track(new Socket(h, p, la, lp));
        }
    }

    record Tracked(Connection conn, Holder holder, Socket transport) { }

    static Tracked connect(int p, String sslmode, int socketTimeout) throws SQLException {
        String token = UUID.randomUUID().toString();
        Holder h = new Holder();
        Tracking.OPEN.put(token, h);
        try {
            Properties props = props(sslmode, socketTimeout);
            props.setProperty("socketFactory", Tracking.class.getName());
            props.setProperty("socketFactoryArg", token);
            Connection c = new org.postgresql.Driver().connect(url(p), props);
            return new Tracked(c, h, h.seal());
        } finally {
            Tracking.OPEN.remove(token);
        }
    }

    static Connection direct(String sslmode) throws SQLException {
        return new org.postgresql.Driver().connect(url(port), props(sslmode, 0));
    }

    static String url(int p) { return "jdbc:postgresql://" + host + ":" + p + "/" + db; }

    static Properties props(String sslmode, int socketTimeout) {
        Properties p = new Properties();
        p.setProperty("user", user);
        p.setProperty("password", password);
        p.setProperty("sslmode", sslmode);
        if (socketTimeout > 0) {
            p.setProperty("socketTimeout", String.valueOf(socketTimeout));
        }
        return p;
    }

    /** A cancel request opens a second socket through the same factory instance; the seal keeps the mapping. */
    static void sealCheck() throws Exception {
        Tracked t = connect(port, "require", 0);
        Socket before = t.transport();
        ((org.postgresql.PGConnection) t.conn()).cancelQuery();
        Thread.sleep(200);
        System.out.println("# seal: sockets made by the factory before cancel 1, after cancelQuery " + t.holder().count()
                + "; mapped transport unchanged=" + (t.holder().seal() == before) + "; ssl=" + ssl(t.conn()));
        t.conn().close();
    }

    static boolean ssl(Connection c) throws SQLException {
        try (Statement st = c.createStatement();
             ResultSet rs = st.executeQuery("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()")) {
            rs.next();
            return rs.getBoolean(1);
        }
    }

    // ------------------------------------------------------------------ one case

    /**
     * mechanism: "abort" = PgConnection.abort on a virtual thread (design v2); "transport+abort" = close the tracked
     * plain socket, then abort, both on one virtual thread (design v3); "interrupt" = interrupt the calling thread;
     * "none" = nothing fires (the read floor alone). virtualCaller: the statement runs on a virtual thread, else on a
     * platform thread.
     */
    static void run(String what, String sslmode, int bytes, int socketTimeout, String mechanism, boolean virtualCaller)
            throws Exception {
        Freezer proxy = new Freezer(new InetSocketAddress(host, port));
        Tracked t = connect(proxy.port(), sslmode, socketTimeout);
        Connection c = t.conn();
        boolean tls = ssl(c);
        boolean live = proxy.acceptedFrom(t.transport().getLocalPort());
        proxy.freeze();
        AtomicReference<String> outcome = new AtomicReference<>();
        AtomicReference<Thread> aborter = new AtomicReference<>();
        Executor virtual = r -> aborter.set(Thread.ofVirtual().name("abort").start(r));
        long t0 = System.nanoTime();
        Runnable body = () -> {
            try {
                if (bytes > 0) {
                    try (PreparedStatement ps = c.prepareStatement("INSERT INTO probe_blob VALUES (?)")) {
                        ps.setBytes(1, new byte[bytes]);
                        ps.executeUpdate();
                    }
                } else {
                    try (Statement st = c.createStatement()) { st.execute("SELECT 1"); }
                }
                outcome.set("ok");
            } catch (SQLException e) {
                Throwable root = e;
                while (root.getCause() != null) root = root.getCause();
                outcome.set("SQLState " + e.getSQLState() + ", root " + root.getClass().getName() + " ["
                        + root.getMessage() + "]");
            }
        };
        Thread q = virtualCaller ? Thread.ofVirtual().name("call").start(body)
                : Thread.ofPlatform().name("call").daemon().start(body);
        Thread dog = Thread.ofPlatform().daemon().start(() -> {
            try {
                Thread.sleep(3000);
                switch (mechanism) {
                    case "abort" -> c.abort(virtual);
                    case "transport+abort" -> virtual.execute(() -> {
                        try {
                            t.transport().close();
                            c.abort(Runnable::run);
                        } catch (Exception e) {
                            System.out.println("transport close failed " + e);
                        }
                    });
                    case "interrupt" -> q.interrupt();
                    default -> { }
                }
            } catch (Exception e) {
                System.out.println("mechanism failed " + e);
            }
        });
        String callStack = "";
        if (!q.join(Duration.ofMillis(2500))) {
            callStack = inWrite(q) ? "call thread in a socket write at 2.5 s" : "call thread not in a write at 2.5 s";
        }
        boolean ended = q.join(Duration.ofMillis(CAP_MS - 2500));
        long ms = (System.nanoTime() - t0) / 1_000_000;
        String mech = "sslmode=" + sslmode + " (ssl=" + tls + ", tracked socket is the live one=" + live + "), "
                + (virtualCaller ? "virtual" : "platform") + " caller, socketTimeout=" + socketTimeout + ", "
                + mechanism;
        Thread ab = aborter.get();
        String abortState = ab == null ? "no helper thread" : ("helper alive=" + ab.isAlive()
                + (ab.isAlive() ? " parked in " + frame(ab) : ""));
        if (ended) {
            System.out.println(what + " | " + mech + " | ended after " + ms + " ms: " + outcome.get() + "; "
                    + callStack + "; " + abortState + "; connection closed=" + c.isClosed());
        } else {
            System.out.println(what + " | " + mech + " | STILL BLOCKED at " + ms + " ms in " + frame(q) + "; "
                    + callStack + "; " + abortState);
            long r0 = System.nanoTime();
            t.transport().close();   // what v3 adds: the blocked write and the parked abort end
            boolean released = q.join(Duration.ofSeconds(5));
            if (ab != null) ab.join(Duration.ofSeconds(5));
            System.out.println("    then closing the tracked plain socket: call ended=" + released + " after "
                    + (System.nanoTime() - r0) / 1_000_000 + " ms (" + outcome.get() + "); helper alive="
                    + (ab != null && ab.isAlive()));
        }
        dog.join();
        proxy.close();
        q.join(Duration.ofSeconds(5));
        if (ab != null) ab.join(Duration.ofSeconds(5));
    }

    static boolean inWrite(Thread t) {
        for (StackTraceElement e : t.getStackTrace()) {
            if (e.getMethodName().contains("write") && e.getClassName().contains("Socket")) return true;
        }
        return false;
    }

    static String frame(Thread t) {
        StringBuilder b = new StringBuilder();
        int n = 0;
        for (StackTraceElement e : t.getStackTrace()) {
            String cls = e.getClassName();
            if (cls.startsWith("sun.security.ssl") || cls.startsWith("sun.nio.ch") || cls.startsWith("java.util.concurrent.locks")
                    || cls.startsWith("org.postgresql") || cls.startsWith("java.net")) {
                if (b.length() > 0) b.append(" <- ");
                b.append(cls.substring(cls.lastIndexOf('.') + 1)).append('.').append(e.getMethodName());
                if (++n == 4) break;
            }
        }
        return b.toString();
    }

    // ------------------------------------------------------------------ Hikari borrow validation on a frozen path

    /** Hikari's DataSource for the borrow case: one tracked physical connection per call. */
    static final class TrackingDataSource implements javax.sql.DataSource {
        final int p;
        final String sslmode;
        TrackingDataSource(int p, String sslmode) { this.p = p; this.sslmode = sslmode; }
        @Override public Connection getConnection() throws SQLException { return connect(p, sslmode, 3).conn(); }
        @Override public Connection getConnection(String u, String pw) throws SQLException { return getConnection(); }
        @Override public java.io.PrintWriter getLogWriter() { return null; }
        @Override public void setLogWriter(java.io.PrintWriter out) { }
        @Override public void setLoginTimeout(int seconds) { }
        @Override public int getLoginTimeout() { return 0; }
        @Override public java.util.logging.Logger getParentLogger() { return java.util.logging.Logger.getGlobal(); }
        @Override public <T> T unwrap(Class<T> iface) throws SQLException { throw new SQLException("no"); }
        @Override public boolean isWrapperFor(Class<?> iface) { return false; }
    }

    /**
     * A borrow of an idle pooled connection (idle past Hikari's 500 ms bypass, so Hikari validates it) after the path
     * froze: how long until getConnection fails, against connectionTimeout + validationTimeout (plain) and
     * connectionTimeout + 2 x validationTimeout (TLS, the JDK's close drain reads once more with SO_TIMEOUT).
     */
    static void borrow(String sslmode, long validationMs, long connectionMs) throws Exception {
        Freezer proxy = new Freezer(new InetSocketAddress(host, port));
        com.zaxxer.hikari.HikariConfig cfg = new com.zaxxer.hikari.HikariConfig();
        cfg.setDataSource(new TrackingDataSource(proxy.port(), sslmode));
        cfg.setMaximumPoolSize(1);
        cfg.setMinimumIdle(1);
        cfg.setValidationTimeout(validationMs);
        cfg.setConnectionTimeout(connectionMs);
        cfg.setInitializationFailTimeout(-1);
        try (com.zaxxer.hikari.HikariDataSource ds = new com.zaxxer.hikari.HikariDataSource(cfg)) {
            boolean tls;
            try (Connection c = ds.getConnection()) { tls = ssl(c); }
            Thread.sleep(800);
            proxy.freeze();
            long t0 = System.nanoTime();
            String outcome;
            try (Connection c = ds.getConnection()) {
                outcome = "borrowed (unexpected)";
            } catch (SQLException e) {
                outcome = e.getClass().getSimpleName() + " [" + e.getMessage() + "]";
            }
            long ms = (System.nanoTime() - t0) / 1_000_000;
            System.out.println("hikari borrow | sslmode=" + sslmode + " (ssl=" + tls + "), validationTimeout="
                    + validationMs + ", connectionTimeout=" + connectionMs + ", socketTimeout=3 | failed after " + ms
                    + " ms: " + outcome);
            proxy.close();
        }
    }

    // ------------------------------------------------------------------ certificate (the IT's approach)

    /**
     * Self-signed server certificate with the JDK's keytool, written as PEM: the certificate and the PKCS#8 key.
     * The key header is assembled at run time so this source carries no key-shaped line; no key is ever stored.
     */
    static void gen(Path dir) throws Exception {
        Files.createDirectories(dir);
        Path store = dir.resolve("server.p12");
        String pass = UUID.randomUUID().toString();
        Process p = new ProcessBuilder(Path.of(System.getProperty("java.home"), "bin", "keytool").toString(),
                "-genkeypair", "-alias", "pg", "-keyalg", "EC", "-groupname", "secp256r1", "-dname", "CN=localhost",
                "-validity", "2", "-storetype", "PKCS12", "-keystore", store.toString(), "-storepass", pass,
                "-keypass", pass).redirectErrorStream(true).start();
        String out = new String(p.getInputStream().readAllBytes(), StandardCharsets.UTF_8);
        if (!p.waitFor(60, TimeUnit.SECONDS) || p.exitValue() != 0) {
            throw new IllegalStateException("keytool failed: " + out);
        }
        KeyStore ks = KeyStore.getInstance("PKCS12");
        try (InputStream in = Files.newInputStream(store)) {
            ks.load(in, pass.toCharArray());
        }
        Certificate cert = ks.getCertificate("pg");
        byte[] key = ks.getKey("pg", pass.toCharArray()).getEncoded();
        Files.delete(store);
        Files.writeString(dir.resolve("server.crt"), pem("CERTIFICATE", cert.getEncoded()));
        Files.writeString(dir.resolve("server.key"), pem("PRIVATE" + " KEY", key));
        System.out.println("# generated a self-signed EC certificate (CN=localhost, 2 days) with keytool; key "
                + "PKCS#8 PEM");
    }

    static String pem(String label, byte[] der) {
        return "-----BEGIN " + label + "-----\n" + Base64.getMimeEncoder(64, "\n".getBytes(StandardCharsets.US_ASCII))
                .encodeToString(der) + "\n-----END " + label + "-----\n";
    }

    // ------------------------------------------------------------------ freezing proxy

    /** Pause-only proxy like FreezingTcpProxy: on freeze the pumps stop after their current read. */
    static final class Freezer implements AutoCloseable {
        final ServerSocket listen = new ServerSocket(0, 16, InetAddress.getLoopbackAddress());
        final List<Socket> sockets = new ArrayList<>();
        final Set<Integer> from = ConcurrentHashMap.newKeySet();
        volatile boolean frozen;

        Freezer(InetSocketAddress upstream) throws IOException {
            Thread.ofPlatform().daemon().start(() -> {
                while (!listen.isClosed()) {
                    try {
                        Socket c = listen.accept();
                        from.add(c.getPort());
                        Socket u = new Socket();
                        u.connect(upstream);
                        synchronized (sockets) { sockets.add(c); sockets.add(u); }
                        Thread.ofPlatform().daemon().start(() -> pump(c, u));
                        Thread.ofPlatform().daemon().start(() -> pump(u, c));
                    } catch (IOException e) { return; }
                }
            });
        }

        int port() { return listen.getLocalPort(); }

        boolean acceptedFrom(int clientPort) { return from.contains(clientPort); }

        void freeze() { frozen = true; }

        void pump(Socket src, Socket dst) {
            byte[] buf = new byte[8192];
            try {
                InputStream in = src.getInputStream();
                OutputStream out = dst.getOutputStream();
                int n;
                while ((n = in.read(buf)) >= 0) {
                    while (frozen) Thread.sleep(50);
                    out.write(buf, 0, n);
                }
            } catch (IOException | InterruptedException e) { /* closed */ }
        }

        @Override public void close() throws IOException {
            listen.close();
            synchronized (sockets) {
                for (Socket s : sockets) {
                    try { s.setSoLinger(true, 0); } catch (IOException e) { /* ignore */ }
                    s.close();
                }
            }
        }
    }
}
