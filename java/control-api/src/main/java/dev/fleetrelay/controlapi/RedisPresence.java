package dev.fleetrelay.controlapi;

import com.fasterxml.jackson.annotation.JsonProperty;
import dev.fleetrelay.config.ListenAddress;
import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.core.Presence;
import dev.fleetrelay.core.json.GoJson;
import io.lettuce.core.ClientOptions;
import io.lettuce.core.RedisClient;
import io.lettuce.core.RedisCommandExecutionException;
import io.lettuce.core.RedisCommandInterruptedException;
import io.lettuce.core.RedisURI;
import io.lettuce.core.SocketOptions;
import io.lettuce.core.TimeoutOptions;
import io.lettuce.core.api.StatefulRedisConnection;
import io.lettuce.core.api.sync.RedisCommands;
import io.lettuce.core.codec.ByteArrayCodec;
import io.lettuce.core.codec.RedisCodec;
import io.lettuce.core.codec.StringCodec;
import io.lettuce.core.resource.ClientResources;
import io.lettuce.core.resource.Delay;
import java.net.ConnectException;
import java.net.InetSocketAddress;
import java.net.NoRouteToHostException;
import java.net.Socket;
import java.net.StandardProtocolFamily;
import java.net.UnixDomainSocketAddress;
import java.net.UnknownHostException;
import java.nio.channels.SocketChannel;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Duration;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionStage;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Function;
import java.util.function.Supplier;
import tools.jackson.databind.ObjectReader;

/**
 * The presence func of {@code cmd/control-api/main.go:41-64} on Lettuce, with go-redis's connection behaviour:
 *
 * <ul>
 *   <li>Nothing is parsed or dialled at construction. {@code REDIS_ADDR} is split like Go's {@code net.Dial}
 *       ({@code host:port}, no scheme, no default port) when a connection is made, so a bad address fails the
 *       command (503) instead of the startup.
 *   <li>All callers share one in-flight connect. The first caller to find no connection installs an incomplete
 *       placeholder with {@code compareAndSet}; only that caller starts {@code connectAsync}, and Netty completes
 *       the placeholder whatever happens to any caller's thread. Callers only wait (bounded). A late success is
 *       kept and reused; a failure clears the reference so the next call makes a new attempt.
 *   <li>A connect dials up to {@link #DIAL_RETRIES} times, {@link #DIAL_RETRY_BACKOFF} apart, when the TCP dial
 *       itself fails (go-redis v9.22 {@code ConnPool.dialConn}: refused, unreachable, unresolvable, dial timeout or
 *       an address {@code net.Dial} rejects). After {@link #POOL_SIZE} failed connects, connects fail at once with
 *       the last dial error until a background probe, one dial a second, reaches the address
 *       ({@code dialErrorsNum} and {@code tryDial}).
 *   <li>A command that fails (timeout, closed or half-open connection, failed connect) drops the connection and is
 *       retried up to {@link #MAX_RETRIES} times with go-redis's backoff, as go-redis removes a bad connection from
 *       its pool and redials. An interrupted caller (the {@code /readyz} worker at 5 s) stops retrying.
 *   <li>A Redis error reply keeps the connection and is not retried ({@code isBadConn} is false and
 *       {@code shouldRetry} only takes LOADING, READONLY, CLUSTERDOWN, TRYAGAIN, MASTERDOWN, NOREPLICAS and
 *       {@code ERR max number of clients reached}); READONLY, and MOVED to this address, also drop the connection.
 *   <li>Values are raw bytes, as {@code rdb.Get(...).Bytes()} and {@code Result()} return them.
 * </ul>
 */
final class RedisPresence implements Presence, AutoCloseable {

