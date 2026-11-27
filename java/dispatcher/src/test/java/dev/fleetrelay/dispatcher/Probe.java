package dev.fleetrelay.dispatcher;

import io.lettuce.core.ClientOptions;
import io.lettuce.core.Range;
import io.lettuce.core.RedisClient;
import io.lettuce.core.RedisURI;
import io.lettuce.core.StreamMessage;
import io.lettuce.core.api.StatefulRedisConnection;
import io.lettuce.core.api.sync.RedisCommands;
import io.lettuce.core.codec.StringCodec;
import io.lettuce.core.output.ValueListOutput;
import io.lettuce.core.protocol.CommandType;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * A test Redis connection named {@code p24-probe}. Counts and stream reads go through it. Dispatcher connections are
 * every other CLIENT LIST row.
 */
final class Probe implements AutoCloseable {

    static final String NAME = "p24-probe";

    private final String address;
    private RedisClient client;
    private StatefulRedisConnection<String, String> connection;

    Probe(String address) {
        this.address = address;
        connect();
    }

    void reconnect() {
        closeClient();
        connect();
    }

    void set(String key, String value) {
        commands().set(key, value);
    }

    void del(String... keys) {
        if (keys.length > 0) {
            commands().del(keys);
        }
    }

    void flushdb() {
        commands().flushdb();
    }

    long xlen(String stream) {
        return commands().xlen(stream);
    }

    void xdel(String stream, String id) {
        commands().xdel(stream, id);
    }

    java.util.List<String> keys(String pattern) {
        return commands().keys(pattern);
    }

    List<StreamMessage<String, String>> xrange(String stream) {
        return commands().xrange(stream, Range.create("-", "+"));
    }

    List<Map<String, String>> fields(String stream) {
        List<Map<String, String>> out = new ArrayList<>();
        for (StreamMessage<String, String> message : xrange(stream)) {
            out.add(message.getBody());
        }
        return out;
    }

    /** Redis TIME in milliseconds. */
    long timeMillis() {
        List<String> parts = commands().dispatch(CommandType.TIME, new ValueListOutput<>(StringCodec.UTF8));
        long seconds = Long.parseLong(parts.get(0));
        long micros = Long.parseLong(parts.get(1));
        return seconds * 1000 + micros / 1000;
    }

    /** Dispatcher connections: CLIENT LIST rows whose name is not this probe. */
    int dispatcherConnections() {
        String list;
        try {
            list = commands().clientList();
        } catch (RuntimeException e) {
            try {
                reconnect();
            } catch (RuntimeException ignored) {
                // Redis is down. A count of 0 is the reading until the next dial.
            }
            return 0;
        }
        int count = 0;
        for (String line : list.split("\n")) {
            if (line.isBlank() || line.contains("name=" + NAME)) {
                continue;
            }
            count++;
        }
        return count;
    }

    static long streamMillis(String id) {
        int dash = id.indexOf('-');
        return Long.parseLong(dash < 0 ? id : id.substring(0, dash));
    }

    private RedisCommands<String, String> commands() {
        if (connection == null || !connection.isOpen()) {
            reconnect();
        }
        return connection.sync();
    }

    private void connect() {
        RedisURI uri = RedisURI.create("redis://" + address);
        uri.setTimeout(Duration.ofSeconds(2));
        client = RedisClient.create(uri);
        client.setOptions(ClientOptions.builder()
                .autoReconnect(false)
                .disconnectedBehavior(ClientOptions.DisconnectedBehavior.REJECT_COMMANDS)
                .build());
        connection = client.connect();
        connection.sync().clientSetname(NAME);
    }

    private void closeClient() {
        if (connection != null) {
            connection.close();
            connection = null;
        }
        if (client != null) {
            client.shutdown();
            client = null;
        }
    }

    @Override
    public void close() {
        closeClient();
    }
}
