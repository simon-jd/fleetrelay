package probe;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.ResultSet;
import java.sql.Statement;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Properties;
import java.util.concurrent.atomic.AtomicReference;

/**
 * Design measurement for P3-3 (single observation, not a performance result). For each fault and each client-side
 * mechanism, a query that starts after the fault: how long until it ends, and how.
 *
 * Usage: HalfOpenProbe host port user password db container
 */
public final class HalfOpenProbe {

    static String host;
    static int port;
    static String user;
    static String password;
    static String db;
    static String container;
    static final long CAP_MS = 20_000;

    public static void main(String[] args) throws Exception {
        host = args[0];
        port = Integer.parseInt(args[1]);
        user = args[2];
        password = args[3];
        db = args[4];
        container = args[5];
        System.out.println("# java " + System.getProperty("java.version") + ", pgjdbc "
                + org.postgresql.util.DriverInfo.DRIVER_VERSION + ", cap " + CAP_MS + " ms");
        String[] mechanisms = {"none", "keepalive-1-1-2", "socketTimeout-3", "setNetworkTimeout-3000"};
        for (String m : mechanisms) {
            queryAfterFault("proxy-freeze", m);
        }
        for (String m : mechanisms) {
            queryAfterFault("docker-pause", m);
        }
        login("loginTimeout-2 default executor", false, 0);
        login("loginTimeout-2 default executor, socketTimeout-4", false, 4);
        login("loginTimeout-2 virtual-thread executor", true, 0);
    }

    static Properties props(String mechanism) {
        Properties p = new Properties();
        p.setProperty("user", user);
        p.setProperty("password", password);
        p.setProperty("sslmode", "disable");
        switch (mechanism) {
            case "keepalive-1-1-2" -> {
                p.setProperty("tcpKeepAlive", "true");
                p.setProperty("socketFactory", KeepAliveSocketFactory.class.getName());
            }
            case "socketTimeout-3" -> p.setProperty("socketTimeout", "3");
            default -> { }
        }
        return p;
    }

    static void queryAfterFault(String fault, String mechanism) throws Exception {
        Freezer proxy = fault.equals("proxy-freeze") ? new Freezer(new InetSocketAddress(host, port)) : null;
        String target = proxy != null ? "127.0.0.1:" + proxy.port() : host + ":" + port;
        Connection c = DriverManager.getConnection("jdbc:postgresql://" + target + "/" + db, props(mechanism));
        if (mechanism.equals("setNetworkTimeout-3000")) {
            c.setNetworkTimeout(Runnable::run, 3000);
        }
        try (Statement st = c.createStatement(); ResultSet rs = st.executeQuery("SELECT 1")) {
            rs.next();
        }
        if (proxy != null) {
            proxy.freeze();
        } else {
            docker("pause", container);
        }
        AtomicReference<String> outcome = new AtomicReference<>();
        long t0 = System.nanoTime();
        Thread q = Thread.ofVirtual().start(() -> {
            try (Statement st = c.createStatement(); ResultSet rs = st.executeQuery("SELECT 1")) {
                rs.next();
                outcome.set("ok");
            } catch (Exception e) {
                Throwable root = e;
                while (root.getCause() != null) {
                    root = root.getCause();
                }
                outcome.set(e.getClass().getSimpleName() + " [" + safe(e) + "] root " + root.getClass().getName()
                        + " [" + safe(root) + "]");
            }
        });
        boolean ended = q.join(Duration.ofMillis(CAP_MS));
        long ms = (System.nanoTime() - t0) / 1_000_000;
        String line;
        if (ended) {
            line = "ended after " + ms + " ms: " + outcome.get() + "; isClosed=" + c.isClosed();
        } else {
            q.interrupt();
            q.join(Duration.ofSeconds(5));
            line = "STILL BLOCKED at " + ms + " ms; after interrupt: " + outcome.get() + "; isClosed=" + c.isClosed();
        }
        System.out.println(fault + " | " + mechanism + " | " + line);
        if (proxy != null) {
            proxy.close();
        } else {
            docker("unpause", container);
        }
        try {
            c.abort(Runnable::run);
        } catch (Exception ignored) {
            // already closed
        }
    }

