package dev.fleetrelay.dispatcher;

import io.lettuce.core.ClientOptions;
import io.lettuce.core.ConnectionFuture;
import io.lettuce.core.RedisClient;
import io.lettuce.core.RedisCommandExecutionException;
import io.lettuce.core.RedisCommandTimeoutException;
import io.lettuce.core.RedisConnectionException;
import io.lettuce.core.RedisURI;
import io.lettuce.core.SocketOptions;
import io.lettuce.core.TimeoutOptions;
import io.lettuce.core.XAddArgs;
import io.lettuce.core.api.StatefulRedisConnection;
import io.lettuce.core.codec.StringCodec;
import io.lettuce.core.resource.ClientResources;
import io.lettuce.core.resource.DefaultClientResources;
import io.lettuce.core.RedisFuture;
import io.netty.channel.Channel;
import java.time.Duration;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.locks.ReentrantLock;

/**
 * One shared Lettuce connection. Dial runs outside the lock. {@code CONNECTING} fails fast, and {@link #close()}
 * does not wait for a dial. Auto-reconnect is off, and the previous connection is closed before the next dial. A
 * command that finds the connection closed replaces it.
 */
public final class LettuceRedisOps implements RedisOps {

    enum State {
        IDLE, CONNECTING, OPEN, CLOSED
    }

    private static final Duration TIMEOUT = Outbox.PUBLICATION_TIMEOUT;

    private final ReentrantLock lock = new ReentrantLock();
    private final ClientResources resources;
    private final RedisClient client;
    private final RedisURI uri;
    private State state = State.IDLE;
    private StatefulRedisConnection<String, String> connection;

    public LettuceRedisOps(String address) {
        resources = DefaultClientResources.builder().ioThreadPoolSize(2).computationThreadPoolSize(2).build();
        uri = uri(address);
        TrackingClient created = new TrackingClient(resources, uri);
        client = created;
        client.setOptions(ClientOptions.builder()
                .autoReconnect(false)
                .disconnectedBehavior(ClientOptions.DisconnectedBehavior.REJECT_COMMANDS)
                .pingBeforeActivateConnection(false)
                .socketOptions(SocketOptions.builder().connectTimeout(TIMEOUT).build())
                .timeoutOptions(TimeoutOptions.enabled(TIMEOUT))
                .build());
    }

    State state() {
        lock.lock();
        try {
            return state;
        } finally {
            lock.unlock();
        }
    }

    @Override
    public String get(String key) {
        return await(connection().async().get(key));
    }

    @Override
    public String xadd(String stream, long maxLen, Map<String, String> fields) {
        if (maxLen > 0) {
            XAddArgs args = new XAddArgs().maxlen(maxLen).approximateTrimming();
            return await(connection().async().xadd(stream, args, fields));
        }
        return await(connection().async().xadd(stream, fields));
    }

    @Override
    public void ping() {
        await(connection().async().ping());
    }

    @Override
    public void close() {
        lock.lock();
        StatefulRedisConnection<String, String> open;
        try {
            state = State.CLOSED;
            open = connection;
            connection = null;
        } finally {
            lock.unlock();
        }
        if (open != null) {
            open.close();
        }
        // Loop shutdown interrupts this thread. Lettuce treats that as a failed client shutdown and then
        // skips the event-loop release, so clear the flag for these two calls and restore it afterwards.
        boolean interrupted = Thread.interrupted();
        try {
            client.shutdown(0, 2, TimeUnit.SECONDS);
        } catch (RuntimeException ignored) {
            // The sockets are already closing. The event loops still have to stop.
        }
        try {
            resources.shutdown(0, 2, TimeUnit.SECONDS);
        } catch (RuntimeException ignored) {
            // Same interrupt. A second caller is not expected; the client is already closed.
        }
        if (interrupted) {
            Thread.currentThread().interrupt();
        }
    }

    private StatefulRedisConnection<String, String> connection() {
        lockInterruptibly();
        StatefulRedisConnection<String, String> stale = null;
        try {
            if (state == State.CLOSED) {
                throw new IllegalStateException("redis: client is closed");
            }
            if (state == State.CONNECTING) {
                throw new IllegalStateException("redis: connection is connecting");
            }
            if (state == State.OPEN && connection != null && connection.isOpen()) {
                return connection;
            }
            if (state == State.OPEN) {
                stale = connection;
                connection = null;
            }
            state = State.CONNECTING;
        } finally {
            lock.unlock();
        }
        if (stale != null) {
            stale.close();
        }
        return dial();
    }

