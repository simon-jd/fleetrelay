package dev.fleetrelay.dispatcher;

import com.github.dockerjava.api.model.ExposedPort;
import com.github.dockerjava.api.model.PortBinding;
import com.github.dockerjava.api.model.Ports;
import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.RedisFixture;
import java.time.Duration;
import java.util.UUID;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.containers.wait.strategy.Wait;
import org.testcontainers.utility.DockerImageName;

/** A Redis this test owns. The name starts with {@code frj-p24-}. {@link #close()} stops only this container. */
final class PrivateRedis implements AutoCloseable {

    final GenericContainer<?> container;
    final int hostPort;
    final String address;
    final Probe probe;

    private PrivateRedis(GenericContainer<?> container, int hostPort, Probe probe) {
        this.container = container;
        this.hostPort = hostPort;
        this.address = "127.0.0.1:" + hostPort;
        this.probe = probe;
    }

    static PrivateRedis start() {
        int port;
        try {
            port = FreePort.ephemeral();
        } catch (java.io.IOException e) {
            throw new IllegalStateException(e);
        }
        String name = "frj-p24-redis-" + UUID.randomUUID().toString().substring(0, 8);
        Pinned created = new Pinned(DockerImageName.parse(RedisFixture.imageTag()), port);
        created.withCommand("redis-server", "--save", "", "--appendonly", "no");
        created.waitingFor(Wait.forLogMessage(".*Ready to accept connections.*", 1));
        created.withCreateContainerCmdModifier(cmd -> {
            cmd.withName(name);
            if (cmd.getHostConfig() != null) {
                cmd.getHostConfig().withPortBindings(new PortBinding(
                        Ports.Binding.bindIpAndPort("127.0.0.1", port), new ExposedPort(6379)));
            }
        });
        try {
            created.start();
            if (created.getMappedPort(6379) != port) {
                throw new IllegalStateException("Redis port moved at startup");
            }
            return new PrivateRedis(created, port, new Probe("127.0.0.1:" + port));
        } catch (RuntimeException | Error e) {
            created.stop();
            throw e;
        }
    }

    void stopOwned(String id) {
        requireId(id);
        container.getDockerClient().stopContainerCmd(id).withTimeout(5).exec();
        if (Boolean.TRUE.equals(container.getDockerClient().inspectContainerCmd(id).exec().getState().getRunning())) {
            throw new IllegalStateException("Redis still running after Docker stop");
        }
    }

    void startOwned(String id) {
        requireId(id);
        container.getDockerClient().startContainerCmd(id).exec();
        var info = container.getDockerClient().inspectContainerCmd(id).exec();
        var bindings = info.getNetworkSettings().getPorts().getBindings().get(new ExposedPort(6379));
        if (!Boolean.TRUE.equals(info.getState().getRunning()) || bindings == null || bindings.length != 1
                || !Integer.toString(hostPort).equals(bindings[0].getHostPortSpec())) {
            throw new IllegalStateException("Redis restarted with a different port or state");
        }
    }

    private void requireId(String id) {
        if (!id.equals(container.getContainerId())) {
            throw new IllegalArgumentException("unexpected Redis container ID");
        }
    }

    @Override
    public void close() {
        try {
            probe.close();
        } finally {
            container.stop();
        }
    }

    void awaitPing(Duration bound) {
        long end = System.nanoTime() + bound.toNanos();
        RuntimeException last = null;
        while (System.nanoTime() < end) {
            try {
                probe.reconnect();
                return;
            } catch (RuntimeException e) {
                last = e;
                Support.sleep(Duration.ofMillis(100));
            }
        }
        throw new IllegalStateException("redis did not accept connections", last);
    }

    /** Pins {@code 127.0.0.1:hostPort -> 6379} so a restart keeps the same host port. */
    private static final class Pinned extends GenericContainer<Pinned> {
        private Pinned(DockerImageName image, int hostPort) {
            super(image);
            addFixedExposedPort(hostPort, 6379);
        }
    }
}

/** Loopback route to a private Redis. Retiring a generation drops its kernel backlog and joins its pumps. */
final class RedisRoute implements AutoCloseable {
    private final java.net.InetSocketAddress upstream;
    private final java.util.function.Consumer<String> event;
    private final java.util.Set<Pair> pairs = new java.util.HashSet<>();
    private final java.util.Set<Thread> workers = new java.util.HashSet<>();
    private final java.util.List<Throwable> errors = new java.util.ArrayList<>();
    private java.net.ServerSocket listener;
    private Thread acceptor;
    private int port, generation;
    private boolean retiring;
    private int forwarded;
    Runnable beforeAccept = () -> {};
    Runnable afterAccept = () -> {};

    RedisRoute(int backendPort, java.util.function.Consumer<String> event) {
        upstream = new java.net.InetSocketAddress(java.net.InetAddress.getLoopbackAddress(), backendPort);
        this.event = event;
    }

