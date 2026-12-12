package dev.fleetrelay.gateway.redis;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.runtime.Ctx;
import io.lettuce.core.ClientOptions;
import io.lettuce.core.Consumer;
import io.lettuce.core.RedisClient;
import io.lettuce.core.RedisCommandExecutionException;
import io.lettuce.core.RedisCommandTimeoutException;
import io.lettuce.core.RedisNoScriptException;
import io.lettuce.core.RedisURI;
import io.lettuce.core.ScriptOutputType;
import io.lettuce.core.SetArgs;
import io.lettuce.core.XAddArgs;
import io.lettuce.core.XAutoClaimArgs;
import io.lettuce.core.XGroupCreateArgs;
import io.lettuce.core.XReadArgs;
import io.lettuce.core.api.StatefulRedisConnection;
import io.lettuce.core.api.sync.RedisCommands;
import io.lettuce.core.models.stream.ClaimedMessages;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.locks.ReentrantLock;

/**
 * Two clients and three connections. The consumer connection is the only one that blocks in {@code XREADGROUP}.
 * {@code MULTI}/{@code EXEC} uses the transactions connection under {@link #txLock}. No command retry.
 */
public final class GatewayRedis implements AutoCloseable {

    /**
     * When true, the consumer connection is the shared connection. Default false. Not an environment variable.
     * The G4 negative control sets this before {@link #start(String)}.
     */
    static volatile boolean useSharedForConsumer;

    /** The next presence {@code SET} throws instead of reaching Redis. Cleared when it fires. */
    public static volatile boolean rejectNextPresenceSet;

    /** The next {@link #ackDelivery} fails after {@code MULTI} and reopens the transactions connection. */
    public static volatile boolean failNextExec;

    /** Runs once at the start of the next alive-key refresh, then cleared. */
    public static volatile Runnable refreshFault;

    private final ReentrantLock txLock = new ReentrantLock();

    private RedisClient sharedClient;
    private RedisClient consumerClient;
    private StatefulRedisConnection<String, String> shared;
    private StatefulRedisConnection<String, String> consumer;
    private StatefulRedisConnection<String, String> transactions;
    private boolean consumerIsShared;

    public void start(String address) {
        RedisURI sharedUri = uri(address, Duration.ofSeconds(3));
        RedisURI consumerUri = uri(address, Duration.ofSeconds(5));
        ClientOptions options = ClientOptions.builder()
                .autoReconnect(true)
                .pingBeforeActivateConnection(true)
                .disconnectedBehavior(ClientOptions.DisconnectedBehavior.REJECT_COMMANDS)
                .replayFilter(command -> false)
                .build();
        sharedClient = RedisClient.create(sharedUri);
        sharedClient.setOptions(options);
        consumerClient = RedisClient.create(consumerUri);
        consumerClient.setOptions(options);
        shared = sharedClient.connect();
        consumerIsShared = useSharedForConsumer;
        consumer = consumerIsShared ? shared : consumerClient.connect();
        transactions = sharedClient.connect();
    }

    public void claimAlive(String gatewayId, String instance) {
        String key = RedisKeys.gatewayAlive(gatewayId);
        String reply = shared.sync().set(key, instance, SetArgs.Builder.ex(3).nx());
        if (!"OK".equals(reply)) {
            throw new IllegalStateException("gateway id \"" + gatewayId + "\" is already active");
        }
    }

