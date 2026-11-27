package dev.fleetrelay.dispatcher;

import io.lettuce.core.ClientOptions;
import io.lettuce.core.RedisClient;
import io.lettuce.core.RedisURI;
import io.lettuce.core.SocketOptions;
import io.lettuce.core.TimeoutOptions;
import io.lettuce.core.XAddArgs;
import io.lettuce.core.api.StatefulRedisConnection;
import io.lettuce.core.api.sync.RedisCommands;
import io.lettuce.core.resource.ClientResources;
import io.lettuce.core.resource.DefaultClientResources;
import java.time.Duration;
import java.util.Map;
import java.util.concurrent.TimeUnit;

/**
 * The phase-1 start copy's Redis client, kept as the F07 negative control. Auto-reconnect is on, and a connection that
 * is not open is replaced without closing it, so its watchdog reconnects the old socket after an outage. The review
 * measured 1 to 4 clients over 3 restarts with this wiring. Production is {@link LettuceRedisOps}.
 */
final class StartCopyRedisOps implements RedisOps {

    private static final Duration TIMEOUT = Outbox.PUBLICATION_TIMEOUT;

    private final ClientResources resources;
    private final RedisClient client;
    private StatefulRedisConnection<String, String> connection;
    private boolean closed;

    StartCopyRedisOps(String address) {
        LettuceRedisOps.HostPort hp = LettuceRedisOps.HostPort.parse(address);
        resources = DefaultClientResources.builder().ioThreadPoolSize(2).computationThreadPoolSize(2).build();
        RedisURI uri = RedisURI.Builder.redis(hp.host(), hp.port()).withTimeout(TIMEOUT).build();
        client = RedisClient.create(resources, uri);
        client.setOptions(ClientOptions.builder()
                .autoReconnect(true)
                .disconnectedBehavior(ClientOptions.DisconnectedBehavior.REJECT_COMMANDS)
                .socketOptions(SocketOptions.builder().connectTimeout(TIMEOUT).build())
                .timeoutOptions(TimeoutOptions.enabled(TIMEOUT))
                .build());
    }

    private synchronized RedisCommands<String, String> sync() {
        if (closed) {
            throw new IllegalStateException("redis: client is closed");
        }
        if (connection == null || !connection.isOpen()) {
            connection = client.connect();
        }
        return connection.sync();
    }

    @Override
    public String get(String key) {
        return sync().get(key);
    }

    @Override
    public String xadd(String stream, long maxLen, Map<String, String> fields) {
        if (maxLen > 0) {
            return sync().xadd(stream, XAddArgs.Builder.maxlen(maxLen).approximateTrimming(), fields);
        }
        return sync().xadd(stream, fields);
    }

    @Override
    public void ping() {
        sync().ping();
    }

    @Override
    public void close() {
        StatefulRedisConnection<String, String> open;
        synchronized (this) {
            closed = true;
            open = connection;
            connection = null;
        }
        if (open != null) {
            open.close();
        }
        boolean interrupted = Thread.interrupted();
        try {
            client.shutdown(0, 2, TimeUnit.SECONDS);
            resources.shutdown(0, 2, TimeUnit.SECONDS);
        } catch (RuntimeException ignored) {
            // Test teardown only.
        } finally {
            if (interrupted) {
                Thread.currentThread().interrupt();
            }
        }
    }
}