    private StatefulRedisConnection<String, String> dial() {
        // connectAsync wraps the handshake future. Cancelling the wrapper leaves the socket up, so remember
        // which channels already belonged to this client and close only the ones this dial adds.
        Set<Channel> preexisting = ((TrackingClient) client).openChannels();
        ConnectionFuture<StatefulRedisConnection<String, String>> dial = client.connectAsync(StringCodec.UTF8, uri);
        StatefulRedisConnection<String, String> opened = null;
        Throwable failure = null;
        boolean interrupted = false;
        try {
            opened = dial.get(TIMEOUT.toMillis(), TimeUnit.MILLISECONDS);
        } catch (InterruptedException e) {
            interrupted = true;
            failure = e;
            closeAbandoned(dial, preexisting);
        } catch (TimeoutException e) {
            failure = e;
            closeAbandoned(dial, preexisting);
        } catch (ExecutionException e) {
            failure = e.getCause() == null ? e : e.getCause();
            closeAbandoned(dial, preexisting);
        }
        boolean publish = failure == null && opened != null;
        lock.lock();
        try {
            if (state == State.CLOSED) {
                publish = false;
            } else if (publish) {
                connection = opened;
                state = State.OPEN;
                opened = null;
            } else if (state == State.CONNECTING) {
                state = State.IDLE;
            }
        } finally {
            lock.unlock();
        }
        if (opened != null) {
            opened.close();
        }
        if (interrupted) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("redis: dial canceled", failure);
        }
        if (!publish) {
            if (failure instanceof RuntimeException runtime) {
                throw runtime;
            }
            throw new IllegalStateException(failure == null ? "redis: dial failed" : failure.getMessage(), failure);
        }
        return connection;
    }

    /**
     * Give up a dial. {@code connectAsync} returns a future that does not cancel the handshake, so a wrapper cancel
     * leaves the socket in {@code CLIENT LIST}. Channels opened by this dial are closed here. A connect that won the
     * race is closed as well and is not published.
     */
    private void closeAbandoned(ConnectionFuture<StatefulRedisConnection<String, String>> dial, Set<Channel> preexisting) {
        dial.whenComplete((conn, err) -> {
            if (conn != null) {
                conn.close();
            }
        });
        if (!dial.cancel(true)) {
            try {
                StatefulRedisConnection<String, String> late = dial.get(0, TimeUnit.MILLISECONDS);
                if (late != null) {
                    late.close();
                }
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            } catch (ExecutionException | TimeoutException ignored) {
                // The dial already failed. Channels opened by it are closed below.
            }
        }
        ((TrackingClient) client).closeNewChannels(preexisting);
    }

    /**
     * {@link RedisClient#connectAsync} does not expose the in-flight channel. The client's channel group does, and a
     * subclass can see it.
     */
    private static final class TrackingClient extends RedisClient {
        TrackingClient(ClientResources resources, RedisURI uri) {
            super(resources, uri);
        }

        Set<Channel> openChannels() {
            return Set.copyOf(channels);
        }

        void closeNewChannels(Set<Channel> preexisting) {
            for (Channel channel : channels) {
                if (!preexisting.contains(channel)) {
                    channel.close();
                }
            }
        }
    }

    private <T> T await(RedisFuture<T> future) {
        try {
            return future.get(TIMEOUT.toMillis(), TimeUnit.MILLISECONDS);
        } catch (TimeoutException e) {
            future.cancel(true);
            dropIfBroken(e);
            throw new RedisCommandTimeoutException(e);
        } catch (InterruptedException e) {
            future.cancel(true);
            Thread.currentThread().interrupt();
            throw new IllegalStateException("redis: command canceled", e);
        } catch (ExecutionException e) {
            Throwable cause = e.getCause() == null ? e : e.getCause();
            dropIfBroken(cause);
            if (cause instanceof RuntimeException runtime) {
                throw runtime;
            }
            throw new IllegalStateException(cause);
        }
    }

    /**
     * A command timeout is not a broken socket. The response can still arrive and has to be read on this connection.
     * Closing it and dialing another leaves the first client in {@code CLIENT LIST} when the peer has not observed the
     * close yet, which a paused proxy does until it thaws. Only a connection exception is replaced.
     */
    private void dropIfBroken(Throwable error) {
        if (!(error instanceof RedisConnectionException)) {
            return;
        }
        lock.lock();
        StatefulRedisConnection<String, String> open = null;
        try {
            if (state == State.OPEN) {
                open = connection;
                connection = null;
                state = State.IDLE;
            }
        } finally {
            lock.unlock();
        }
        if (open != null) {
            open.close();
        }
    }

    private void lockInterruptibly() {
        try {
            lock.lockInterruptibly();
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("redis: interrupted", e);
        }
    }

    /**
     * An address that starts with {@code /} is a unix socket, as go-redis does for {@code Options.Addr}
     * (options.go:469-475). {@link #TIMEOUT} is the same value the TCP URI, the socket connect timeout and the
     * command timeout already use.
     */
    static RedisURI uri(String address) {
        if (address.startsWith("/")) {
            return RedisURI.Builder.socket(address).withTimeout(TIMEOUT).build();
        }
        HostPort hp = HostPort.parse(address);
        return RedisURI.Builder.redis(hp.host(), hp.port()).withTimeout(TIMEOUT).build();
    }

    record HostPort(String host, int port) {
        static HostPort parse(String address) {
            int split = address.lastIndexOf(':');
            if (split < 0) {
                throw new IllegalArgumentException("address " + address + ": missing port in address");
            }
            String host = address.substring(0, split);
            if (host.startsWith("[") && host.endsWith("]")) {
                host = host.substring(1, host.length() - 1);
            }
            if (host.isEmpty()) {
                host = "localhost";
            }
            return new HostPort(host, Integer.parseInt(address.substring(split + 1)));
        }
    }
}
