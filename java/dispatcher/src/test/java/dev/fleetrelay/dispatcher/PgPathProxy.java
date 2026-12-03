package dev.fleetrelay.dispatcher;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Optional;
import java.util.Set;

/**
 * PostgreSQL path for the dispatcher half-open tests. Listens on {@code 127.0.0.1:0}. A forwarded client is a pair
 * (client and upstream socket). A pair whose client-to-server bytes contain {@code pg_try_advisory_lock} is marked as
 * the leader pair: both binaries send the literal SQL, which survives Parse and Query framing, and a rolling tail finds
 * it across reads.
 *
 * <p>Modes: {@link #freezeAll(boolean)} holds every pair, new ones included, optionally except the marked ones;
 * {@link #thaw()} releases them; {@link #cut()} closes the pairs and forwards new clients; {@link #silentNew()} accepts
 * new clients, never connects them upstream and never answers (existing pairs keep forwarding); {@link #forward()}
 * forwards new clients while clients held by {@code silentNew} stay held and silent until they close;
 * {@link #freezeOnPattern(String)} freezes a pair at the first later occurrence of the pattern in its client-to-server
 * bytes.
 *
 * <p>Nothing passes a held pair, end of stream and failures included: a pump acts on what it read only once its pair
 * is released. End of stream in one direction shuts down output on the other socket; when both directions have ended,
 * or a read or write fails, both sockets close.
 */
final class PgPathProxy implements AutoCloseable {

    static final String LEADER_PATTERN = "pg_try_advisory_lock";

    private static final byte[] LEADER_BYTES = LEADER_PATTERN.getBytes(StandardCharsets.US_ASCII);

    /** Bytes kept from the previous read, so a pattern of up to {@code TAIL + 1} bytes is found across reads. */
    private static final int TAIL = 64;

    enum EventKind {
        ACCEPT, MARK, PATTERN_FREEZE, HELD_CLOSE
    }

    record Event(Instant at, EventKind kind, int clientPort) {}

    /** A client held by {@code silentNew}. {@code closedAt} is when the client closed it, null while it is open. */
    record HeldSocket(int clientPort, Instant acceptedAt, Instant closedAt) {}

    record PairView(int clientPort, boolean leader, long toServer, long toClient) {}

    private enum Mode {
        FORWARD, FROZEN, SILENT_NEW
    }

    private final ServerSocket listen;
    private final InetSocketAddress upstream;
    private final Object gate = new Object();
    private final List<Pair> pairs = new ArrayList<>();
    private final List<Held> held = new ArrayList<>();
    private final List<Event> events = new ArrayList<>();
    private final Set<Integer> clientPorts = new LinkedHashSet<>();
    private Mode mode = Mode.FORWARD;
    private boolean exceptLeader;
    private byte[] freezePattern;
    private boolean closed;

    private PgPathProxy(ServerSocket listen, InetSocketAddress upstream) {
        this.listen = listen;
        this.upstream = upstream;
    }

    static PgPathProxy open(InetSocketAddress upstream) throws IOException {
        ServerSocket listen = new ServerSocket();
        listen.setReuseAddress(true);
        listen.bind(new InetSocketAddress("127.0.0.1", 0));
        PgPathProxy proxy = new PgPathProxy(listen, upstream);
        Thread.ofVirtual().name("pg-path-proxy-accept").start(proxy::acceptLoop);
        return proxy;
    }

    int port() {
        return listen.getLocalPort();
    }

    /** Holds every pair, pairs accepted later included. With {@code exceptLeader} a marked pair keeps forwarding. */
    void freezeAll(boolean exceptLeader) {
        synchronized (gate) {
            mode = Mode.FROZEN;
            this.exceptLeader = exceptLeader;
            gate.notifyAll();
        }
    }

    /** Releases every held pair, pattern freezes included, and forwards new clients. */
    void thaw() {
        synchronized (gate) {
            mode = Mode.FORWARD;
            freezePattern = null;
            for (Pair p : pairs) {
                p.patternFrozen = false;
            }
            gate.notifyAll();
        }
    }

    /** Closes every pair and forwards new clients. Clients held by {@code silentNew} are not pairs and stay. */
    void cut() {
        cut(false);
    }

    /** {@link #cut()}; with {@code exceptLeader} a marked pair stays open and forwarding. */
    void cut(boolean exceptLeader) {
        List<Pair> doomed = new ArrayList<>();
        synchronized (gate) {
            mode = Mode.FORWARD;
            freezePattern = null;
            for (Pair p : pairs) {
                p.patternFrozen = false;
                if (!(exceptLeader && p.leader)) {
                    doomed.add(p);
                }
            }
            gate.notifyAll();
        }
        doomed.forEach(this::closePair);
    }

