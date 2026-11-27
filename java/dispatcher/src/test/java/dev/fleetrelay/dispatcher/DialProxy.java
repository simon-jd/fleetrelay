package dev.fleetrelay.dispatcher;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

/**
 * TCP proxy for {@link RedisDialIT}. {@code freeze} pauses the copy. When a direction's copy stops, including a
 * client EOF during a freeze, both sockets of that direction are closed so Redis does not keep the upstream the
 * proxy accepted. {@link dev.fleetrelay.testsupport.FreezingTcpProxy} stays pause-only; this class is the dial test's
 * own proxy.
 */
final class DialProxy implements AutoCloseable {

    private enum State {
        RUN, FROZEN, CUT
    }

    private final ServerSocket listen;
    private final InetSocketAddress upstream;
    private final Object gate = new Object();
    private final List<Socket> sockets = new ArrayList<>();
    private final CountDownLatch connected = new CountDownLatch(1);
    private final ExecutorService pumps = Executors.newCachedThreadPool(r -> {
        Thread thread = new Thread(r, "dial-proxy");
        thread.setDaemon(true);
        return thread;
    });
    private State state = State.RUN;
    private volatile boolean acceptOpen = true;

    private DialProxy(ServerSocket listen, InetSocketAddress upstream) {
        this.listen = listen;
        this.upstream = upstream;
    }

    static DialProxy open(InetSocketAddress upstream) throws IOException {
        ServerSocket listen = new ServerSocket();
        listen.setReuseAddress(true);
        listen.bind(new InetSocketAddress("127.0.0.1", 0));
        DialProxy proxy = new DialProxy(listen, upstream);
        Thread acceptor = new Thread(proxy::acceptLoop, "dial-proxy-accept");
        acceptor.setDaemon(true);
        acceptor.start();
        return proxy;
    }

    InetSocketAddress listenAddress() {
        return (InetSocketAddress) listen.getLocalSocketAddress();
    }

    /** Blocks until the first client is bridged to the upstream, or throws when {@code timeout} elapses. */
    void awaitClient(Duration timeout) throws InterruptedException {
        if (!connected.await(timeout.toMillis(), TimeUnit.MILLISECONDS)) {
            throw new IllegalStateException("no client connected through the proxy");
        }
    }

    /** Stop copying both ways. Sockets that are still inside a paused copy stay open until that copy exits. */
    void freeze() {
        synchronized (gate) {
            if (state == State.RUN) {
                state = State.FROZEN;
            }
        }
    }

    void thaw() {
        synchronized (gate) {
            if (state == State.FROZEN) {
                state = State.RUN;
                gate.notifyAll();
            }
        }
    }

    /** Close every bridged socket. Reads on both sides then return end-of-stream or an error. */
    void cut() {
        List<Socket> copy;
        synchronized (gate) {
            state = State.CUT;
            gate.notifyAll();
            copy = List.copyOf(sockets);
        }
        for (Socket socket : copy) {
            closeQuietly(socket);
        }
    }

    @Override
    public void close() {
        acceptOpen = false;
        cut();
        closeQuietly(listen);
        pumps.shutdownNow();
    }

    private void acceptLoop() {
        while (acceptOpen) {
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
                synchronized (gate) {
                    sockets.add(client);
                    sockets.add(up);
                }
                connected.countDown();
                pumps.execute(() -> pump(client, up));
                pumps.execute(() -> pump(up, client));
            } catch (IOException e) {
                closeQuietly(client);
                closeQuietly(up);
            }
        }
    }

    private void pump(Socket from, Socket to) {
        byte[] buf = new byte[8192];
        try {
            InputStream in = from.getInputStream();
            OutputStream out = to.getOutputStream();
            while (true) {
                int n = in.read(buf);
                if (n < 0) {
                    return;
                }
                synchronized (gate) {
                    while (state == State.FROZEN) {
                        gate.wait();
                    }
                    if (state == State.CUT) {
                        return;
                    }
                }
                out.write(buf, 0, n);
                out.flush();
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        } catch (IOException e) {
            // cut closes the sockets; the read or write then fails
        } finally {
            // A client that goes away, including during a freeze, must not leave the upstream accepted.
            closeQuietly(from);
            closeQuietly(to);
        }
    }

    private static void closeQuietly(Socket socket) {
        try {
            socket.close();
        } catch (IOException ignored) {
            // cut and close are best-effort
        }
    }

    private static void closeQuietly(ServerSocket socket) {
        try {
            socket.close();
        } catch (IOException ignored) {
            // the accept loop treats this as shutdown
        }
    }
}