    /**
     * {@code rdb.Ping(r.Context())} for {@code /readyz} (main.go:483). The PING goes on the shared connection, as
     * Go's goes on an idle pooled connection, so a probe opens no connection. It ends within the shared URI's
     * command timeout, the bound this PING had before, as Go's ends within the client's read timeout. Cancelling
     * {@code ctx} stops the wait at once and returns false; the PING itself finishes or times out on the
     * connection, which stays open.
     */
    public boolean ping(Ctx ctx) {
        StatefulRedisConnection<String, String> connection = shared;
        if (connection == null || ctx.err() != null) {
            return false;
        }
        CompletableFuture<String> reply;
        try {
            reply = connection.async().ping().toCompletableFuture();
        } catch (RuntimeException e) {
            return false;
        }
        CompletableFuture<Void> gone = new CompletableFuture<>();
        ctx.addListener(() -> gone.complete(null));
        try {
            CompletableFuture.anyOf(reply, gone).join();
        } catch (RuntimeException e) {
            return false;
        }
        if (!reply.isDone() || reply.isCompletedExceptionally()) {
            return false;
        }
        return "PONG".equalsIgnoreCase(reply.join());
    }

    public long sharedClientId() {
        return shared.sync().clientId();
    }

    public void setPresence(String key, String value) {
        if (rejectNextPresenceSet) {
            rejectNextPresenceSet = false;
            throw new RedisCommandExecutionException("rejected SET");
        }
        shared.sync().set(key, value, SetArgs.Builder.ex(20));
    }

    public long refresh(String key, String current, String ttlMillis) {
        return eval(shared.sync(), PresenceScripts.REFRESH, key, current, ttlMillis);
    }

    public long refreshAlive(String key, String instance) {
        Runnable fault = refreshFault;
        if (fault != null) {
            refreshFault = null;
            fault.run();
        }
        return refresh(key, instance, "3000");
    }

    public void deleteIfMatch(String key, String current) {
        try {
            eval(shared.sync(), PresenceScripts.DELETE, key, current);
        } catch (RuntimeException ignored) {
            // Go ignores the deferred script error.
        }
    }

    public void xadd(String stream, Map<String, String> body) {
        try {
            shared.sync().xadd(stream, XAddArgs.Builder.maxlen(10000).approximateTrimming(), body);
        } catch (RuntimeException ignored) {
            // Telemetry and alert writes are best effort.
        }
    }

    public void createGroup(String stream) {
        consumer.sync().xgroupCreate(
                XReadArgs.StreamOffset.from(stream, "0"),
                RedisKeys.DELIVERY_GROUP,
                XGroupCreateArgs.Builder.mkstream());
    }

    public List<io.lettuce.core.StreamMessage<String, String>> readGroup(String stream, String consumerName) {
        List<io.lettuce.core.StreamMessage<String, String>> rows = consumer.sync().xreadgroup(
                Consumer.from(RedisKeys.DELIVERY_GROUP, consumerName),
                XReadArgs.Builder.block(Duration.ofMillis(2000)).count(32),
                XReadArgs.StreamOffset.lastConsumed(stream));
        return rows == null ? List.of() : rows;
    }

    public boolean isTimeout(Throwable error) {
        for (Throwable current = error; current != null; current = current.getCause()) {
            if (current instanceof RedisCommandTimeoutException) {
                return true;
            }
            String message = current.getMessage();
            if (message != null && message.toLowerCase().contains("timed out")) {
                return true;
            }
        }
        return false;
    }

    public List<io.lettuce.core.StreamMessage<String, String>> autoClaim(String stream, String consumerName) {
        return autoClaim(consumer.sync(), stream, consumerName);
    }

    /**
     * {@link #autoClaim} on the shared connection, so it does not wait for a blocked {@code XREADGROUP} on the
     * consumer connection. {@code XAUTOCLAIM} does not block.
     */
    public List<io.lettuce.core.StreamMessage<String, String>> scheduledClaim(String stream, String consumerName) {
        return autoClaim(shared.sync(), stream, consumerName);
    }

    private static List<io.lettuce.core.StreamMessage<String, String>> autoClaim(
            RedisCommands<String, String> commands, String stream, String consumerName) {
        ClaimedMessages<String, String> claimed = commands.xautoclaim(
                stream,
                XAutoClaimArgs.Builder.xautoclaim(
                                Consumer.from(RedisKeys.DELIVERY_GROUP, consumerName),
                                Duration.ofMillis(3000),
                                "0-0")
                        .count(32));
        if (claimed == null || claimed.getMessages() == null) {
            return List.of();
        }
        return claimed.getMessages();
    }

