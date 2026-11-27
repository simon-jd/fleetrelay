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
        created.start();
        if (created.getMappedPort(6379) != port) {
            created.stop();
            throw new IllegalStateException("redis host port is " + created.getMappedPort(6379));
        }
        return new PrivateRedis(created, port, new Probe("127.0.0.1:" + port));
    }

    void restart() {
        container.stop();
        container.start();
        if (container.getMappedPort(6379) != hostPort) {
            throw new IllegalStateException("redis host port moved to " + container.getMappedPort(6379));
        }
        probe.reconnect();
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
