package dev.fleetrelay.relay;

import static java.nio.charset.StandardCharsets.UTF_8;
import static org.assertj.core.api.Assertions.assertThat;

import fleetrelay.v1.Relay;
import java.io.IOException;
import java.io.InputStream;
import java.util.Map;
import org.junit.jupiter.api.Test;

/**
 * Replays the script in {@code relaygen.go.txt} and requires the same transcript Go wrote to {@code relay.txt}.
 */
class RelayGoldenTest {

    @Test
    void matchesTheGoRelayTranscript() throws Exception {
        assertThat(transcript()).isEqualTo(fixture());
    }

    private static String fixture() throws IOException {
        try (InputStream in = RelayGoldenTest.class.getResourceAsStream("/go-fixtures/relay.txt")) {
            if (in == null) {
                throw new AssertionError("missing go-fixtures/relay.txt");
            }
            return new String(in.readAllBytes(), UTF_8);
        }
    }

    private static String transcript() throws InterruptedException {
        StringBuilder b = new StringBuilder();
        w(b, "SLOW " + SlowConsumerException.MESSAGE);
        w(b, "NONE " + NoConnectionException.MESSAGE);
        w(b, "GEN " + GenerationException.MESSAGE);

        Outbound q = new Outbound(1);
        w(b, "PUSH one " + push(q, "one"));
        w(b, "PUSH two " + push(q, "two"));
        q.putTelemetry("d", "battery", "1".getBytes(UTF_8));
        q.putTelemetry("d", "battery", "2".getBytes(UTF_8));
        w(b, "TSIZE " + q.telemetrySize());
        Map<String, byte[]> drained = q.drainTelemetry();
        w(b, "DRAIN_LEN " + drained.size());
        w(b, "DRAIN_KEY " + drained.containsKey("d\u0000battery"));
        w(b, "DRAIN_VAL " + utf(drained.get("d\u0000battery")));
        w(b, "TSIZE " + q.telemetrySize());
        w(b, "DRAIN2 " + q.drainTelemetry().size());
        w(b, "TAKE " + utf(q.takeReliable()));

        Outbound qCopy = new Outbound(2);
        byte[] raw = "a".getBytes(UTF_8);
        qCopy.pushReliable(raw);
        raw[0] = 'z';
        w(b, "COPY " + utf(qCopy.takeReliable()));
        byte[] tel = "x".getBytes(UTF_8);
        qCopy.putTelemetry("d", "s", tel);
        tel[0] = 'y';
        w(b, "TCOPY " + utf(qCopy.drainTelemetry().get("d\u0000s")));

        Outbound q0 = new Outbound(0);
        w(b, "CAP0 " + push(q0, "a") + " " + push(q0, "b"));
        Outbound qn = new Outbound(-3);
        w(b, "CAPNEG " + push(qn, "n") + " " + push(qn, "m"));

        Outbound q3 = new Outbound(3);
        q3.pushReliable("a".getBytes(UTF_8));
        q3.pushReliable("b".getBytes(UTF_8));
        q3.pushReliable("c".getBytes(UTF_8));
        w(b, "FIFO " + utf(q3.takeReliable()) + utf(q3.takeReliable()) + utf(q3.takeReliable()));

        Registry registry = new Registry();
        w(b, "ROUTE0 " + route(registry, "dev", 1, "m0"));
        DeviceConnection c1 = new DeviceConnection(1, 1);
        DeviceConnection old = registry.register("dev", c1);
        w(b, "REG1 old_nil=" + (old == null) + " replaced=" + c1.isReplaced());
        w(b, "ROUTE1 " + route(registry, "dev", 1, "m1"));
        w(b, "ROUTE1B " + route(registry, "dev", 1, "m2"));
        w(b, "ROUTE_BADGEN " + route(registry, "dev", 9, "m3"));
        RoutedCommand got = c1.pollCommand();
        w(b, "Q1 " + got.redisMessageId() + " " + got.command().getCommandId());
        w(b, "Q1_EXTRA " + extra(c1));

        DeviceConnection c2 = new DeviceConnection(2, 16);
        old = registry.register("dev", c2);
        w(b, "REG2 old_gen=" + old.generation() + " replaced1=" + c1.isReplaced() + " replaced2=" + c2.isReplaced());
        w(b, "ROUTE_OLD " + route(registry, "dev", 1, "m4"));
        w(b, "ROUTE_NEW " + route(registry, "dev", 2, "m5"));
        got = c2.pollCommand();
        w(b, "Q2 " + got.redisMessageId() + " " + got.command().getCommandId());
        registry.remove("dev", 1);
        w(b, "AFTER_REMOVE_OLD " + route(registry, "dev", 2, "m6"));
        got = c2.pollCommand();
        w(b, "Q2B " + got.redisMessageId() + " " + got.command().getCommandId());
        registry.remove("dev", 2);
        w(b, "AFTER_REMOVE " + route(registry, "dev", 2, "m7"));

        DeviceConnection c3 = new DeviceConnection(7, 1);
        DeviceConnection c4 = new DeviceConnection(7, 1);
        registry.register("dev", c3);
        registry.register("dev", c4);
        registry.remove("dev", 7);
        w(b, "SAMEGEN replaced3=" + c3.isReplaced() + " replaced4=" + c4.isReplaced() + " route=" + route(registry, "dev", 7, "m8"));

        DeviceConnection c5 = new DeviceConnection(5);
        registry.register("dev5", c5);
        int oks = 0;
        String lastErr = "";
        for (int i = 0; i < 17; i++) {
            String err = route(registry, "dev5", 5, "b" + i);
            if ("OK".equals(err)) {
                oks++;
            } else if (err.startsWith("ERR ")) {
                lastErr = err.substring(4);
            } else {
                lastErr = err;
            }
        }
        w(b, "BUF16 ok=" + oks + " err=" + lastErr);

        DeviceConnection a = new DeviceConnection(1, 1);
        DeviceConnection bConn = new DeviceConnection(1, 1);
        registry.register("a", a);
        registry.register("b", bConn);
        w(b, "DEV_A " + route(registry, "a", 1, "aa"));
        got = a.pollCommand();
        w(b, "DEV_AQ " + got.redisMessageId());
        registry.remove("b", 1);
        w(b, "DEV_B " + route(registry, "b", 1, "bb"));
        w(b, "DEV_A2 " + route(registry, "a", 1, "ab"));
        got = a.pollCommand();
        w(b, "DEV_AQ2 " + got.redisMessageId());
        return b.toString();
    }

    private static void w(StringBuilder b, String line) {
        b.append(line).append('\n');
    }

    private static String push(Outbound q, String v) {
        try {
            q.pushReliable(v.getBytes(UTF_8));
            return "OK";
        } catch (SlowConsumerException e) {
            return "ERR " + e.getMessage();
        }
    }

    private static String route(Registry registry, String id, long generation, String msg) {
        try {
            registry.route(id, generation, routed(msg));
            return "OK";
        } catch (SlowConsumerException | NoConnectionException | GenerationException e) {
            return "ERR " + e.getMessage();
        }
    }

    private static String extra(DeviceConnection conn) {
        RoutedCommand extra = conn.pollCommand();
        return extra == null ? "none" : extra.redisMessageId();
    }

    private static RoutedCommand routed(String id) {
        return new RoutedCommand(Relay.Command.newBuilder().setCommandId(id).build(), id);
    }

    private static String utf(byte[] v) {
        return new String(v, UTF_8);
    }
}