    public void ackDelivery(String stream, String messageId) {
        txLock.lock();
        try {
            RedisCommands<String, String> commands = transactionCommands();
            boolean multi = false;
            try {
                commands.multi();
                multi = true;
                if (failNextExec) {
                    failNextExec = false;
                    throw new RedisCommandExecutionException("EXEC failed");
                }
                commands.xack(stream, RedisKeys.DELIVERY_GROUP, messageId);
                commands.xdel(stream, messageId);
                commands.exec();
            } catch (RuntimeException failure) {
                if (multi) {
                    try {
                        commands.discard();
                    } catch (RuntimeException ignored) {
                        // A failed DISCARD still reopens the connection.
                    }
                }
                try {
                    reopenTransactions();
                } catch (RuntimeException reconnect) {
                    failure.addSuppressed(reconnect);
                }
                throw failure;
            }
        } finally {
            txLock.unlock();
        }
    }

    private RedisCommands<String, String> transactionCommands() {
        if (transactions == null || !transactions.isOpen()) {
            reopenTransactions();
        }
        return transactions.sync();
    }

    private void reopenTransactions() {
        StatefulRedisConnection<String, String> previous = transactions;
        if (previous != null) {
            try {
                previous.close();
            } catch (RuntimeException ignored) {
                // Closing a broken connection still continues to the new one.
            }
        }
        // Assign only after connect returns. A failed handshake leaves the closed connection in place,
        // and the next ack tries connect again instead of calling sync on null.
        StatefulRedisConnection<String, String> next = sharedClient.connect();
        transactions = next;
    }

    private static long eval(RedisCommands<String, String> commands, String script, String key, String... args) {
        String[] keys = new String[] {key};
        String digest = PresenceScripts.sha1Hex(script);
        Object result;
        try {
            result = commands.evalsha(digest, ScriptOutputType.INTEGER, keys, args);
        } catch (RedisNoScriptException missing) {
            result = commands.eval(script, ScriptOutputType.INTEGER, keys, args);
        } catch (RedisCommandExecutionException execution) {
            String message = execution.getMessage();
            if (message != null && message.contains("NOSCRIPT")) {
                result = commands.eval(script, ScriptOutputType.INTEGER, keys, args);
            } else {
                throw execution;
            }
        }
        if (result instanceof Number number) {
            return number.longValue();
        }
        throw new RedisCommandExecutionException("script result " + result);
    }

    /**
     * An address that starts with {@code /} is a unix socket, as go-redis does for {@code Options.Addr}
     * (options.go:469-475). The timeout is the one the caller already uses for TCP.
     */
    static RedisURI uri(String address, Duration timeout) {
        if (address.startsWith("/")) {
            return RedisURI.Builder.socket(address).withTimeout(timeout).build();
        }
        int colon = address.lastIndexOf(':');
        if (colon <= 0 || colon == address.length() - 1) {
            throw new IllegalArgumentException("redis address must be host:port, got " + address);
        }
        String host = address.substring(0, colon);
        int port = Integer.parseInt(address.substring(colon + 1));
        return RedisURI.builder().withHost(host).withPort(port).withTimeout(timeout).build();
    }

    @Override
    public void close() {
        closeQuiet(transactions);
        if (!consumerIsShared) {
            closeQuiet(consumer);
        }
        closeQuiet(shared);
        if (consumerClient != null) {
            consumerClient.shutdown();
        }
        if (sharedClient != null) {
            sharedClient.shutdown();
        }
    }

    private static void closeQuiet(StatefulRedisConnection<String, String> connection) {
        if (connection != null) {
            try {
                connection.close();
            } catch (RuntimeException ignored) {
                // Shutdown continues.
            }
        }
    }
}
