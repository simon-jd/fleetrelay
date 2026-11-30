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
    private final java.util.function.Consumer<String> event;
    private final io.lettuce.core.RedisConnectionStateListener listener;
    private volatile StatefulRedisConnection<String, String> first;
    private volatile StatefulRedisConnection<String, String> replacement;
    volatile boolean firstDisconnected;
    Runnable beforeReplacement = () -> {};


    StartCopyRedisOps(String address, java.util.function.Consumer<String> event) {
        this.event = event;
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
        listener = new io.lettuce.core.RedisConnectionStateListener() {
            @Override
            public void onRedisDisconnected(io.lettuce.core.RedisChannelHandler<?, ?> handle) {
                if (handle == first) {
                    firstDisconnected = true;
                    event.accept("first-disconnected " + System.identityHashCode(handle));
                }
            }
        };
        client.addListener(listener);
    }

    private synchronized RedisCommands<String, String> sync() {
        if (closed) {
            throw new IllegalStateException("redis: client is closed");
        }
        if (connection == null || !connection.isOpen()) {
            if (connection != null) {
                beforeReplacement.run();
            }
            connection = client.connect();
            if (first == null) {
                first = connection;
                event.accept("first-handle " + System.identityHashCode(first));
            } else {
                replacement = connection;
                event.accept("replacement-handle " + System.identityHashCode(replacement));
            }
        }
        return connection.sync();
    }

    /** Query through the two handles already obtained by the dispatcher. */
    java.util.List<Long> idsIfConnected() {
        var old = first;
        var next = replacement;
        if (old == null || next == null || !old.isOpen() || !next.isOpen()) {
            return java.util.List.of();
        }
        return java.util.List.of(old.sync().clientId(), next.sync().clientId());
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
        client.removeListener(listener);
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
