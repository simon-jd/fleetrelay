package dev.fleetrelay.store;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;

/**
 * A copying TCP proxy on {@code 127.0.0.1:0} that can freeze a connection in the middle of what the client sends,
 * which {@code FreezingTcpProxy} cannot. A frozen pair stops copying both ways and its client-to-server pump stops
 * reading, so a client write fills the socket buffers and blocks; the sockets stay open.
 *
 * <ul>
 *   <li>{@link #freezeOnPattern}: a pair freezes the moment its client-to-server bytes contain the ASCII pattern;
 *       the pattern's bytes and everything after are withheld (a rolling tail finds a pattern split across reads).
 *   <li>{@link #freezeAfterBytes}: every pair freezes once {@code n} more client-to-server bytes have passed since
 *       arming (new pairs count from their first byte). It works on encrypted streams.
 *   <li>{@link #freezeAll}: every pair stops after its current read.
 *   <li>{@link #cut}: closes every existing pair and disarms; new clients are forwarded normally.
 * </ul>
 */
final class PatternFreezeProxy implements AutoCloseable {

    private final ServerSocket listen;
    private final InetSocketAddress upstream;
    private final Object gate = new Object();
    private final List<Pair> pairs = new ArrayList<>();
    private final Set<Integer> clientPorts = ConcurrentHashMap.newKeySet();
    private volatile byte[] pattern;
    private volatile long armedAfter = -1;
    private volatile boolean frozenAll;
    private volatile boolean open = true;

    private PatternFreezeProxy(ServerSocket listen, InetSocketAddress upstream) {
        this.listen = listen;
        this.upstream = upstream;
    }

    static PatternFreezeProxy open(String host, int port) throws IOException {
        ServerSocket listen = new ServerSocket(0, 64, InetAddress.getLoopbackAddress());
        PatternFreezeProxy proxy = new PatternFreezeProxy(listen, new InetSocketAddress(host, port));
        Thread.ofVirtual().name("pattern-freeze-proxy-accept").start(proxy::acceptLoop);
        return proxy;
    }

    int port() {
        return listen.getLocalPort();
    }

    /** Local ports of every client the proxy accepted. */
    Set<Integer> clientPorts() {
        return Set.copyOf(clientPorts);
    }

    int frozenPairs() {
        synchronized (gate) {
            return (int) pairs.stream().filter(p -> p.frozen).count();
        }
    }

    void freezeOnPattern(String ascii) {
        pattern = ascii.getBytes(StandardCharsets.US_ASCII);
    }

    void freezeAfterBytes(long n) {
        synchronized (gate) {
            armedAfter = n;
            for (Pair p : pairs) {
                p.threshold = p.upBytes + n;
            }
        }
    }

    void freezeAll() {
        frozenAll = true;
    }

    void cut() {
        List<Pair> copy;
        synchronized (gate) {
            pattern = null;
            armedAfter = -1;
            frozenAll = false;
            copy = List.copyOf(pairs);
            pairs.clear();
            gate.notifyAll();
        }
        for (Pair p : copy) {
            p.close();
        }
    }

    @Override
    public void close() {
        open = false;
        cut();
        try {
            listen.close();
        } catch (IOException ignored) {
            // the acceptor exits
        }
    }

    private void acceptLoop() {
        while (open) {
            Socket client;
            try {
                client = listen.accept();
            } catch (IOException e) {
                return;
            }
            Socket up = new Socket();
            try {
                client.setTcpNoDelay(true);
                up.setTcpNoDelay(true);
                up.connect(upstream);
            } catch (IOException e) {
                closeQuietly(client);
                closeQuietly(up);
                continue;
            }
            Pair p = new Pair(client, up);
            synchronized (gate) {
                if (armedAfter >= 0) {
                    p.threshold = armedAfter;
                }
                pairs.add(p);
            }
            clientPorts.add(client.getPort());
            Thread.ofVirtual().name("pattern-freeze-proxy-up").start(() -> pumpUp(p));
            Thread.ofVirtual().name("pattern-freeze-proxy-down").start(() -> pumpDown(p));
        }
    }

