package dev.fleetrelay.runtime;

import jakarta.servlet.http.HttpServletRequest;
import java.io.IOException;
import java.net.InetAddress;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.locks.LockSupport;

/**
 * Polls the kernel TCP table until the peer leaves ESTABLISHED. Tomcat's poller is not registered for read after a
 * body-less GET, so this is the signal that cancels an in-flight call.
 *
 * <p>One poller per JVM: every started watch is kept in one registry, and a single virtual thread named
 * {@code req-close} reads {@code /proc/net/tcp} and {@code /proc/net/tcp6} at most once each per 10 ms tick and checks
 * every registered watch against that one snapshot. The poller exits when the registry is empty; the next
 * {@link #start} launches a new one. Whether a poller is running and the registry contents change together under one
 * lock, so a {@code start} racing with the poller going idle either finds the old poller still committed to another
 * pass or launches a new one.
 *
 * <p>Each watch has one terminal transition, decided by a compare-and-set: either {@link #stop()} wins and the context
 * is never cancelled by this watch, or the poller wins and runs {@code ctx.cancel()} on a short-lived virtual thread,
 * also named {@code req-close}, outside every lock. A {@code stop()} that loses returns once that cancel has returned,
 * or after 200 ms, whichever comes first.
 */
public final class CloseWatch {

    private static final Path TCP = Path.of("/proc/net/tcp");
    private static final Path TCP6 = Path.of("/proc/net/tcp6");
    private static final char[] HEX = "0123456789ABCDEF".toCharArray();
    private static final String THREAD_NAME = "req-close";
    private static final long TICK_NANOS = 10_000_000L;
    private static final long STOP_WAIT_NANOS = 200_000_000L;

    private static final int WATCHING = 0;
    private static final int STOPPED = 1;
    private static final int CANCELLING = 2;
    private static final int CANCELLED = 3;

    /** Guards {@link #WATCHES} and {@link #pollerRunning}. Never held across a table read, a scan, a cancel or a park. */
    private static final Object LOCK = new Object();
    private static final Set<CloseWatch> WATCHES = new LinkedHashSet<>();
    private static boolean pollerRunning;

    /** Test seam: the kernel tables. Production leaves this null and reads {@code /proc/net/tcp} and {@code tcp6}. */
    static volatile Tables tablesForTest;
    /** Test seam: tick length in nanoseconds. Production leaves this 0, which means 10 ms. */
    static volatile long tickNanosForTest;
    /** Test seam: runs on the poller after each pass over the registry. Production leaves this null. */
    static volatile Runnable afterScanForTest;
    /** Test seam: runs on the cancel thread after the poller has won and before {@code ctx.cancel()}. */
    static volatile Runnable beforeCancelForTest;
    /** Test seam: runs on a poller after it has published that it is idle, just before it exits. */
    static volatile Runnable onIdleForTest;

    /** Source of the kernel TCP tables (test seam). */
    interface Tables {
        String read(boolean v6) throws IOException;
    }

    private final List<TcpKey> keys;
    private final Ctx ctx;
    private final AtomicInteger state = new AtomicInteger(WATCHING);
    private final CountDownLatch cancelReturned = new CountDownLatch(1);
    private Thread canceller;

    private CloseWatch(List<TcpKey> keys, Ctx ctx) {
        this.keys = keys;
        this.ctx = ctx;
    }

    public static CloseWatch start(HttpServletRequest request, Ctx ctx) {
        return start(keys(request), ctx);
    }

    /**
     * Registers a watch for {@code keys}. A watch without keys is never registered and never cancels: it reads
     * nothing, as before, when its request's addresses cannot be resolved.
     */
    static CloseWatch start(List<TcpKey> keys, Ctx ctx) {
        CloseWatch watch = new CloseWatch(List.copyOf(keys), ctx);
        if (watch.keys.isEmpty()) {
            return watch;
        }
        boolean launch;
        synchronized (LOCK) {
            WATCHES.add(watch);
            launch = !pollerRunning;
            pollerRunning = true;
        }
        if (launch) {
            try {
                Thread.ofVirtual().name(THREAD_NAME).start(CloseWatch::poll);
            } catch (RuntimeException | Error notStarted) {
                synchronized (LOCK) {
                    WATCHES.remove(watch);
                }
                // Another start may have registered meanwhile and relied on this launch.
                handOver();
                throw notStarted;
            }
        }
        return watch;
    }

    /**
     * Ends the watch. Idempotent and never throws. If the poller has not decided to cancel yet, this watch can no
     * longer cancel its context once this returns. If the poller has already decided, this returns after that
     * {@code ctx.cancel()} has returned, or after 200 ms: the bounded wait keeps a cancel listener that waits on this
     * caller from deadlocking it. A {@code stop()} from the cancel itself (a listener) does not wait.
     */
    public void stop() {
        if (state.compareAndSet(WATCHING, STOPPED)) {
            if (!keys.isEmpty()) {
                synchronized (LOCK) {
                    WATCHES.remove(this);
                }
            }
            return;
        }
        if (state.get() == CANCELLING && Thread.currentThread() != canceller) {
            awaitCancel();
        }
    }