    /** New clients are accepted and held: no upstream connection, no byte back. Existing pairs forward. */
    void silentNew() {
        synchronized (gate) {
            mode = Mode.SILENT_NEW;
            gate.notifyAll();
        }
    }

    /** New clients are forwarded. Held clients stay held and silent until they close; pattern freezes stay. */
    void forward() {
        synchronized (gate) {
            mode = Mode.FORWARD;
            gate.notifyAll();
        }
    }

    /** From now on a pair freezes where {@code pattern} starts; bytes before it in the same read still pass. */
    void freezeOnPattern(String pattern) {
        byte[] bytes = pattern.getBytes(StandardCharsets.US_ASCII);
        if (bytes.length == 0 || bytes.length > TAIL + 1) {
            throw new IllegalArgumentException("pattern length " + bytes.length);
        }
        synchronized (gate) {
            freezePattern = bytes;
        }
    }

    Set<Integer> clientPorts() {
        synchronized (gate) {
            return Set.copyOf(clientPorts);
        }
    }

    /** Open pairs that carry the leader mark. */
    int markedPairs() {
        synchronized (gate) {
            return (int) pairs.stream().filter(p -> p.leader).count();
        }
    }

    List<PairView> pairs() {
        synchronized (gate) {
            return pairs.stream().map(p -> new PairView(p.clientPort, p.leader, p.toServer, p.toClient)).toList();
        }
    }

    List<HeldSocket> heldSockets() {
        synchronized (gate) {
            return held.stream().map(h -> new HeldSocket(h.clientPort, h.acceptedAt, h.closedAt)).toList();
        }
    }

    List<Event> events() {
        synchronized (gate) {
            return List.copyOf(events);
        }
    }

    Optional<Instant> firstEvent(EventKind kind) {
        synchronized (gate) {
            return events.stream().filter(e -> e.kind() == kind).map(Event::at).findFirst();
        }
    }

    @Override
    public void close() {
        List<Pair> openPairs;
        List<Held> openHeld;
        synchronized (gate) {
            closed = true;
            openPairs = List.copyOf(pairs);
            openHeld = List.copyOf(held);
            gate.notifyAll();
        }
        closeQuietly(listen);
        openPairs.forEach(this::closePair);
        openHeld.forEach(h -> closeQuietly(h.socket));
    }

    private void acceptLoop() {
        while (true) {
            Socket client;
            try {
                client = listen.accept();
            } catch (IOException e) {
                return;
            }
            synchronized (gate) {
                if (closed) {
                    closeQuietly(client);
                    return;
                }
                clientPorts.add(client.getPort());
                event(EventKind.ACCEPT, client.getPort());
                if (mode == Mode.SILENT_NEW) {
                    Held h = new Held(client);
                    held.add(h);
                    Thread.ofVirtual().name("pg-path-proxy-held").start(() -> drainHeld(h));
                } else {
                    Pair p = new Pair(client);
                    pairs.add(p);
                    Thread.ofVirtual().name("pg-path-proxy-connect").start(() -> connect(p));
                }
            }
        }
    }

    /** Reads and drops what a held client sends. End of stream or a failure is the client's close. */
    private void drainHeld(Held h) {
        byte[] buf = new byte[4096];
        try (InputStream in = h.socket.getInputStream()) {
            while (in.read(buf) >= 0) {
                // a silent peer reads and never answers
            }
        } catch (IOException ignored) {
            // a reset is a close as well
        }
        synchronized (gate) {
            if (!closed) {
                h.closedAt = Instant.now();
                event(EventKind.HELD_CLOSE, h.clientPort);
            }
        }
        closeQuietly(h.socket);
    }

    private void connect(Pair p) {
        try {
            p.client.setTcpNoDelay(true);
            p.server.setTcpNoDelay(true);
            p.server.connect(upstream, 5000);
        } catch (IOException e) {
            closePair(p);
            return;
        }
        Thread.ofVirtual().name("pg-path-proxy-up").start(() -> pump(p, true));
        Thread.ofVirtual().name("pg-path-proxy-down").start(() -> pump(p, false));
    }

