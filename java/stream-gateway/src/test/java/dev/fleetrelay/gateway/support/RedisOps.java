package dev.fleetrelay.gateway.support;

import io.lettuce.core.Consumer;
import io.lettuce.core.Limit;
import io.lettuce.core.Range;
import io.lettuce.core.RedisClient;
import io.lettuce.core.StreamMessage;
import io.lettuce.core.XGroupCreateArgs;
import io.lettuce.core.XReadArgs;
import io.lettuce.core.api.StatefulRedisConnection;
import io.lettuce.core.models.stream.PendingMessage;
import java.io.IOException;
import java.io.InputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.List;
import java.util.Map;

/** A fourth Redis connection for assertions. It is not one of the gateway's three connections. */
public final class RedisOps implements AutoCloseable {

    private final RedisClient client;
    private final StatefulRedisConnection<String, String> connection;

    private RedisOps(RedisClient client, StatefulRedisConnection<String, String> connection) {
        this.client = client;
        this.connection = connection;
    }

    public static RedisOps open(String address) {
        int colon = address.lastIndexOf(':');
        String host = address.substring(0, colon);
        int port = Integer.parseInt(address.substring(colon + 1));
        RedisClient client = RedisClient.create(io.lettuce.core.RedisURI.builder()
                .withHost(host).withPort(port).withTimeout(Duration.ofSeconds(3)).build());
        return new RedisOps(client, client.connect());
    }

    public String get(String key) {
        return connection.sync().get(key);
    }

    public long pttl(String key) {
        return connection.sync().pttl(key);
    }

    public void setEx(String key, String value, long seconds) {
        connection.sync().setex(key, seconds, value);
    }

    public String xadd(String stream, Map<String, String> body) {
        return connection.sync().xadd(stream, body);
    }

    /** {@code MULTI}/{@code EXEC} so every entry is visible to one {@code XREADGROUP}. */
    public List<String> xaddAll(String stream, List<Map<String, String>> bodies) {
        var commands = connection.sync();
        commands.multi();
        try {
            for (Map<String, String> body : bodies) {
                commands.xadd(stream, body);
            }
            io.lettuce.core.TransactionResult result = commands.exec();
            if (result == null || result.wasDiscarded()) {
                throw new IllegalStateException("xadd transaction discarded");
            }
            List<String> ids = new java.util.ArrayList<>();
            for (int i = 0; i < result.size(); i++) {
                Object id = result.get(i);
                ids.add(id == null ? null : id.toString());
            }
            return ids;
        } catch (RuntimeException failure) {
            try {
                commands.discard();
            } catch (RuntimeException ignored) {
                // Already executed, or the connection is closed.
            }
            throw failure;
        }
    }

    public List<StreamMessage<String, String>> xrange(String stream) {
        return connection.sync().xrange(stream, Range.unbounded());
    }

    public List<PendingMessage> pending(String stream, String group) {
        return connection.sync().xpending(stream, group, Range.unbounded(), Limit.from(100));
    }

    public void createGroup(String stream, String group) {
        try {
            connection.sync().xgroupCreate(XReadArgs.StreamOffset.from(stream, "0"), group, XGroupCreateArgs.Builder.mkstream());
        } catch (RuntimeException failure) {
            String message = failure.getMessage() == null ? "" : failure.getMessage();
            if (!message.contains("BUSYGROUP")) {
                throw failure;
            }
        }
    }

    public String clientList() {
        return connection.sync().clientList();
    }

    public void del(String key) {
        connection.sync().del(key);
    }

    /** Reads MONITOR lines until {@code stop} or the process closes the socket. */
    public static Thread monitor(String address, java.util.function.Consumer<String> lines, java.util.concurrent.atomic.AtomicBoolean stop)
            throws IOException {
        int colon = address.lastIndexOf(':');
        Socket socket = new Socket();
        socket.connect(new InetSocketAddress(address.substring(0, colon), Integer.parseInt(address.substring(colon + 1))), 2000);
        socket.setSoTimeout(200);
        OutputQuiet(socket, "*1\r\n$7\r\nMONITOR\r\n");
        Thread thread = Thread.ofVirtual().start(() -> {
            try (socket) {
                InputStream in = socket.getInputStream();
                StringBuilder line = new StringBuilder();
                while (!stop.get()) {
                    int b;
                    try {
                        b = in.read();
                    } catch (java.net.SocketTimeoutException waited) {
                        continue;
                    }
                    if (b < 0) {
                        return;
                    }
                    if (b == '\n') {
                        lines.accept(line.toString());
                        line.setLength(0);
                    } else if (b != '\r') {
                        line.append((char) b);
                    }
                }
            } catch (IOException ignored) {
                // The assertion window ended.
            }
        });
        return thread;
    }

    private static void OutputQuiet(Socket socket, String command) throws IOException {
        socket.getOutputStream().write(command.getBytes(StandardCharsets.US_ASCII));
        socket.getOutputStream().flush();
    }

    public static boolean blockedXread(String clientList, long sharedId) {
        for (String line : clientList.split("\n")) {
            if (!line.contains("cmd=xreadgroup")) {
                continue;
            }
            boolean blocked = false;
            long id = -1;
            for (String field : line.split(" ")) {
                if (field.startsWith("flags=") && field.contains("b")) {
                    blocked = true;
                }
                if (field.startsWith("id=")) {
                    id = Long.parseLong(field.substring(3));
                }
            }
            if (blocked && id != sharedId) {
                return true;
            }
        }
        return false;
    }

    @Override
    public void close() {
        connection.close();
        client.shutdown();
    }
}
