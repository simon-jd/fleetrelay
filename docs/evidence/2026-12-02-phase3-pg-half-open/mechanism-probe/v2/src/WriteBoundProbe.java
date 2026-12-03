import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.SQLException;
import java.sql.Statement;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Properties;
import java.util.concurrent.Executor;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

/**
 * P3-3 design v2 measurement (single observation, design input, not a performance result).
 * A statement that starts after a proxy freeze (the proxy stops copying; its kernel buffers fill, as in the
 * repository's FreezingTcpProxy): read deadline alone versus a deadline watchdog that aborts the physical connection.
 * Usage: java -cp pgjdbc.jar WriteBoundProbe.java host port user password db
 */
public final class WriteBoundProbe {
    static String host, user, password, db;
    static int port;
    static final long CAP_MS = 12_000;
    static final Executor VIRTUAL = r -> Thread.ofVirtual().start(r);

    public static void main(String[] a) throws Exception {
        host = a[0]; port = Integer.parseInt(a[1]); user = a[2]; password = a[3]; db = a[4];
        System.out.println("# java " + System.getProperty("java.version") + ", pgjdbc "
                + org.postgresql.util.DriverInfo.DRIVER_VERSION + ", cap " + CAP_MS + " ms");
        try (Connection c = DriverManager.getConnection(url(port), props(0))) {
            c.createStatement().execute("CREATE TABLE IF NOT EXISTS probe_blob (b bytea)");
        }
        run("insert 1 MiB", 1 << 20, 3, false);
        run("insert 32 MiB", 32 << 20, 3, false);
        run("insert 32 MiB", 32 << 20, 3, true);
        run("select 1", 0, 0, true);
        overhead();
    }

    static String url(int p) { return "jdbc:postgresql://127.0.0.1:" + p + "/" + db; }

    static Properties props(int socketTimeout) {
        Properties p = new Properties();
        p.setProperty("user", user);
        p.setProperty("password", password);
        p.setProperty("sslmode", "disable");
        if (socketTimeout > 0) p.setProperty("socketTimeout", String.valueOf(socketTimeout));
        return p;
    }

    /** bytes = 0 runs SELECT 1. socketTimeout in seconds (0 = none). watchdog aborts the connection at 3 s. */
    static void run(String what, int bytes, int socketTimeout, boolean watchdog) throws Exception {
        Freezer proxy = new Freezer(new InetSocketAddress(host, port));
        Connection c = DriverManager.getConnection(url(proxy.port()), props(socketTimeout));
        try (Statement st = c.createStatement()) { st.execute("SELECT 1"); }
        proxy.freeze();
        ScheduledThreadPoolExecutor dog = new ScheduledThreadPoolExecutor(1);
        AtomicReference<String> outcome = new AtomicReference<>();
        long t0 = System.nanoTime();
        Thread q = Thread.ofVirtual().start(() -> {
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
        });
        ScheduledFuture<?> f = watchdog ? dog.schedule(() -> {
            try { c.abort(VIRTUAL); } catch (SQLException e) { System.out.println("abort failed " + e); }
        }, 3000, TimeUnit.MILLISECONDS) : null;
        boolean ended = q.join(Duration.ofMillis(CAP_MS));
        long ms = (System.nanoTime() - t0) / 1_000_000;
        String mech = (socketTimeout > 0 ? "socketTimeout=" + socketTimeout : "no socketTimeout")
                + (watchdog ? " + watchdog abort at 3000 ms" : "");
        if (ended) {
            System.out.println(what + " | " + mech + " | ended after " + ms + " ms: " + outcome.get()
                    + "; isClosed=" + c.isClosed());
        } else {
            System.out.println(what + " | " + mech + " | STILL BLOCKED at " + ms + " ms; isClosed=" + c.isClosed());
        }
        if (f != null) f.cancel(false);
        dog.shutdownNow();
        c.abort(Runnable::run);
        q.join(Duration.ofSeconds(5));
        proxy.close();
    }

    /** schedule + cancel cost of one store-call watchdog entry (removeOnCancel), single thread and 8 threads. */
    static void overhead() throws Exception {
        ScheduledThreadPoolExecutor dog = new ScheduledThreadPoolExecutor(1);
        dog.setRemoveOnCancelPolicy(true);
        Runnable nop = () -> { };
        for (int threads : new int[] {1, 8}) {
            int per = 2_000_000 / threads;
            for (int round = 0; round < 2; round++) {   // round 0 is warm-up, not reported
                List<Thread> ts = new ArrayList<>();
                long t0 = System.nanoTime();
                for (int i = 0; i < threads; i++) {
                    ts.add(Thread.ofPlatform().start(() -> {
                        for (int k = 0; k < per; k++) dog.schedule(nop, 35, TimeUnit.SECONDS).cancel(false);
                    }));
                }
                for (Thread t : ts) t.join();
                long ns = System.nanoTime() - t0;
                if (round == 1) {
                    System.out.println("watchdog schedule+cancel | " + threads + " thread(s), " + per * threads
                            + " pairs | " + (ns / (per * threads)) + " ns per pair (wall), queue after: "
                            + dog.getQueue().size());
                }
            }
        }
        dog.shutdownNow();
    }

    /** Pause-only proxy like FreezingTcpProxy: on freeze the pumps stop after their current read. */
    static final class Freezer implements AutoCloseable {
        final ServerSocket listen = new ServerSocket(0, 16, InetAddress.getLoopbackAddress());
        final List<Socket> sockets = new ArrayList<>();
        volatile boolean frozen;
        Freezer(InetSocketAddress upstream) throws IOException {
            Thread.ofPlatform().daemon().start(() -> {
                while (!listen.isClosed()) {
                    try {
                        Socket c = listen.accept();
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
        void freeze() { frozen = true; }
        void pump(Socket from, Socket to) {
            byte[] buf = new byte[8192];
            try {
                InputStream in = from.getInputStream();
                OutputStream out = to.getOutputStream();
                int n;
                while ((n = in.read(buf)) >= 0) {
                    while (frozen) Thread.sleep(50);
                    out.write(buf, 0, n);
                }
            } catch (IOException | InterruptedException e) { /* closed */ }
        }
        @Override public void close() throws IOException {
            listen.close();
            synchronized (sockets) { for (Socket s : sockets) s.close(); }
        }
    }
}