    private void pumpUp(Pair p) {
        byte[] buf = new byte[16384];
        byte[] tail = new byte[0];
        try {
            InputStream in = p.client.getInputStream();
            OutputStream out = p.upstream.getOutputStream();
            while (true) {
                if (!waitWhileFrozen(p)) {
                    return;
                }
                int n = in.read(buf);
                if (n < 0) {
                    p.upstream.shutdownOutput();
                    return;
                }
                int allowed = n;
                boolean freeze = frozenAll;
                if (freeze) {
                    allowed = 0;
                }
                byte[] pat = pattern;
                if (!freeze && pat != null) {
                    int at = indexOf(tail, buf, n, pat);
                    if (at != Integer.MIN_VALUE) {
                        allowed = Math.max(0, at);
                        freeze = true;
                    }
                    tail = tailOf(tail, buf, n, pat.length - 1);
                }
                long threshold = p.threshold;
                if (!freeze && threshold >= 0 && p.upBytes + n > threshold) {
                    allowed = (int) Math.max(0, threshold - p.upBytes);
                    freeze = true;
                }
                if (allowed > 0) {
                    out.write(buf, 0, allowed);
                    out.flush();
                    p.upBytes += allowed;
                }
                if (freeze) {
                    synchronized (gate) {
                        p.frozen = true;
                        gate.notifyAll();
                    }
                    waitUntilClosed(p);
                    return;
                }
            }
        } catch (IOException | InterruptedException e) {
            p.close();
        }
    }

    private void pumpDown(Pair p) {
        byte[] buf = new byte[16384];
        try {
            InputStream in = p.upstream.getInputStream();
            OutputStream out = p.client.getOutputStream();
            while (true) {
                if (!waitWhileFrozen(p)) {
                    return;
                }
                int n = in.read(buf);
                if (n < 0) {
                    p.client.shutdownOutput();
                    return;
                }
                if (frozenAll || p.frozen) {
                    synchronized (gate) {
                        p.frozen = true;
                    }
                    waitUntilClosed(p);
                    return;
                }
                out.write(buf, 0, n);
                out.flush();
            }
        } catch (IOException | InterruptedException e) {
            p.close();
        }
    }

    /** False when the pair is closed. */
    private boolean waitWhileFrozen(Pair p) throws InterruptedException {
        synchronized (gate) {
            while (p.frozen && !p.closed) {
                gate.wait();
            }
            return !p.closed;
        }
    }

    private void waitUntilClosed(Pair p) throws InterruptedException {
        synchronized (gate) {
            while (!p.closed) {
                gate.wait();
            }
        }
    }

    /**
     * Where {@code pat} starts relative to {@code buf} in {@code tail + buf[0..n)}: negative when it starts in the
     * tail, {@code Integer.MIN_VALUE} when absent.
     */
    static int indexOf(byte[] tail, byte[] buf, int n, byte[] pat) {
        int total = tail.length + n;
        outer:
        for (int i = 0; i + pat.length <= total; i++) {
            for (int j = 0; j < pat.length; j++) {
                int k = i + j;
                byte b = k < tail.length ? tail[k] : buf[k - tail.length];
                if (b != pat[j]) {
                    continue outer;
                }
            }
            return i - tail.length;
        }
        return Integer.MIN_VALUE;
    }

    private static byte[] tailOf(byte[] tail, byte[] buf, int n, int keep) {
        if (keep <= 0) {
            return new byte[0];
        }
        int total = tail.length + n;
        int len = Math.min(keep, total);
        byte[] out = new byte[len];
        for (int i = 0; i < len; i++) {
            int k = total - len + i;
            out[i] = k < tail.length ? tail[k] : buf[k - tail.length];
        }
        return out;
    }

    private static void closeQuietly(Socket s) {
        try {
            s.close();
        } catch (IOException ignored) {
            // nothing to do
        }
    }

    private final class Pair {
        final Socket client;
        final Socket upstream;
        volatile boolean frozen;
        volatile boolean closed;
        volatile long upBytes;
        volatile long threshold = -1;

        Pair(Socket client, Socket upstream) {
            this.client = client;
            this.upstream = upstream;
        }

        void close() {
            synchronized (gate) {
                closed = true;
                gate.notifyAll();
            }
            closeQuietly(client);
            closeQuietly(upstream);
        }
    }
}
