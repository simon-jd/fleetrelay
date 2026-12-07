package dev.fleetrelay.gateway.support;

import dev.fleetrelay.config.GoConfig;
import dev.fleetrelay.gateway.GatewayEnvironment;
import dev.fleetrelay.gateway.GatewaySignals;
import dev.fleetrelay.gateway.connect.ConnectHooks;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.RedisFixture;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.UUID;
import java.util.function.BooleanSupplier;
import org.springframework.context.ApplicationContextInitializer;
import org.springframework.context.ConfigurableApplicationContext;
import org.springframework.context.event.ContextClosedEvent;
import org.springframework.core.env.MapPropertySource;

/**
 * Starts Redis, the control-api stub, and dynamic HTTP and gRPC ports before the gateway context refreshes.
 * The environment override is installed here, not in a test-class static initializer. Ports are also forced with a
 * first property source because the environment post-processor has already run.
 */
public class GatewayLab implements ApplicationContextInitializer<ConfigurableApplicationContext> {

    public static volatile Handle current;

    private final String caseName;

    public GatewayLab(String caseName) {
        this.caseName = caseName;
    }

    @Override
    public void initialize(ConfigurableApplicationContext context) {
        try {
            initializeChecked(context);
        } catch (IOException failure) {
            throw new UncheckedIOException(failure);
        }
    }

    private void initializeChecked(ConfigurableApplicationContext context) throws IOException {
        Handle handle = new Handle();
        current = handle;
        handle.redis = RedisFixture.open();
        handle.stub = new HttpStub();
        handle.stub.start();
        handle.httpPort = FreePort.ephemeral();
        handle.grpcPort = FreePort.ephemeral();
        handle.gatewayId = "gw" + UUID.randomUUID().toString().replace("-", "").substring(0, 12);
        customize(handle);
        String redisAddr = handle.redisProxy == null
                ? handle.redis.address
                : "127.0.0.1:" + handle.redisProxy.port();
        if (handle.tcpProxy != null) {
            redisAddr = "127.0.0.1:" + handle.tcpProxy.port();
        }
        String control = handle.httpProxy == null
                ? "http://127.0.0.1:" + handle.stub.port()
                : "http://127.0.0.1:" + handle.httpProxy.port();
        Map<String, String> env = new LinkedHashMap<>();
        env.put("GATEWAY_ID", handle.gatewayId);
        env.put("REDIS_ADDR", redisAddr);
        env.put("CONTROL_API_URL", control);
        env.put("HTTP_ADDR", "127.0.0.1:" + handle.httpPort);
        env.put("GRPC_ADDR", "127.0.0.1:" + handle.grpcPort);
        env.put("INTERNAL_SHARED_TOKEN", "dev-internal-only");
        env.put("DEV_OPERATOR_TOKEN", "dev-operator-token");
        env.put("DEV_VIEWER_TOKEN", "dev-viewer-token");
        GatewayEnvironment.use(GoConfig.of(env));
        handle.root = Ctx.background().withCancel();
        GatewaySignals.publish(handle.root);
        Map<String, Object> props = new HashMap<>();
        props.put("server.port", Integer.toString(handle.httpPort));
        props.put("server.address", "127.0.0.1");
        props.put("spring.grpc.server.address", "127.0.0.1:" + handle.grpcPort);
        props.put("fleetrelay.case", caseName + "-" + handle.gatewayId);
        // Boot 4 reads EnvironmentPostProcessors only from spring.factories, so the gateway's property map reaches a test
        // context only through these ports. main applies the map from an initializer; in platform mode its one
        // difference, spring.threads.virtual.enabled=false, is mirrored here so Boot's virtual Tomcat executor is off
        // as in the process. Default mode: unchanged.
        if (!dev.fleetrelay.gateway.GatewayThreads.mode().isVirtual()) {
            props.put("spring.threads.virtual.enabled", "false");
        }
        context.getEnvironment().getPropertySources().addFirst(new MapPropertySource("fleetrelay-test-ports", props));
        context.addApplicationListener((ContextClosedEvent event) -> {
            if (handle.root != null) {
                handle.root.cancel();
            }
            GatewayEnvironment.clear();
            GatewaySignals.clear();
            ConnectHooks.reset();
            dev.fleetrelay.gateway.ws.ConsoleHooks.reset();
            closeQuiet(handle.stub);
            closeQuiet(handle.httpProxy);
            closeQuiet(handle.redisProxy);
            closeQuiet(handle.tcpProxy);
        });
    }

    /** Subclasses start proxies and point the gateway at them before the environment is installed. */
    protected void customize(Handle handle) throws IOException {}

    public static void awaitReady() {
        Handle handle = current;
        URI url = URI.create("http://127.0.0.1:" + handle.httpPort + "/readyz");
        HttpClient client = HttpClient.newBuilder().connectTimeout(Duration.ofMillis(300)).build();
        long deadline = System.nanoTime() + Duration.ofSeconds(20).toNanos();
        String last = "none";
        while (System.nanoTime() < deadline) {
            try {
                HttpResponse<String> response = client.send(
                        HttpRequest.newBuilder(url).timeout(Duration.ofMillis(500)).GET().build(),
                        HttpResponse.BodyHandlers.ofString());
                last = response.statusCode() + " " + response.body();
                if (response.statusCode() == 200) {
                    return;
                }
            } catch (Exception failure) {
                last = failure.getClass().getSimpleName() + " " + failure.getMessage();
            }
            try {
                Thread.sleep(30);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                throw new IllegalStateException("interrupted");
            }
        }
        throw new IllegalStateException("readyz did not return 200: " + last);
    }

    public static void waitUntil(Duration bound, BooleanSupplier condition, String what) {
        long deadline = System.nanoTime() + bound.toNanos();
        while (System.nanoTime() < deadline) {
            if (condition.getAsBoolean()) {
                return;
            }
            try {
                Thread.sleep(20);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                throw new IllegalStateException(what, interrupted);
            }
        }
        throw new AssertionError(what);
    }

    private static void closeQuiet(AutoCloseable closeable) {
        if (closeable == null) {
            return;
        }
        try {
            closeable.close();
        } catch (Exception ignored) {
            // The context is already going away.
        }
    }

    public static final class Handle {
        public RedisFixture redis;
        public HttpStub stub;
        public FreezingTcpProxy httpProxy;
        public RedisFreezeProxy redisProxy;
        public TcpProxy tcpProxy;
        public int httpPort;
        public int grpcPort;
        public String gatewayId;
        public Ctx root;
    }
}