    private void awaitCancel() {
        long deadline = System.nanoTime() + STOP_WAIT_NANOS;
        boolean interrupted = false;
        try {
            while (true) {
                long left = deadline - System.nanoTime();
                if (left <= 0) {
                    return;
                }
                try {
                    if (cancelReturned.await(left, TimeUnit.NANOSECONDS)) {
                        return;
                    }
                } catch (InterruptedException e) {
                    interrupted = true;
                }
            }
        } finally {
            if (interrupted) {
                Thread.currentThread().interrupt();
            }
        }
    }

    /** The poller: one pass per tick while any watch is registered, then exit. */
    private static void poll() {
        boolean idle = false;
        try {
            while (true) {
                CloseWatch[] registered;
                synchronized (LOCK) {
                    if (WATCHES.isEmpty()) {
                        pollerRunning = false;
                        idle = true;
                        break;
                    }
                    registered = WATCHES.toArray(new CloseWatch[0]);
                }
                try {
                    scan(registered);
                    Runnable hook = afterScanForTest;
                    if (hook != null) {
                        hook.run();
                    }
                } catch (RuntimeException | Error ignored) {
                    // Keep polling: one bad pass must not leave the other watches unwatched.
                }
                pause();
            }
        } finally {
            if (!idle) {
                handOver();
            }
        }
        Runnable hook = onIdleForTest;
        if (hook != null) {
            hook.run();
        }
    }

    /**
     * Called when no poller is running although {@code pollerRunning} says one is (a poller ended abnormally, or its
     * launch failed): hands the registry to a new poller, so no registered watch is left unwatched.
     */
    private static void handOver() {
        boolean relaunch;
        synchronized (LOCK) {
            relaunch = !WATCHES.isEmpty();
            pollerRunning = relaunch;
        }
        if (relaunch) {
            try {
                Thread.ofVirtual().name(THREAD_NAME).start(CloseWatch::poll);
            } catch (RuntimeException | Error notStarted) {
                synchronized (LOCK) {
                    pollerRunning = false;
                }
            }
        }
    }

    private static void pause() {
        long tick = tickNanosForTest;
        if (tick <= 0) {
            tick = TICK_NANOS;
        }
        long until = System.nanoTime() + tick;
        for (long left = tick; left > 0; left = until - System.nanoTime()) {
            LockSupport.parkNanos(left);
            Thread.interrupted();
        }
    }

    /** One pass: each table is read at most once, and only when some registered key needs it. */
    private static void scan(CloseWatch[] registered) {
        String tcp = null;
        String tcp6 = null;
        for (CloseWatch watch : registered) {
            if (watch.state.get() != WATCHING) {
                continue;
            }
            boolean closed = false;
            for (TcpKey key : watch.keys) {
                String table;
                if (key.v6()) {
                    if (tcp6 == null) {
                        tcp6 = readTable(true);
                    }
                    table = tcp6;
                } else {
                    if (tcp == null) {
                        tcp = readTable(false);
                    }
                    table = tcp;
                }
                String found = findState(table, key.local(), key.remote());
                if (found != null && !"01".equals(found)) {
                    closed = true;
                    break;
                }
            }
            if (closed) {
                watch.fire();
            }
        }
    }

    /** The poller's side of the terminal transition. Runs the cancel on its own thread, outside every lock. */
    private void fire() {
        if (!state.compareAndSet(WATCHING, CANCELLING)) {
            return;
        }
        synchronized (LOCK) {
            WATCHES.remove(this);
        }
        try {
            Thread.ofVirtual().name(THREAD_NAME).start(this::cancel);
        } catch (RuntimeException | Error notStarted) {
            try {
                cancel();
            } catch (RuntimeException | Error listenerFailed) {
                // The context is finished; a listener's failure must not end the poller.
            }
        }
    }

    private void cancel() {
        canceller = Thread.currentThread();
        try {
            Runnable hook = beforeCancelForTest;
            if (hook != null) {
                hook.run();
            }
            ctx.cancel();
        } finally {
            state.set(CANCELLED);
            cancelReturned.countDown();
        }
    }

    private static String readTable(boolean v6) {
        try {
            Tables tables = tablesForTest;
            if (tables != null) {
                String table = tables.read(v6);
                return table == null ? "" : table;
            }
            return Files.readString(v6 ? TCP6 : TCP);
        } catch (IOException e) {
            return "";
        }
    }

    /** Test seam: whether a poller is running. */
    static boolean pollerRunningForTest() {
        synchronized (LOCK) {
            return pollerRunning;
        }
    }