    private void pump(Pair p, boolean toServer) {
        Socket from = toServer ? p.client : p.server;
        Socket to = toServer ? p.server : p.client;
        InputStream in;
        OutputStream out;
        try {
            in = from.getInputStream();
            out = to.getOutputStream();
        } catch (IOException e) {
            closePair(p);
            return;
        }
        byte[] buf = new byte[16384];
        byte[] tail = new byte[0];
        while (true) {
            int n;
            try {
                n = in.read(buf);
            } catch (IOException e) {
                n = -2;
            }
            int start = 0;
            if (toServer && n > 0) {
                byte[] seen = concat(tail, buf, n);
                if (indexOf(seen, LEADER_BYTES, tail.length) >= 0) {
                    mark(p);
                }
                byte[] pattern;
                synchronized (gate) {
                    pattern = p.patternFrozen ? null : freezePattern;
                }
                int at = pattern == null ? -1 : indexOf(seen, pattern, tail.length);
                if (at >= 0) {
                    // A pattern that began in an earlier read has partly passed; the message is incomplete without
                    // the rest, so the server still waits.
                    int before = Math.max(0, at - tail.length);
                    if (!awaitRelease(p) || !write(p, out, buf, 0, before, toServer)) {
                        return;
                    }
                    synchronized (gate) {
                        p.patternFrozen = true;
                        event(EventKind.PATTERN_FREEZE, p.clientPort);
                    }
                    start = before;
                }
                tail = Arrays.copyOfRange(seen, Math.max(0, seen.length - TAIL), seen.length);
            }
            if (!awaitRelease(p)) {
                return;
            }
            if (n == -2) {
                closePair(p);
                return;
            }
            if (n < 0) {
                endDirection(p, to);
                return;
            }
            if (!write(p, out, buf, start, n - start, toServer)) {
                return;
            }
        }
    }

    private boolean write(Pair p, OutputStream out, byte[] buf, int off, int len, boolean toServer) {
        if (len == 0) {
            return true;
        }
        try {
            out.write(buf, off, len);
            out.flush();
        } catch (IOException e) {
            closePair(p);
            return false;
        }
        synchronized (gate) {
            if (toServer) {
                p.toServer += len;
            } else {
                p.toClient += len;
            }
        }
        return true;
    }

    /** False when the pair closed while it was held. */
    private boolean awaitRelease(Pair p) {
        synchronized (gate) {
            try {
                while (!p.closed && isHeld(p)) {
                    gate.wait();
                }
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                p.closed = true;
            }
            if (!p.closed) {
                return true;
            }
        }
        closePair(p);
        return false;
    }

    private boolean isHeld(Pair p) {
        return p.patternFrozen || (mode == Mode.FROZEN && !(exceptLeader && p.leader));
    }

    private void endDirection(Pair p, Socket to) {
        try {
            to.shutdownOutput();
        } catch (IOException e) {
            closePair(p);
            return;
        }
        boolean both;
        synchronized (gate) {
            both = ++p.ended == 2;
        }
        if (both) {
            closePair(p);
        }
    }

    private void mark(Pair p) {
        synchronized (gate) {
            if (!p.leader) {
                p.leader = true;
                event(EventKind.MARK, p.clientPort);
            }
        }
    }

    private void closePair(Pair p) {
        synchronized (gate) {
            p.closed = true;
            pairs.remove(p);
            gate.notifyAll();
        }
        closeQuietly(p.client);
        closeQuietly(p.server);
    }

    private void event(EventKind kind, int clientPort) {
        events.add(new Event(Instant.now(), kind, clientPort));
    }

    private static byte[] concat(byte[] tail, byte[] buf, int n) {
        byte[] out = Arrays.copyOf(tail, tail.length + n);
        System.arraycopy(buf, 0, out, tail.length, n);
        return out;
    }

    /** First match that ends after {@code tailLength}, so a match already seen in the tail is not found twice. */
    private static int indexOf(byte[] data, byte[] pattern, int tailLength) {
        int from = Math.max(0, tailLength - pattern.length + 1);
        outer:
        for (int i = from; i <= data.length - pattern.length; i++) {
            for (int j = 0; j < pattern.length; j++) {
                if (data[i + j] != pattern[j]) {
                    continue outer;
                }
            }
            return i;
        }
        return -1;
    }

    private static void closeQuietly(AutoCloseable c) {
        try {
            c.close();
        } catch (Exception ignored) {
            // best effort
        }
    }

    /** Guarded by {@code gate}, except the sockets. */
    private static final class Pair {
        final Socket client;
        final Socket server = new Socket();
        final int clientPort;
        long toServer;
        long toClient;
        boolean leader;
        boolean patternFrozen;
        boolean closed;
        int ended;

        Pair(Socket client) {
            this.client = client;
            this.clientPort = client.getPort();
        }
    }

    private static final class Held {
        final Socket socket;
        final int clientPort;
        final Instant acceptedAt = Instant.now();
        Instant closedAt;

        Held(Socket socket) {
            this.socket = socket;
            this.clientPort = socket.getPort();
        }
    }
}
