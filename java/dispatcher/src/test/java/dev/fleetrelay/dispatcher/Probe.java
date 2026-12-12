package dev.fleetrelay.dispatcher;

import io.lettuce.core.ClientOptions;
import io.lettuce.core.Range;
import io.lettuce.core.RedisClient;
import io.lettuce.core.RedisURI;
import io.lettuce.core.StreamMessage;
import io.lettuce.core.SocketOptions;
import io.lettuce.core.api.StatefulRedisConnection;
import io.lettuce.core.api.sync.RedisCommands;
import io.lettuce.core.codec.StringCodec;
import io.lettuce.core.output.ValueListOutput;
import io.lettuce.core.protocol.CommandType;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.HashSet;
import java.util.Set;
import java.util.concurrent.TimeUnit;
import java.util.Map;

/**
 * A test Redis connection named {@code p24-probe}. Counts and stream reads go through it. Dispatcher connections are
 * every other CLIENT LIST row.
 */
final class Probe implements AutoCloseable {

    static final String NAME = "p24-probe";

    private final RedisClient client;
    private StatefulRedisConnection<String, String> connection;

    Probe(String address) {
        RedisURI uri = RedisURI.create("redis://" + address);
        uri.setTimeout(Duration.ofSeconds(2));
        uri.setClientName(NAME);
        client = RedisClient.create(uri);
        try {
            client.setOptions(ClientOptions.builder()
                    .autoReconnect(false)
                    .socketOptions(SocketOptions.builder().connectTimeout(Duration.ofSeconds(1)).build())
                    .disconnectedBehavior(ClientOptions.DisconnectedBehavior.REJECT_COMMANDS)
                    .build());
            reconnect();
        } catch (RuntimeException | Error e) {
            close();
            throw e;
        }
    }

    void reconnect() {
        if (connection != null) {
            connection.close();
            connection = null;
        }
        connection = client.connect();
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

    List<String> streamKeys() {
        var commands = commands();
        return commands.keys("*").stream().filter(key -> "stream".equals(commands.type(key))).toList();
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

    record Clients(String raw, Set<Long> dispatcherIds) {
        static Clients parse(String raw) {
            Set<Long> all = new HashSet<>();
            Set<Long> dispatcher = new HashSet<>();
            boolean named = false;
            for (String line : raw.lines().toList()) {
                if (line.isEmpty()) {
                    continue;
                }
                Long id = null;
                String name = null;
                for (String field : line.split(" ")) {
                    if (field.startsWith("id=") && id == null) {
                        id = Long.valueOf(field.substring(3));
                    } else if (field.startsWith("name=") && name == null) {
                        name = field.substring(5);
                    } else if (field.startsWith("id=") || field.startsWith("name=")) {
                        throw new IllegalArgumentException("duplicate CLIENT LIST field");
                    }
                }
                if (id == null || id <= 0 || name == null || !all.add(id)) {
                    throw new IllegalArgumentException("invalid CLIENT LIST row");
                }
                if (NAME.equals(name)) {
                    named = true;
                } else {
                    dispatcher.add(id);
                }
            }
            if (!named) {
                throw new IllegalArgumentException("CLIENT LIST omitted named probe");
            }
            return new Clients(raw, Set.copyOf(dispatcher));
        }
    }

    Clients clients() {
        return Clients.parse(commands().clientList());
    }

    int dispatcherConnections() {
        return clients().dispatcherIds().size();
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

    @Override
    public void close() {
        try {
            if (connection != null) {
                connection.close();
            }
        } finally {
            connection = null;
            client.shutdown(0, 2, TimeUnit.SECONDS);
        }
    }
}
