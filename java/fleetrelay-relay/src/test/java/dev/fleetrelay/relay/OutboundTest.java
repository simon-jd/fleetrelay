package dev.fleetrelay.relay;

import static java.nio.charset.StandardCharsets.UTF_8;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.util.Map;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;

/** Port of {@code internal/relay/outbound_test.go}. */
class OutboundTest {

    @Test
    void boundedReliableAndCoalescedTelemetry() {
        Outbound q = new Outbound(1);
        q.pushReliable("one".getBytes(UTF_8));
        assertThatThrownBy(() -> q.pushReliable("two".getBytes(UTF_8)))
                .isInstanceOf(SlowConsumerException.class)
                .hasMessage("reliable outbound queue full");
        q.putTelemetry("d", "battery", "1".getBytes(UTF_8));
        q.putTelemetry("d", "battery", "2".getBytes(UTF_8));
        assertThat(q.telemetrySize()).as("telemetry cache grew").isEqualTo(1);
        assertThat(new String(q.drainTelemetry().get("d\u0000battery"), UTF_8)).isEqualTo("2");
    }

    /** Copies on the way in, capacity floor of 1, FIFO order, and a drain that detaches the map. */
    @Test
    void copiesValuesAndKeepsOrder() throws InterruptedException {
        Outbound q = new Outbound(0);
        byte[] v = "a".getBytes(UTF_8);
        q.pushReliable(v);
        v[0] = 'z';
        assertThatThrownBy(() -> q.pushReliable(v)).isInstanceOf(SlowConsumerException.class);
        assertThat(q.reliableHighWater()).isEqualTo(1);
        assertThat(new String(q.takeReliable(), UTF_8)).isEqualTo("a");
        assertThat(q.pollReliable(1, TimeUnit.MILLISECONDS)).isNull();
        assertThat(q.pollReliable()).isNull();

        Outbound q2 = new Outbound(3);
        q2.pushReliable("1".getBytes(UTF_8));
        q2.pushReliable("2".getBytes(UTF_8));
        assertThat(q2.reliableSize()).isEqualTo(2);
        assertThat(new String(q2.takeReliable(), UTF_8)).isEqualTo("1");
        assertThat(new String(q2.takeReliable(), UTF_8)).isEqualTo("2");

        byte[] t = "x".getBytes(UTF_8);
        q2.putTelemetry("d", "s", t);
        t[0] = 'y';
        Map<String, byte[]> first = q2.drainTelemetry();
        assertThat(new String(first.get("d\u0000s"), UTF_8)).isEqualTo("x");
        assertThat(q2.telemetrySize()).isZero();
        q2.putTelemetry("d", "s", "9".getBytes(UTF_8));
        assertThat(new String(first.get("d\u0000s"), UTF_8)).isEqualTo("x");
        assertThat(new String(q2.drainTelemetry().get("d\u0000s"), UTF_8)).isEqualTo("9");
        assertThat(q2.drainTelemetry()).isEmpty();
    }
}
