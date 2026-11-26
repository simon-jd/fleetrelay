package dev.fleetrelay.relay;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import fleetrelay.v1.Relay;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;

/** Table checks for {@code internal/relay/registry.go}: generation fence, buffer of 16, replaced signal. */
class RegistryTest {

    @Test
    void routeTable() {
        assertRoute("no connection", false, 1, 4, false, 1, NoConnectionException.class, NoConnectionException.MESSAGE);
        assertRoute("matching generation", true, 1, 4, false, 1, null, "OK");
        assertRoute("stale generation", true, 1, 4, false, 2, GenerationException.class, GenerationException.MESSAGE);
        assertRoute("full buffer", true, 1, 1, true, 1, SlowConsumerException.class, SlowConsumerException.MESSAGE);
    }

    @Test
    void registerSignalsThePreviousConnectionOnce() throws InterruptedException {
        Registry registry = new Registry();
        DeviceConnection first = new DeviceConnection(1);
        DeviceConnection second = new DeviceConnection(2);
        assertThat(registry.register("d", first)).isNull();
        assertThat(first.awaitReplaced(1, TimeUnit.MILLISECONDS)).isFalse();
        assertThat(first.replacedSignalCount()).isZero();

        assertThat(registry.register("d", second)).isSameAs(first);
        assertThat(first.awaitReplaced(1, TimeUnit.SECONDS)).isTrue();
        assertThat(first.isReplaced()).isTrue();
        assertThat(first.replacedSignalCount()).isEqualTo(1);
        assertThat(second.isReplaced()).isFalse();

        DeviceConnection third = new DeviceConnection(3);
        assertThat(registry.register("d", third)).isSameAs(second);
        assertThat(first.replacedSignalCount()).isEqualTo(1);
        assertThat(second.replacedSignalCount()).isEqualTo(1);
        assertThat(third.replacedSignalCount()).isZero();
        assertThat(registry.lookup("d")).isSameAs(third);
    }

    @Test
    void removeOfAnOlderGenerationKeepsTheReplacement() {
        Registry registry = new Registry();
        DeviceConnection first = new DeviceConnection(1, 4);
        DeviceConnection second = new DeviceConnection(2, 4);
        registry.register("d", first);
        registry.register("d", second);
        assertThat(registry.remove("d", 1)).isFalse();
        assertThat(registry.lookup("d")).isSameAs(second);

        registry.route("d", 2, routed("ok"));
        assertThatThrownBy(() -> registry.route("d", 1, routed("no")))
                .isInstanceOf(GenerationException.class)
                .hasMessage(GenerationException.MESSAGE);
        assertThat(second.pollCommand().redisMessageId()).isEqualTo("ok");
        assertThat(second.pollCommand()).isNull();
        assertThat(first.commandSize()).isZero();
    }

    @Test
    void removeMatchingGenerationDropsWhateverIsCurrent() {
        Registry registry = new Registry();
        DeviceConnection first = new DeviceConnection(7, 1);
        DeviceConnection second = new DeviceConnection(7, 1);
        registry.register("d", first);
        registry.register("d", second);
        assertThat(first.replacedSignalCount()).isEqualTo(1);
        assertThat(registry.remove("d", 7)).isTrue();
        assertThat(registry.remove("d", 7)).isFalse();
        assertThat(registry.lookup("d")).isNull();
        assertThat(second.replacedSignalCount()).isZero();
        assertThatThrownBy(() -> registry.route("d", 7, routed("x")))
                .isInstanceOf(NoConnectionException.class)
                .hasMessage(NoConnectionException.MESSAGE);
    }

    @Test
    void defaultCommandBufferIs16AndKeepsFifo() {
        Registry registry = new Registry();
        DeviceConnection conn = new DeviceConnection(4);
        registry.register("d", conn);
        for (int i = 0; i < DeviceConnection.COMMAND_BUFFER; i++) {
            registry.route("d", 4, routed("n" + i));
        }
        assertThat(conn.commandSize()).isEqualTo(16);
        assertThatThrownBy(() -> registry.route("d", 4, routed("overflow")))
                .isInstanceOf(SlowConsumerException.class)
                .hasMessage("reliable outbound queue full");
        assertThat(conn.commandSize()).isEqualTo(16);
        assertThat(conn.pollCommand().redisMessageId()).isEqualTo("n0");
        assertThat(conn.pollCommand().redisMessageId()).isEqualTo("n1");
    }

    @Test
    void devicesAreIndependent() {
        Registry registry = new Registry();
        DeviceConnection a = new DeviceConnection(1, 2);
        DeviceConnection b = new DeviceConnection(1, 2);
        registry.register("a", a);
        registry.register("b", b);
        registry.route("a", 1, routed("aa"));
        assertThat(registry.remove("b", 1)).isTrue();
        assertThatThrownBy(() -> registry.route("b", 1, routed("bb")))
                .isInstanceOf(NoConnectionException.class)
                .hasMessage(NoConnectionException.MESSAGE);
        registry.route("a", 1, routed("ab"));
        assertThat(a.pollCommand().redisMessageId()).isEqualTo("aa");
        assertThat(a.pollCommand().redisMessageId()).isEqualTo("ab");
        assertThat(b.commandSize()).isZero();
        assertThat(registry.lookup("a")).isSameAs(a);
        assertThat(registry.lookup("b")).isNull();
    }

    @Test
    void commandCapacityBelowOneIsRejected() {
        assertThatThrownBy(() -> new DeviceConnection(1, 0))
                .isInstanceOf(IllegalArgumentException.class);
    }

    private static void assertRoute(
            String name,
            boolean register,
            long generation,
            int buffer,
            boolean fill,
            long routeGeneration,
            Class<? extends Throwable> error,
            String message) {
        Registry registry = new Registry();
        DeviceConnection conn = null;
        if (register) {
            conn = new DeviceConnection(generation, buffer);
            registry.register("d", conn);
            if (fill) {
                registry.route("d", generation, routed("fill"));
            }
        }
        if (error == null) {
            RoutedCommand cmd = routed("ok");
            registry.route("d", routeGeneration, cmd);
            assertThat(conn).as(name).isNotNull();
            assertThat(conn.pollCommand()).as(name).isSameAs(cmd);
            return;
        }
        assertThatThrownBy(() -> registry.route("d", routeGeneration, routed("x")))
                .as(name)
                .isInstanceOf(error)
                .hasMessage(message);
        if (conn == null) {
            return;
        }
        if (fill) {
            assertThat(conn.pollCommand().redisMessageId()).as(name).isEqualTo("fill");
        }
        assertThat(conn.pollCommand()).as(name).isNull();
    }

    private static RoutedCommand routed(String id) {
        return new RoutedCommand(Relay.Command.newBuilder().setCommandId(id).build(), id);
    }
}