    /** go-redis v9.22 {@code ReadTimeout} default (options.go:524); {@code WriteTimeout} follows it. */
    static final Duration COMMAND_TIMEOUT = Duration.ofSeconds(5);
    static final Duration CONNECT_TIMEOUT = Duration.ofSeconds(5);
    /** go-redis {@code Options.MaxRetries} default. */
    static final int MAX_RETRIES = 3;
    /** go-redis v9.22 {@code Options.DialerRetries} and {@code DialerRetryTimeout} defaults. */
    static final int DIAL_RETRIES = 5;
    static final Duration DIAL_RETRY_BACKOFF = Duration.ofMillis(100);
    /** go-redis {@code Options.PoolSize} default, {@code 10 * runtime.GOMAXPROCS(0)}. */
    static final int POOL_SIZE = 10 * Runtime.getRuntime().availableProcessors();
    /** The longest connect: every dial times out, with the backoff between dials, plus slack. */
    static final Duration WAIT_BOUND = CONNECT_TIMEOUT.multipliedBy(DIAL_RETRIES)
            .plus(DIAL_RETRY_BACKOFF.multipliedBy(DIAL_RETRIES - 1)).plusSeconds(1);
    private static final RedisCodec<String, byte[]> CODEC = RedisCodec.of(StringCodec.UTF8, ByteArrayCodec.INSTANCE);

    private static final ObjectReader OWNER_READER =
            GoJson.mapper().readerFor(Owner.class).withHandler(new GoDecode.FoldHandler()).with(java.util.Locale.ROOT);

    private final ClientResources resources;
    private final RedisClient client;
    private final Supplier<CompletionStage<StatefulRedisConnection<String, byte[]>>> connector;
    private final String address;
    private final AtomicInteger dialErrors = new AtomicInteger();
    private volatile Throwable lastDialError;
    private volatile boolean closed;
    private final AtomicReference<CompletableFuture<StatefulRedisConnection<String, byte[]>>> connection =
            new AtomicReference<>();

    /** Test seam: go-redis's {@code PoolSize}, the failed connects after which connects fail at once. */
    volatile int poolSize = POOL_SIZE;

    /** Test seam: runs after a caller saw no connection and before it tries to install its placeholder. */
    volatile Runnable afterEmptyRead = () -> {};

    RedisPresence(String address) {
        this.resources = ClientResources.builder().reconnectDelay(Delay.constant(Duration.ofMillis(500))).build();
        this.client = RedisClient.create(resources);
        client.setOptions(ClientOptions.builder()
                .autoReconnect(true)
                // go-redis's handshake is HELLO and CLIENT SETINFO; no extra PING round trip.
                .pingBeforeActivateConnection(false)
                .disconnectedBehavior(ClientOptions.DisconnectedBehavior.REJECT_COMMANDS)
                .socketOptions(SocketOptions.builder().connectTimeout(CONNECT_TIMEOUT).keepAlive(true).build())
                .timeoutOptions(TimeoutOptions.enabled(COMMAND_TIMEOUT))
                .build());
        this.connector = () -> client.connectAsync(CODEC, uri(address)).toCompletableFuture();
        this.address = address;
    }

    /** Test seam: the connect attempt is supplied by the caller. */
    RedisPresence(Supplier<CompletionStage<StatefulRedisConnection<String, byte[]>>> connector) {
        this.resources = null;
        this.client = null;
        this.connector = connector;
        this.address = null;
    }

    /** An address {@code net.Dial} rejects: a dial error to go-redis, so it is retried like a refused dial. */
    static final class DialFailure extends IllegalArgumentException {
        DialFailure(String message, Throwable cause) {
            super(message, cause);
        }
    }