    static void login(String label, boolean virtualExecutor, int socketTimeout) throws Exception {
        List<Socket> accepted = new ArrayList<>();
        try (ServerSocket silent = new ServerSocket(0, 16, InetAddress.getLoopbackAddress())) {
            Thread acceptor = Thread.ofVirtual().start(() -> {
                while (!silent.isClosed()) {
                    try {
                        Socket s = silent.accept();
                        synchronized (accepted) {
                            accepted.add(s);
                        }
                    } catch (IOException e) {
                        return;
                    }
                }
            });
            Properties p = props("none");
            p.setProperty("loginTimeout", "2");
            if (socketTimeout > 0) {
                p.setProperty("socketTimeout", Integer.toString(socketTimeout));
            }
            if (virtualExecutor) {
                p.setProperty("connectExecutor", VirtualConnectExecutor.class.getName());
            }
            long t0 = System.nanoTime();
            String outcome;
            try {
                new org.postgresql.Driver().connect("jdbc:postgresql://127.0.0.1:" + silent.getLocalPort() + "/x", p)
                        .close();
                outcome = "connected?";
            } catch (Exception e) {
                outcome = e.getClass().getSimpleName() + " [" + safe(e) + "]";
            }
            long ms = (System.nanoTime() - t0) / 1_000_000;
            StringBuilder samples = new StringBuilder();
            for (int s : new int[] {500, 2500, 6000}) {
                long wait = s - (System.nanoTime() - t0) / 1_000_000 + ms;
                if (wait > 0) {
                    Thread.sleep(wait);
                }
                samples.append(" +").append(s).append("ms: platform connect threads=").append(platformThreads())
                        .append(", client socket open=").append(clientOpen(accepted)).append(';');
            }
            System.out.println("silent-login | " + label + " | failed after " + ms + " ms: " + outcome + ";" + samples);
            silent.close();
            acceptor.join(Duration.ofSeconds(2));
            synchronized (accepted) {
                for (Socket s : accepted) {
                    s.close();
                }
            }
        }
    }

    /** The client closed when a read on the accepted side returns EOF or an error without blocking. */
    static String clientOpen(List<Socket> accepted) throws IOException {
        StringBuilder b = new StringBuilder();
        synchronized (accepted) {
            for (Socket s : accepted) {
                s.setSoTimeout(50);
                String state;
                try {
                    InputStream in = s.getInputStream();
                    byte[] buf = new byte[4096];
                    int n;
                    do {
                        n = in.read(buf);
                    } while (n > 0);
                    state = "no (EOF)";
                } catch (java.net.SocketTimeoutException e) {
                    state = "yes";
                } catch (IOException e) {
                    state = "no (" + e.getClass().getSimpleName() + ")";
                }
                b.append(state);
            }
        }
        return b.toString();
    }

    static long platformThreads() {
        return Thread.getAllStackTraces().keySet().stream()
                .filter(t -> t.isAlive() && t.getName().equals("PostgreSQL JDBC driver connection thread")).count();
    }

    static String safe(Throwable e) {
        String m = String.valueOf(e.getMessage());
        return m.replace(host, "<host>");
    }

    static void docker(String verb, String name) throws Exception {
        Process p = new ProcessBuilder("docker", verb, name).redirectErrorStream(true).start();
        p.getInputStream().readAllBytes();
        if (p.waitFor() != 0) {
            throw new IllegalStateException("docker " + verb + " failed");
        }
    }

    /** Minimal pause-only proxy: freeze stops copying both ways; sockets stay open. */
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
                        synchronized (sockets) {
                            sockets.add(c);
                            sockets.add(u);
                        }
                        Thread.ofPlatform().daemon().start(() -> pump(c, u));
                        Thread.ofPlatform().daemon().start(() -> pump(u, c));
                    } catch (IOException e) {
                        return;
                    }
                }
            });
        }

        int port() {
            return listen.getLocalPort();
        }

        void freeze() {
            frozen = true;
        }

        void pump(Socket from, Socket to) {
            byte[] buf = new byte[8192];
            try {
                InputStream in = from.getInputStream();
                OutputStream out = to.getOutputStream();
                int n;
                while ((n = in.read(buf)) >= 0) {
                    while (frozen) {
                        Thread.sleep(50);
                    }
                    out.write(buf, 0, n);
                }
            } catch (IOException | InterruptedException e) {
                // closed
            }
        }

        @Override
        public void close() throws IOException {
            listen.close();
            synchronized (sockets) {
                for (Socket s : sockets) {
                    s.close();
                }
            }
        }
    }
}
