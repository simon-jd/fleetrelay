package dev.fleetrelay.testsupport;

import static org.junit.jupiter.api.Assertions.fail;

import java.io.IOException;
import java.io.UncheckedIOException;
import java.net.StandardProtocolFamily;
import java.net.UnixDomainSocketAddress;
import java.nio.ByteBuffer;
import java.nio.channels.SocketChannel;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermissions;
import java.time.Duration;
import java.time.Instant;
import java.util.Comparator;
import java.util.UUID;
import java.util.stream.Stream;
import org.junit.jupiter.api.Assumptions;
import org.testcontainers.DockerClientFactory;
import org.testcontainers.containers.BindMode;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.containers.wait.strategy.Wait;
import org.testcontainers.utility.DockerImageName;

/**
 * A private Redis that listens only on a unix socket, for the {@code REDIS_ADDR} rule that treats an address with a
 * {@code '/'} as a socket path. The socket lives in a host temporary directory that is bind-mounted into the
 * container, so a process on the host dials {@link #socketPath}. The image is {@link RedisFixture#imageTag()}.
 *
 * <p>The REQUIRE rule is {@link RedisFixture}'s: without Docker the call skips, unless
 * {@code FLEETRELAY_REQUIRE_INTEGRATION=1}, in which case it fails. There is no external-server variant:
 * {@code FLEETRELAY_TEST_REDIS_ADDR} names a TCP server, which cannot provide a socket in a directory of ours.
 *
 * <p>Each {@link #open()} starts its own container, named {@code frj-tredis-sock-<pid>-<8 hex>} (outside every
 * package label, like {@link RedisFixture}). {@link #close()} stops it and removes the directory; it is idempotent.
 */
public final class RedisUnixSocketFixture implements AutoCloseable {

    public static final String SKIP_MESSAGE = "integration test requires Docker for the unix-socket Redis";

    public static final String FAIL_MESSAGE = "Docker is required for the unix-socket Redis";

    static final String CONTAINER_DIR = "/frj-redis-socket";

    static final String SOCKET_NAME = "redis.sock";

    private final GenericContainer<?> container;

    private final Path directory;

    /** The socket on the host, {@code <temporary directory>/redis.sock}. */
    public final Path socketPath;

    private boolean closed;

    private RedisUnixSocketFixture(GenericContainer<?> container, Path directory) {
        this.container = container;
        this.directory = directory;
        this.socketPath = directory.resolve(SOCKET_NAME);
    }

    public static RedisUnixSocketFixture open() {
        boolean require = "1".equals(System.getenv("FLEETRELAY_REQUIRE_INTEGRATION"));
        FixtureDecision decision = FixtureDecision.decide(null, dockerAvailable(), require, FAIL_MESSAGE, SKIP_MESSAGE);
        switch (decision.action) {
            case CONTAINER -> {
                return start();
            }
            case FAIL -> {
                fail(decision.message);
                throw new IllegalStateException(decision.message);
            }
            case SKIP -> {
                Assumptions.abort(decision.message);
                throw new IllegalStateException(decision.message);
            }
            default -> throw new IllegalStateException("unexpected fixture decision " + decision.action);
        }
    }

    /** The Redis server command: no TCP listener, the socket in the bind-mounted directory, open to every user. */
    static String[] command() {
        return new String[] {"redis-server", "--save", "", "--appendonly", "no", "--port", "0", "--unixsocket",
            CONTAINER_DIR + "/" + SOCKET_NAME, "--unixsocketperm", "777"};
    }

    @SuppressWarnings("resource")
    private static RedisUnixSocketFixture start() {
        Path directory;
        try {
            directory = Files.createTempDirectory("frj-redis-sock-");
            // The server runs as the image's redis user, which must create the socket in the directory.
            Files.setPosixFilePermissions(directory, PosixFilePermissions.fromString("rwxrwxrwx"));
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
        String name = containerName();
        GenericContainer<?> created = new GenericContainer<>(DockerImageName.parse(RedisFixture.imageTag()))
                .withFileSystemBind(directory.toString(), CONTAINER_DIR, BindMode.READ_WRITE)
                .withCommand(command())
                .waitingFor(Wait.forLogMessage(".*Ready to accept connections.*", 1))
                .withCreateContainerCmdModifier(cmd -> cmd.withName(name));
        RedisUnixSocketFixture fixture = new RedisUnixSocketFixture(created, directory);
        try {
            created.start();
            awaitSocket(fixture.socketPath, Duration.ofSeconds(10));
        } catch (RuntimeException e) {
            fixture.close();
            throw e;
        }
        return fixture;
    }

    private static void awaitSocket(Path socket, Duration timeout) {
        Instant deadline = Instant.now().plus(timeout);
        while (!Files.exists(socket)) {
            if (Instant.now().isAfter(deadline)) {
                throw new IllegalStateException("redis socket did not appear: " + socket);
            }
            try {
                Thread.sleep(50);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                throw new IllegalStateException("interrupted while waiting for " + socket, e);
            }
        }
    }

    /** RESP {@code PING} through a unix socket. Returns {@code PONG} or throws. */
    public static String ping(Path socket) throws IOException {
        try (SocketChannel channel = SocketChannel.open(StandardProtocolFamily.UNIX)) {
            channel.connect(UnixDomainSocketAddress.of(socket));
            channel.write(ByteBuffer.wrap("*1\r\n$4\r\nPING\r\n".getBytes(StandardCharsets.US_ASCII)));
            ByteBuffer reply = ByteBuffer.allocate(7);
            while (reply.hasRemaining()) {
                if (channel.read(reply) < 0) {
                    break;
                }
            }
            String line = new String(reply.array(), 0, reply.position(), StandardCharsets.US_ASCII).trim();
            if (!"+PONG".equals(line)) {
                throw new IOException("redis PING returned " + line);
            }
            return "PONG";
        }
    }

    /** The host directory that holds the socket; removed by {@link #close()}. */
    public Path directory() {
        return directory;
    }

    @Override
    public void close() {
        if (closed) {
            return;
        }
        closed = true;
        try {
            container.stop();
        } finally {
            deleteTree(directory);
        }
    }

    public boolean closed() {
        return closed;
    }

    static void deleteTree(Path root) {
        if (!Files.exists(root)) {
            return;
        }
        try (Stream<Path> paths = Files.walk(root)) {
            for (Path path : paths.sorted(Comparator.reverseOrder()).toList()) {
                Files.deleteIfExists(path);
            }
        } catch (IOException e) {
            throw new UncheckedIOException("could not remove " + root, e);
        }
    }

    /** Label token is {@code tredis-sock-<pid>}, outside every package label. */
    static String containerName() {
        String suffix = UUID.randomUUID().toString().replace("-", "").substring(0, 8);
        return "frj-tredis-sock-" + ProcessHandle.current().pid() + "-" + suffix;
    }

    private static boolean dockerAvailable() {
        try {
            return DockerClientFactory.instance().isDockerAvailable();
        } catch (RuntimeException e) {
            return false;
        }
    }
}