    /**
     * go-redis dials {@code Options.Addr} with {@code net.Dial("tcp", addr)}: Go's {@code SplitHostPort} and
     * {@code LookupPort}, an empty host is the local system. Lettuce would accept a scheme or add port 6379.
     */
    static RedisURI uri(String address) {
        if (address.startsWith("/")) {
            // go-redis v9.22 options.go:469-475: an Addr starting with "/" is dialled on network "unix" (AM14 c).
            return RedisURI.Builder.socket(address).withTimeout(COMMAND_TIMEOUT).build();
        }
        ListenAddress parsed;
        try {
            parsed = ListenAddress.parse(address);
        } catch (IllegalArgumentException e) {
            throw new DialFailure("dial tcp " + address + ": " + e.getMessage(), e);
        }
        if (parsed.port() == 0) {
            throw new DialFailure("dial tcp " + address + ": connect: connection refused", null);
        }
        String host = parsed.host().isEmpty() ? "localhost"
                : parsed.zone().isEmpty() ? parsed.host() : parsed.host() + "%" + parsed.zone();
        return RedisURI.builder().withHost(host).withPort(parsed.port()).withTimeout(COMMAND_TIMEOUT).build();
    }

    /** The shared connect future (test visibility). */
    CompletableFuture<StatefulRedisConnection<String, byte[]>> currentAttempt() {
        return connection.get();
    }

    private CompletableFuture<StatefulRedisConnection<String, byte[]>> attempt() {
        for (;;) {
            CompletableFuture<StatefulRedisConnection<String, byte[]>> attempt = connection.get();
            if (attempt != null) {
                return attempt;
            }
            afterEmptyRead.run();
            CompletableFuture<StatefulRedisConnection<String, byte[]>> placeholder = new CompletableFuture<>();
            if (!connection.compareAndSet(null, placeholder)) {
                continue;
            }
            placeholder.whenComplete((c, e) -> {
                if (e != null) {
                    connection.compareAndSet(placeholder, null);
                }
            });
            if (dialErrors.get() >= poolSize) {
                Throwable last = lastDialError;
                placeholder.completeExceptionally(
                        new CircuitOpen(last != null ? last : new ConnectException("redis: dial errors")));
                return placeholder;
            }
            dial(placeholder, 0);
            return placeholder;
        }
    }

    /** One {@code dialConn}: a failed TCP dial is repeated, Netty and a delayed executor drive it, never a caller. */
    private void dial(CompletableFuture<StatefulRedisConnection<String, byte[]>> placeholder, int attempt) {
        CompletionStage<StatefulRedisConnection<String, byte[]>> stage;
        try {
            stage = connector.get();
        } catch (Throwable t) {
            stage = CompletableFuture.failedFuture(t);
        }
        stage.whenComplete((c, e) -> {
            if (e == null) {
                placeholder.complete(c);
                return;
            }
            Throwable cause = unwrap(e);
            if (!isDialError(cause)) {
                placeholder.completeExceptionally(cause);
                return;
            }
            if (attempt + 1 < DIAL_RETRIES && !closed) {
                CompletableFuture.delayedExecutor(DIAL_RETRY_BACKOFF.toMillis(), TimeUnit.MILLISECONDS)
                        .execute(() -> dial(placeholder, attempt + 1));
                return;
            }
            lastDialError = cause;
            placeholder.completeExceptionally(cause);
        });
    }

    /** go-redis {@code tryDial}: one dial a second until the address answers, then connects are allowed again. */
    private void tryDial() {
        while (!closed) {
            try {
                RedisURI target = uri(address == null ? "" : address);
                if (target.getSocket() != null) {
                    try (SocketChannel channel = SocketChannel.open(StandardProtocolFamily.UNIX)) {
                        channel.connect(UnixDomainSocketAddress.of(target.getSocket()));
                    }
                } else {
                    try (Socket socket = new Socket()) {
                        socket.connect(new InetSocketAddress(target.getHost(), target.getPort()),
                                (int) CONNECT_TIMEOUT.toMillis());
                    }
                }
                dialErrors.set(0);
                return;
            } catch (Exception e) {
                lastDialError = e;
            }
            try {
                Thread.sleep(1000);
            } catch (InterruptedException e) {
                return;
            }
        }
    }

    private static Throwable unwrap(Throwable e) {
        while ((e instanceof java.util.concurrent.CompletionException || e instanceof ExecutionException)
                && e.getCause() != null) {
            e = e.getCause();
        }
        return e;
    }