    synchronized void open() {
        if (listener != null || retiring || !workers.isEmpty() || !pairs.isEmpty()) {
            throw new IllegalStateException("previous Redis route still active");
        }
        try {
            var server = new java.net.ServerSocket();
            try {
                server.setReuseAddress(true);
                server.bind(new java.net.InetSocketAddress(java.net.InetAddress.getLoopbackAddress(), port));
                port = server.getLocalPort();
                listener = server;
                int current = ++generation;
                acceptor = Thread.ofVirtual().name("redis-route-" + current).unstarted(() -> accept(server, current));
                event.accept("open " + current + " " + port);
                acceptor.start();
            } catch (Throwable e) {
                server.close();
                listener = null;
                throw e;
            }
        } catch (java.io.IOException e) {
            throw new java.io.UncheckedIOException(e);
        }
    }

    synchronized String address() {
        return "127.0.0.1:" + port;
    }

    synchronized int pairs() {
        return pairs.size();
    }

    synchronized int forwarded() {
        return forwarded;
    }

    private void accept(java.net.ServerSocket server, int current) {
        try {
            while (!server.isClosed()) {
                beforeAccept.run();
                var client = server.accept();
                try {
                    afterAccept.run();
                    synchronized (this) {
                        if (listener != server) {
                            return;
                        }
                        var pair = new Pair(client);
                        pairs.add(pair);
                        runOwned(() -> connect(pair, current));
                        client = null; // the pair now owns this socket
                    }
                } finally {
                    if (client != null) {
                        client.close();
                    }
                }
            }
        } catch (Throwable e) {
            synchronized (this) {
                if (listener == server) {
                    errors.add(e);
                }
            }
        }
    }

    private static final class Pair {
        final java.net.Socket client;
        final java.net.Socket backend = new java.net.Socket();

        Pair(java.net.Socket client) {
            this.client = client;
        }
    }

    private void runOwned(Runnable task) {
        var thread = Thread.ofVirtual().name("redis-route-pump").unstarted(() -> {
            try {
                task.run();
            } catch (Throwable t) {
                synchronized (this) {
                    errors.add(t);
                }
            } finally {
                synchronized (this) {
                    workers.remove(Thread.currentThread());
                }
            }
        });
        workers.add(thread);
        thread.start();
    }

    private void connect(Pair pair, int current) {
        try {
            pair.backend.connect(upstream, 1500);
            synchronized (this) {
                if (generation != current || listener == null || !pairs.contains(pair)) {
                    return;
                }
                event.accept("forward " + current + " " + pair.client.getPort() + " " + pair.backend.getLocalPort());
                forwarded++;
                runOwned(() -> pump(pair, pair.backend, pair.client, current));
            }
            pump(pair, pair.client, pair.backend, current);
        } catch (java.io.IOException e) {
            event.accept("backend-io " + current + " " + e.getClass().getSimpleName());
        } finally {
            finish(pair, current);
        }
    }

    private void pump(Pair pair, java.net.Socket from, java.net.Socket to, int current) {
        try {
            from.getInputStream().transferTo(to.getOutputStream());
        } catch (java.io.IOException e) {
            event.accept("route-io " + current + " " + e.getClass().getSimpleName());
        } finally {
            finish(pair, current);
        }
    }

    private synchronized void finish(Pair pair, int current) {
        if (!pairs.remove(pair)) {
            return;
        }
        try (var client = pair.client; var backend = pair.backend) {
            event.accept("close-pair " + current + " " + client.getPort());
        } catch (java.io.IOException e) {
            errors.add(e);
        }
    }

    void retire() {
        java.util.List<Thread> join;
        int current;
        synchronized (this) {
            if (listener == null) {
                return;
            }
            current = generation;
            retiring = true;
            var old = listener;
            listener = null;
            try {
                old.close();
            } catch (java.io.IOException e) {
                errors.add(e);
            }
            java.util.List.copyOf(pairs).forEach(p -> finish(p, current));
            join = new java.util.ArrayList<>(workers);
            join.add(acceptor);
        }
        join.forEach(Thread::interrupt);
        long deadline = System.nanoTime() + Duration.ofSeconds(5).toNanos();
        boolean interrupted = Thread.interrupted();
        try {
            for (Thread t : join) {
                while (t.isAlive() && System.nanoTime() < deadline) {
                    try {
                        t.join(Duration.ofNanos(Math.max(0, deadline - System.nanoTime())));
                    } catch (InterruptedException e) {
                        interrupted = true;
                    }
                }
            }
        } finally {
            if (interrupted) {
                Thread.currentThread().interrupt();
            }
        }
        synchronized (this) {
            if (!workers.isEmpty() || !pairs.isEmpty() || acceptor.isAlive()) {
                throw new IllegalStateException("retired route has active sockets or workers");
            }
            if (!errors.isEmpty()) {
                throw new IllegalStateException("Redis route worker failed", errors.getFirst());
            }
            retiring = false;
            event.accept("retired " + current + " " + port);
        }
    }

    @Override
    public void close() {
        retire();
    }
}