    /** Test seam: number of registered watches. */
    static int registeredForTest() {
        synchronized (LOCK) {
            return WATCHES.size();
        }
    }

    record TcpKey(boolean v6, String local, String remote) {}


    private static List<TcpKey> keys(HttpServletRequest request) {
        try {
            byte[] local = InetAddress.getByName(request.getLocalAddr()).getAddress();
            byte[] remote = InetAddress.getByName(request.getRemoteAddr()).getAddress();
            String localPort = port(request.getLocalPort());
            String remotePort = port(request.getRemotePort());
            List<TcpKey> found = new ArrayList<>(2);
            found.add(new TcpKey(local.length != 4, procAddress(local) + ":" + localPort,
                    procAddress(remote) + ":" + remotePort));
            if (local.length == 4 && remote.length == 4) {
                found.add(new TcpKey(true, procAddress(v4Mapped(local)) + ":" + localPort,
                        procAddress(v4Mapped(remote)) + ":" + remotePort));
            }
            return found;
        } catch (IOException e) {
            return List.of();
        }
    }

    private static String port(int port) {
        char[] hex = new char[4];
        hex[0] = HEX[(port >>> 12) & 0xf];
        hex[1] = HEX[(port >>> 8) & 0xf];
        hex[2] = HEX[(port >>> 4) & 0xf];
        hex[3] = HEX[port & 0xf];
        return new String(hex);
    }

    /** Kernel {@code /proc/net} address: each 32-bit word is little-endian. */
    private static String procAddress(byte[] networkOrder) {
        char[] hex = new char[networkOrder.length * 2];
        int out = 0;
        for (int word = 0; word < networkOrder.length; word += 4) {
            for (int i = 3; i >= 0; i--) {
                int b = networkOrder[word + i] & 0xff;
                hex[out++] = HEX[b >>> 4];
                hex[out++] = HEX[b & 0xf];
            }
        }
        return new String(hex);
    }

    private static byte[] v4Mapped(byte[] v4) {
        byte[] mapped = new byte[16];
        mapped[10] = (byte) 0xff;
        mapped[11] = (byte) 0xff;
        mapped[12] = v4[0];
        mapped[13] = v4[1];
        mapped[14] = v4[2];
        mapped[15] = v4[3];
        return mapped;
    }

    /**
     * Linear, column-exact scan of one kernel TCP table. One pass over {@code table}: column 1 must equal
     * {@code local} and column 2 must equal {@code remote} as whole fields, and the result is column 3.
     */
    static String findState(CharSequence table, String local, String remote) {
        int length = table.length();
        int index = 0;
        while (index < length) {
            int field = 0;
            boolean localOk = false;
            boolean remoteOk = false;
            int stateFrom = -1;
            int stateTo = 0;
            while (index < length) {
                char current = table.charAt(index);
                if (current == '\n') {
                    index++;
                    break;
                }
                if (current <= ' ') {
                    index++;
                    continue;
                }
                int from = index;
                index++;
                while (index < length) {
                    char next = table.charAt(index);
                    if (next <= ' ') {
                        break;
                    }
                    index++;
                }
                if (field == 1) {
                    localOk = fieldEquals(table, from, index, local);
                    if (!localOk) {
                        index = skipPastLine(table, index, length);
                        break;
                    }
                } else if (field == 2) {
                    remoteOk = fieldEquals(table, from, index, remote);
                    if (!remoteOk) {
                        index = skipPastLine(table, index, length);
                        break;
                    }
                } else if (field == 3) {
                    stateFrom = from;
                    stateTo = index;
                    index = skipPastLine(table, index, length);
                    break;
                }
                field++;
            }
            if (localOk && remoteOk && stateFrom >= 0) {
                return copyField(table, stateFrom, stateTo);
            }
        }
        return null;
    }

    /** Whole field, the same rule as {@code regionMatches} with equal length. */
    private static boolean fieldEquals(CharSequence table, int from, int to, String token) {
        int need = token.length();
        if (to - from != need) {
            return false;
        }
        if (table instanceof String text) {
            return text.regionMatches(from, token, 0, need);
        }
        for (int i = 0; i < need; i++) {
            if (table.charAt(from + i) != token.charAt(i)) {
                return false;
            }
        }
        return true;
    }

    private static int skipPastLine(CharSequence table, int index, int length) {
        while (index < length) {
            char current = table.charAt(index);
            index++;
            if (current == '\n') {
                return index;
            }
        }
        return index;
    }

    private static String copyField(CharSequence table, int from, int to) {
        if (table instanceof String text) {
            return text.substring(from, to);
        }
        char[] copy = new char[to - from];
        for (int i = 0; i < copy.length; i++) {
            copy[i] = table.charAt(from + i);
        }
        return new String(copy);
    }
}