    /**
     * go-redis's dial error ({@code *net.OpError} with {@code Op == "dial"}). For a unix socket, epoll's
     * {@code NativeConnectException} (ECONNREFUSED) is a {@link ConnectException}; a missing path (ENOENT) surfaces
     * as a {@link java.io.FileNotFoundException}.
     */
    static boolean isDialError(Throwable e) {
        for (Throwable t = e; t != null; t = t.getCause() == t ? null : t.getCause()) {
            if (t instanceof ConnectException || t instanceof NoRouteToHostException
                    || t instanceof UnknownHostException || t instanceof DialFailure
                    || t instanceof java.io.FileNotFoundException) {
                return true;
            }
        }
        return false;
    }

    /** The last dial error, given to callers while {@code dialErrorsNum >= PoolSize}; it is not counted again. */
    static final class CircuitOpen extends RuntimeException {
        CircuitOpen(Throwable last) {
            super(last.getMessage(), last, false, false);
        }
    }

    StatefulRedisConnection<String, byte[]> connection() {
        return await(attempt());
    }

    /**
     * go-redis counts one dial error per failed {@code dialConn}, and every caller that needs a connection runs its
     * own. Here callers share one connect, so every caller that waited on a connect that failed with a dial error
     * counts once (R4-1): N concurrent callers open the circuit as fast as N go-redis callers do.
     */
    private void countDialError() {
        if (dialErrors.incrementAndGet() == poolSize) {
            Thread.ofVirtual().name("redis-trydial").start(this::tryDial);
        }
    }

