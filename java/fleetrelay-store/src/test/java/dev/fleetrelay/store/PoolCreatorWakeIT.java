package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariDataSource;
import com.zaxxer.hikari.HikariPoolMXBean;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URI;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.Statement;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/**
 * After PostgreSQL comes back, a store call is served by a dial at once, not after the rest of Hikari's creator
 * backoff (10 ms doubling to 5 s), as pgxpool dials for each acquire. A gate in front of the fixture's PostgreSQL
 * refuses logins (accepts and closes) while the pool's creator, kept busy by a minimum idle of one, backs off; the
 * gate opens right after the creator's ninth refused dial, when its next dial is about 2.56 s away, and the next
 * {@code ping} is timed. Without the wake it waits for that dial.
 *
 * <p>With several borrows waiting, a wake must not cost them their dials: Hikari queues one creator task per waiting
 * borrow, a wake ends the running one, and the store queues one in its place. Four borrows start waiting while the
 * gate refuses logins, each holding its connection for 1.5 s once served; a fifth arrives just after the gate
 * opens. Each gets its own connection at once, as each pgxpool acquire dials; if the wake ate the tasks, one
 * connection would be passed down the line and the fifth would wait about 6 s.
 */
@Timeout(180)
class PoolCreatorWakeIT {

    /** Refused dials before the gate opens: the creator then sleeps 2560 ms before its next dial. */
    private static final int REFUSED = 9;
    private static final long LIMIT_MS = 1000;
    /** Borrows that start waiting while the gate is shut, {@code WAITER_SPACING_MS} apart; one more comes later. */
    private static final int WAITERS = 4;
    private static final int MAX_CONNS = 8;
    private static final long WAITER_SPACING_MS = 300;
    private static final long GATE_OPENS_AFTER_MS = 2000;
    private static final long LATE_ARRIVAL_MS = 50;
    /** Long enough that every borrow is served while the earlier ones still hold their connections. */
    private static final long HOLD_MS = 1500;

    private PostgresTestSupport pg;
    private Gate gate;
    private PostgresStore store;

    @AfterEach
    void shut() throws Exception {
        try {
            if (store != null) {
                store.close();
            }
        } finally {
            try {
                if (gate != null) {
                    gate.close();
                }
            } finally {
                if (pg != null) {
                    pg.close();
                }
            }
        }
    }

