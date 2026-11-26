package dev.fleetrelay.testsupport;

import static org.junit.jupiter.api.Assertions.fail;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.UUID;
import org.junit.jupiter.api.Assumptions;
import org.testcontainers.DockerClientFactory;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.containers.wait.strategy.Wait;
import org.testcontainers.utility.DockerImageName;

/**
 * One shared Redis, the same way {@link PostgresFixture} shares PostgreSQL. The image tag is read from
 * {@code tests/integration/compose.yml} (the {@code redis} service). {@code FLEETRELAY_TEST_REDIS_ADDR}
 * ({@code host:port}) skips the container. Without Docker and without that variable the call skips, unless
 * {@code FLEETRELAY_REQUIRE_INTEGRATION=1}, in which case it fails.
 *
 * <p>The container is named {@code frj-tredis-<pid>-<8 hex>} and stopped when the JVM exits. The pid keeps the
 * name off the {@code p2-1} label, so {@code frstack down --label p2-1} does not remove a live test Redis.
 * {@link #close()} is idempotent and does not stop the shared server, so a later test in the same JVM can still
 * {@link #ping}.
 */
public final class RedisFixture implements AutoCloseable {

    public static final String SKIP_MESSAGE = "integration test requires Docker or FLEETRELAY_TEST_REDIS_ADDR";

    public static final String FAIL_MESSAGE = "Docker or FLEETRELAY_TEST_REDIS_ADDR is required";

    private static GenericContainer<?> container;

    /** {@code host:port}, the form {@code FLEETRELAY_TEST_REDIS_ADDR} and the Go services use. */
    public final String address;

    private boolean closed;

    private RedisFixture(String address) {
        this.address = address;
    }

    public static RedisFixture open() {
        String configured = System.getenv("FLEETRELAY_TEST_REDIS_ADDR");
        boolean require = "1".equals(System.getenv("FLEETRELAY_REQUIRE_INTEGRATION"));
        boolean blank = configured == null || configured.isBlank();
        FixtureDecision decision = FixtureDecision.decide(configured, blank && dockerAvailable(), require, FAIL_MESSAGE,
                SKIP_MESSAGE);
        String address = switch (decision.action) {
            case EXTERNAL -> decision.databaseUrl.trim();
            case CONTAINER -> containerAddress();
            case FAIL -> {
                fail(decision.message);
                throw new IllegalStateException(decision.message);
            }
            case SKIP -> {
                Assumptions.abort(decision.message);
                throw new IllegalStateException(decision.message);
            }
        };
        return new RedisFixture(address);
    }

    /** The {@code image:} of the {@code redis} service in {@code tests/integration/compose.yml}. */
    public static String imageTag() {
        return imageFromCompose(Worktree.read(Worktree.root().resolve("tests/integration/compose.yml")));
    }

    static String imageFromCompose(String text) {
        boolean inRedis = false;
        for (String raw : text.split("\n", -1)) {
            String line = raw.stripTrailing();
            if (line.equals("  redis:")) {
                inRedis = true;
                continue;
            }
            if (!inRedis) {
                continue;
            }
            if (line.startsWith("  ") && !line.startsWith("   ")) {
                break;
            }
            String trimmed = line.trim();
            if (trimmed.startsWith("image:")) {
                String image = trimmed.substring("image:".length()).trim();
                if (image.isEmpty() || image.startsWith("$") || image.startsWith("\"")) {
                    throw new IllegalStateException("unsupported redis image line: " + trimmed);
                }
                return image;
            }
        }
        throw new IllegalStateException("redis image not found in compose");
    }

    /** RESP {@code PING}. Returns {@code PONG} or throws. */
    public static String ping(String address) throws IOException {
        int colon = address.lastIndexOf(':');
        if (colon <= 0 || colon == address.length() - 1) {
            throw new IllegalArgumentException("redis address must be host:port, got " + address);
        }
        String host = address.substring(0, colon);
        int port = Integer.parseInt(address.substring(colon + 1));
        try (Socket socket = new Socket()) {
            socket.connect(new InetSocketAddress(host, port), 2000);
            socket.setSoTimeout(2000);
            OutputStream out = socket.getOutputStream();
            out.write("*1\r\n$4\r\nPING\r\n".getBytes(StandardCharsets.US_ASCII));
            out.flush();
            InputStream in = socket.getInputStream();
            byte[] buf = in.readNBytes(7);
            String line = new String(buf, StandardCharsets.US_ASCII).trim();
            if (!"+PONG".equals(line)) {
                throw new IOException("redis PING returned " + line);
            }
            return "PONG";
        }
    }

    @Override
    public void close() {
        closed = true;
    }

    public boolean closed() {
        return closed;
    }

    private static String containerAddress() {
        GenericContainer<?> running = container();
        return running.getHost() + ":" + running.getMappedPort(6379);
    }

    @SuppressWarnings("resource")
    private static synchronized GenericContainer<?> container() {
        if (container == null) {
            String image = imageTag();
            GenericContainer<?> created = new GenericContainer<>(DockerImageName.parse(image))
                    .withExposedPorts(6379)
                    .withCommand("redis-server", "--save", "", "--appendonly", "no")
                    .waitingFor(Wait.forLogMessage(".*Ready to accept connections.*", 1));
            String name = containerName();
            created = created.withCreateContainerCmdModifier(cmd -> cmd.withName(name));
            created.start();
            GenericContainer<?> started = created;
            Runtime.getRuntime().addShutdownHook(new Thread(started::stop));
            container = started;
        }
        return container;
    }

    /** Label token is {@code tredis-<pid>}, not {@code p2-1}. */
    static String containerName() {
        String suffix = UUID.randomUUID().toString().replace("-", "").substring(0, 8);
        return "frj-tredis-" + ProcessHandle.current().pid() + "-" + suffix;
    }

    private static boolean dockerAvailable() {
        try {
            return DockerClientFactory.instance().isDockerAvailable();
        } catch (RuntimeException e) {
            return false;
        }
    }
}