    private StatefulRedisConnection<String, byte[]> await(
            CompletableFuture<StatefulRedisConnection<String, byte[]>> attempt) {
        try {
            return attempt.get(WAIT_BOUND.toMillis(), TimeUnit.MILLISECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("redis: interrupted waiting for connection", e);
        } catch (ExecutionException e) {
            if (!(e.getCause() instanceof CircuitOpen) && isDialError(e.getCause())) {
                countDialError();
            }
            throw new IllegalStateException("redis: " + e.getCause().getMessage(), e.getCause());
        } catch (TimeoutException e) {
            throw new IllegalStateException("redis: connect still in progress", e);
        }
    }

    /** Drops a connection that failed a command, so the next use dials again. */
    private void invalidate(CompletableFuture<StatefulRedisConnection<String, byte[]>> attempt) {
        if (attempt != null && connection.compareAndSet(attempt, null) && attempt.isDone()
                && !attempt.isCompletedExceptionally()) {
            attempt.join().closeAsync();
        }
    }

    /** One command with go-redis's retry loop: drop the bad connection, back off, redial. */
    private <T> T call(Function<RedisCommands<String, byte[]>, T> command) {
        RuntimeException last = null;
        for (int retry = 0; retry <= MAX_RETRIES; retry++) {
            if (retry > 0) {
                if (Thread.currentThread().isInterrupted()) {
                    break;
                }
                try {
                    // go-redis RetryBackoff(retry, 10 ms, 1 s): 10 ms plus jitter below 10 ms << retry; the middle.
                    Thread.sleep(Math.min(1000L, 10L + (10L << retry) / 2));
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    break;
                }
            }
            CompletableFuture<StatefulRedisConnection<String, byte[]>> attempt = attempt();
            StatefulRedisConnection<String, byte[]> conn;
            try {
                conn = await(attempt);
            } catch (RuntimeException e) {
                last = e;
                // A failed getConn: go-redis retries a dial error or EOF, but not a timeout (the new connection's
                // handshake), because retryTimeout is set only when a command read times out.
                if (isTimeout(e) || Thread.currentThread().isInterrupted()) {
                    break;
                }
                continue;
            }
            try {
                return command.apply(conn.sync());
            } catch (RedisCommandInterruptedException e) {
                Thread.currentThread().interrupt();
                throw e;
            } catch (RedisCommandExecutionException e) {
                // A server error reply: the connection is healthy.
                last = e;
                String reply = e.getMessage() == null ? "" : e.getMessage();
                if (badConnReply(reply)) {
                    invalidate(attempt);
                }
                if (!retryableReply(reply) || Thread.currentThread().isInterrupted()) {
                    break;
                }
            } catch (RuntimeException e) {
                last = e;
                invalidate(attempt);
                if (Thread.currentThread().isInterrupted()) {
                    break;
                }
            }
        }
        throw last;
    }

    static boolean isTimeout(Throwable e) {
        for (Throwable t = e; t != null; t = t.getCause() == t ? null : t.getCause()) {
            if (t instanceof io.lettuce.core.RedisCommandTimeoutException || t instanceof TimeoutException
                    || t instanceof io.netty.handler.timeout.TimeoutException) {
                return true;
            }
        }
        return false;
    }

    /** go-redis {@code shouldRetry} for a Redis error reply. */
    static boolean retryableReply(String s) {
        return s.startsWith("ERR max number of clients reached") || s.startsWith("LOADING ")
                || s.startsWith("READONLY ") || s.contains("-READONLY You can't write against a read only replica")
                || s.startsWith("CLUSTERDOWN ") || s.startsWith("TRYAGAIN ") || s.startsWith("MASTERDOWN ")
                || s.startsWith("NOREPLICAS ");
    }

    /** go-redis {@code isBadConn} for a Redis error reply: READONLY, or MOVED to the configured address. */
    boolean badConnReply(String s) {
        if (s.startsWith("READONLY ") || s.contains("-READONLY You can't write against a read only replica")) {
            return true;
        }
        if (s.startsWith("MOVED ") && address != null) {
            String[] parts = s.split(" ");
            return parts.length == 3 && parts[2].endsWith(address);
        }
        return false;
    }

    /** {@code {gateway_id, gateway_instance}} decoded like {@code json.Unmarshal} (Go's field-name fold). */
    static final class Owner {
        @JsonProperty("gateway_id") public String gatewayId;
        @JsonProperty("gateway_instance") public String gatewayInstance;
    }

    /**
     * {@code json.Unmarshal} reads the raw value: an invalid byte inside a string is one U+FFFD and an unpaired
     * surrogate escape is U+FFFD (AM13 b); outside a string either is a syntax error in both. The alive value is
     * compared as raw bytes with the decoded instance, as Go compares the two strings.
     */
    @Override
    public boolean online(String deviceId) {
        byte[] raw = call(redis -> redis.get(RedisKeys.presence(deviceId)));
        if (raw == null) {
            return false;
        }
        Owner owner = OWNER_READER.readValue(GoBytes.decodeReplacing(raw));
        String gateway = owner == null || owner.gatewayId == null ? "" : Requests.goString(owner.gatewayId);
        String instance = owner == null || owner.gatewayInstance == null ? "" : Requests.goString(owner.gatewayInstance);
        if (gateway.isEmpty() || instance.isEmpty()) {
            return false;
        }
        byte[] alive = call(redis -> redis.get(RedisKeys.gatewayAlive(gateway)));
        if (alive == null) {
            return false;
        }
        return MessageDigest.isEqual(alive, instance.getBytes(StandardCharsets.UTF_8));
    }

    /** {@code rdb.Ping(ctx)} for {@code /readyz}. */
    void ping() {
        call(RedisCommands::ping);
    }

    @Override
    public void close() {
        closed = true;
        CompletableFuture<StatefulRedisConnection<String, byte[]>> attempt = connection.getAndSet(null);
        if (attempt != null && attempt.isDone() && !attempt.isCompletedExceptionally()) {
            attempt.join().close();
        }
        if (client != null) {
            client.shutdown();
        }
        if (resources != null) {
            resources.shutdown();
        }
    }
}