    @Test
    void aCallAfterPostgresReturnsDoesNotWaitForTheCreatorsBackoff() throws Exception {
        pg = PostgresTestSupport.create();
        URI u = URI.create(pg.dsn);
        gate = new Gate(u.getHost(), u.getPort());
        store = PostgresStore.open(StoreHalfOpenIT.retarget(pg.dsn, gate.port())
                + "&pool_min_conns=1&pool_max_conns=2");
        store.ping();

        gate.shut();
        // The idle connection goes; with a minimum idle of one the creator dials again and again, refused.
        ((HikariDataSource) store.dataSource()).getHikariPoolMXBean().softEvictConnections();
        long until = System.nanoTime() + TimeUnit.SECONDS.toNanos(60);
        while (gate.refused.size() < REFUSED && System.nanoTime() < until) {
            Thread.sleep(2);
        }
        assertThat(gate.refused).as("refused dials").hasSizeGreaterThanOrEqualTo(REFUSED);
        List<Long> at = new ArrayList<>(gate.refused);
        long lastGapMs = TimeUnit.NANOSECONDS.toMillis(at.get(REFUSED - 1) - at.get(REFUSED - 2));
        // The creator is in its backoff: the gap before the ninth dial was about 1280 ms.
        assertThat(lastGapMs).as("gap before refused dial %d", REFUSED).isGreaterThanOrEqualTo(900);
        Thread.sleep(100);
        gate.open();
        int refusedBefore = gate.refused.size();
        long start = System.nanoTime();
        store.ping();
        long pingMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - start);
        record(lastGapMs, refusedBefore, pingMs);
        assertThat(gate.refused).as("no dial was refused after the gate opened").hasSize(refusedBefore);
        assertThat(pingMs)
                .as("ping after PostgreSQL returned (the creator's next dial was about %d ms away)", 2 * lastGapMs)
                .isLessThan(LIMIT_MS);
    }

    @Test
    void everyWaitingBorrowGetsItsOwnDialWhenPostgresReturns() throws Exception {
        pg = PostgresTestSupport.create();
        URI u = URI.create(pg.dsn);
        gate = new Gate(u.getHost(), u.getPort());
        store = PostgresStore.open(StoreHalfOpenIT.retarget(pg.dsn, gate.port())
                + "&pool_min_conns=0&pool_max_conns=" + MAX_CONNS);
        store.ping();
        HikariDataSource ds = (HikariDataSource) store.dataSource();
        HikariPoolMXBean mx = ds.getHikariPoolMXBean();

        gate.shut();
        mx.softEvictConnections();
        long until = System.nanoTime() + TimeUnit.SECONDS.toNanos(10);
        while (mx.getTotalConnections() > 0 && System.nanoTime() < until) {
            Thread.sleep(2);
        }
        assertThat(mx.getTotalConnections()).as("connections before the borrows").isZero();

        long[] served = new long[WAITERS + 1];
        AtomicInteger held = new AtomicInteger();
        AtomicInteger peak = new AtomicInteger();
        List<Throwable> failures = new CopyOnWriteArrayList<>();
        List<Thread> borrows = new ArrayList<>();
        long first = System.nanoTime();
        for (int i = 0; i < WAITERS; i++) {
            borrows.add(borrow(ds, i, served, held, peak, failures));
            Thread.sleep(WAITER_SPACING_MS);
        }
        until = System.nanoTime() + TimeUnit.SECONDS.toNanos(10);
        while (mx.getThreadsAwaitingConnection() < WAITERS && System.nanoTime() < until) {
            Thread.sleep(2);
        }
        assertThat(mx.getThreadsAwaitingConnection()).as("borrows waiting while the gate is shut").isEqualTo(WAITERS);
        long openAt = first + TimeUnit.MILLISECONDS.toNanos(GATE_OPENS_AFTER_MS);
        while (System.nanoTime() < openAt) {
            Thread.sleep(1);
        }
        int refusedBefore = gate.refused.size();
        openAt = System.nanoTime();
        gate.open();
        Thread.sleep(LATE_ARRIVAL_MS);
        borrows.add(borrow(ds, WAITERS, served, held, peak, failures));
        for (Thread t : borrows) {
            t.join(60_000);
        }
        long[] afterOpenMs = new long[WAITERS + 1];
        for (int i = 0; i <= WAITERS; i++) {
            afterOpenMs[i] = TimeUnit.NANOSECONDS.toMillis(served[i] - openAt);
        }
        recordWaiters(refusedBefore, afterOpenMs, peak.get(), mx.getTotalConnections());
        assertThat(failures).as("every borrow was served").isEmpty();
        assertThat(peak.get()).as("connections held at once (one per borrow)").isEqualTo(WAITERS + 1);
        for (int i = 0; i <= WAITERS; i++) {
            assertThat(afterOpenMs[i])
                    .as("borrow %d served, ms after the gate opened (each holds its connection %d ms)", i + 1,
                            HOLD_MS)
                    .isLessThan(LIMIT_MS);
        }
    }

    private static Thread borrow(HikariDataSource ds, int i, long[] served, AtomicInteger held, AtomicInteger peak,
            List<Throwable> failures) {
        return TestThreads.callerThread().name("borrow-" + (i + 1)).start(() -> {
            try (Connection c = ds.getConnection()) {
                served[i] = System.nanoTime();
                peak.accumulateAndGet(held.incrementAndGet(), Math::max);
                try (Statement st = c.createStatement()) {
                    st.execute("select pg_sleep(" + HOLD_MS / 1000.0 + ")");
                } finally {
                    held.decrementAndGet();
                }
            } catch (Throwable e) {
                failures.add(e);
            }
        });
    }

    private static void recordWaiters(int refused, long[] afterOpenMs, int peak, int total) throws IOException {
        StringBuilder sb = new StringBuilder("borrow\tarrived\tserved_ms_after_open\tlimit_ms\n");
        for (int i = 0; i < afterOpenMs.length; i++) {
            sb.append(i + 1).append('\t').append(i < WAITERS ? "before_open" : "after_open").append('\t')
                    .append(afterOpenMs[i]).append('\t').append(LIMIT_MS).append('\n');
        }
        sb.append("# refused_dials ").append(refused).append(" peak_held ").append(peak).append(" total_connections ")
                .append(total).append('\n');
        Path out = Path.of("target", "it-evidence", "P3-20-PoolCreatorWakeIT-waiters.tsv");
        Files.createDirectories(out.getParent());
        Files.writeString(out, sb.toString());
    }

    private static void record(long lastGapMs, int refused, long pingMs) throws IOException {
        Path out = Path.of("target", "it-evidence", "P3-20-PoolCreatorWakeIT.tsv");
        Files.createDirectories(out.getParent());
        Files.writeString(out, "refused_dials\tlast_gap_ms\tping_ms\tlimit_ms\n"
                + refused + "\t" + lastGapMs + "\t" + pingMs + "\t" + LIMIT_MS + "\n");
    }

    /** Loopback gate: forwards to PostgreSQL when open; when shut, accepts and closes at once (a refused login). */
    static final class Gate implements AutoCloseable {
        final List<Long> refused = new CopyOnWriteArrayList<>();
        private final String host;
        private final int upstreamPort;
        private final ServerSocket server;
        private final List<Socket> open = new CopyOnWriteArrayList<>();
        private volatile boolean shut;
        private final Thread acceptor;

        Gate(String host, int upstreamPort) throws IOException {
            this.host = host;
            this.upstreamPort = upstreamPort;
            this.server = new ServerSocket(0, 50, InetAddress.getLoopbackAddress());
            this.acceptor = Thread.ofVirtual().name("pg-gate").start(this::acceptLoop);
        }

        int port() {
            return server.getLocalPort();
        }

        /** Refuses new logins and cuts every forwarded connection. */
        void shut() {
            shut = true;
            for (Socket s : open) {
                closeQuietly(s);
            }
            open.clear();
        }

        void open() {
            shut = false;
        }

        private void acceptLoop() {
            while (!server.isClosed()) {
                Socket client;
                try {
                    client = server.accept();
                } catch (IOException closed) {
                    return;
                }
                if (shut) {
                    refused.add(System.nanoTime());
                    closeQuietly(client);
                    continue;
                }
                try {
                    Socket upstream = new Socket();
                    upstream.connect(new InetSocketAddress(host, upstreamPort), 5_000);
                    open.add(client);
                    open.add(upstream);
                    pump(client, upstream);
                    pump(upstream, client);
                } catch (IOException e) {
                    closeQuietly(client);
                }
            }
        }

        private void pump(Socket from, Socket to) {
            Thread.ofVirtual().start(() -> {
                byte[] buf = new byte[16384];
                try (InputStream in = from.getInputStream(); OutputStream out = to.getOutputStream()) {
                    int n;
                    while ((n = in.read(buf)) >= 0) {
                        out.write(buf, 0, n);
                        out.flush();
                    }
                } catch (IOException ignored) {
                    // either side closed
                } finally {
                    closeQuietly(from);
                    closeQuietly(to);
                }
            });
        }

        private static void closeQuietly(Socket s) {
            try {
                s.close();
            } catch (IOException ignored) {
                // already closed
            }
        }

        @Override
        public void close() throws IOException {
            server.close();
            shut();
            try {
                acceptor.join(5_000);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        }
    }
}
