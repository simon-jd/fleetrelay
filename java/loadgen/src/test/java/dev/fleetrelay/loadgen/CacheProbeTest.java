package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;

/** The probe without a stack: its flags, what one window records, and how a console frame becomes a result. */
class CacheProbeTest {

    private static final Instant T0 = Instant.parse("2026-01-01T00:00:00Z");

    private static List<String> flags() {
        return new ArrayList<>(List.of("--gateways", "g:1", "--control-api", "http://c:2/", "--database-url", "jdbc:x",
                "--operator-token", "t", "--devices", "4", "--ids", "10", "--rate", "5", "--warmup", "2", "--steady",
                "3", "--run", "r1", "--output", "out"));
    }

    private static CacheProbe.Options parse(List<String> flags, String... more) {
        List<String> all = new ArrayList<>(flags);
        all.addAll(List.of(more));
        return CacheProbe.Options.parse(all.toArray(String[]::new));
    }

    @Test
    void flagsDescribeOneRun() {
        CacheProbe.Options options = parse(flags(), "--observers", "4", "--observer-rate", "0.5", "--consoles", "a:1,b:2",
                "--adapter-delay-ms", "1000");
        assertThat(options.ids()).isEqualTo(10);
        assertThat(options.rate()).isEqualTo(5);
        assertThat(options.controlApi()).isEqualTo("http://c:2");
        assertThat(options.consoles()).containsExactly("a:1", "b:2");
        assertThat(options.observers()).isEqualTo(4);
        assertThat(options.adapterDelayMs()).isEqualTo(1000);
        assertThat(parse(flags()).observers()).isZero();
    }

    @Test
    void aRunThatCannotMeasureIsRefused() {
        // 2 s at 5 reads per second are 10 reads: 11 commands would not all be read once before the steady window.
        List<String> eleven = flags();
        eleven.set(eleven.indexOf("--ids") + 1, "11");
        assertThatThrownBy(() -> parse(eleven)).hasMessageContaining("warm-up");
        assertThatThrownBy(() -> parse(flags(), "--observers", "5", "--observer-rate", "1", "--consoles", "a:1"))
                .hasMessageContaining("--observers");
        assertThatThrownBy(() -> parse(flags(), "--observers", "2", "--consoles", "a:1"))
                .hasMessageContaining("--observer-rate");
        assertThatThrownBy(() -> parse(flags(), "--observers", "2", "--observer-rate", "1"))
                .hasMessageContaining("--consoles");
        assertThatThrownBy(() -> parse(flags(), "--rates", "1")).hasMessageContaining("--rates");
        assertThatThrownBy(() -> parse(flags(), "--rate", "6")).hasMessageContaining("--rate");
        List<String> noIds = flags();
        noIds.subList(noIds.indexOf("--ids"), noIds.indexOf("--ids") + 2).clear();
        assertThatThrownBy(() -> parse(noIds)).hasMessageContaining("--ids");
    }

    @Test
    void latencyCountsFromTheIntendedTimeAndFailuresAreCountedByKind() {
        var window = new CacheProbe.Window("steady", 2);
        window.start(T0);
        // Due at 1.0 s, sent 30 ms late, answered 5 ms after that: 35 ms, in second 2 + 1 of the log.
        window.read(T0.plusMillis(1_000), T0.plusMillis(1_030), T0.plusMillis(1_035),
                new ControlClient.Read(true, 200, "SUCCEEDED"));
        window.read(T0.plusMillis(1_200), T0.plusMillis(1_200), T0.plusMillis(1_201),
                new ControlClient.Read(false, 503, null));
        window.read(T0.plusMillis(1_400), T0.plusMillis(1_400), T0.plusMillis(1_401),
                new ControlClient.Read(false, -1, null));
        window.read(T0.plusMillis(1_600), T0.plusMillis(1_600), T0.plusMillis(1_601),
                new ControlClient.Read(true, 200, "DISPATCHED"));
        assertThat(window.reads.seconds()).containsOnlyKeys(3L);
        assertThat(window.reads.seconds().get(3L).getTotalCount()).isEqualTo(1);
        assertThat(window.reads.seconds().get(3L).getMaxValue()).isBetween(35_000L, 35_050L);
        assertThat(window.lag.seconds().get(3L).getTotalCount()).isEqualTo(4);
        assertThat(window.lag.seconds().get(3L).getMaxValue()).isBetween(30_000L, 30_050L);
        var counts = window.json().get("reads");
        assertThat(counts.get("attempted").asLong()).isEqualTo(4);
        assertThat(counts.get("succeeded").asLong()).isEqualTo(1);
        assertThat(counts.get("errors").toString())
                .isEqualTo("{\"read_http_503\":1,\"read_http_io\":1,\"read_status_DISPATCHED\":1}");
    }

    @Test
    void aConsoleRequestEndsWithItsTerminalFrame() {
        var window = new CacheProbe.Window("warmup", 0);
        window.start(T0);
        var requests = new CacheProbe.Requests();
        requests.due("k1", window, T0.plusMillis(100), T0.plusMillis(101));
        requests.due("k2", window, T0.plusMillis(200), T0.plusMillis(200));
        requests.status("k1", "ACCEPTED", T0.plusMillis(120));
        requests.status("k1", "DISPATCHED", T0.plusMillis(400));
        assertThat(requests.open()).isEqualTo(2);
        requests.status("k1", "SUCCEEDED", T0.plusMillis(700));
        assertThat(requests.open()).isEqualTo(1);
        requests.abandon();
        assertThat(requests.open()).isZero();
        var counts = window.json().get("observers");
        assertThat(counts.get("requested").asLong()).isEqualTo(2);
        assertThat(counts.get("accepted").asLong()).isEqualTo(1);
        assertThat(counts.get("finished").toString()).isEqualTo("{\"SUCCEEDED\":1}");
        assertThat(counts.get("errors").toString()).isEqualTo("{\"unfinished\":1}");
        assertThat(window.terminal.seconds().get(0L).getMaxValue()).isBetween(600_000L, 600_600L);
    }

    @Test
    void aConsoleSocketReportsFramesErrorsAndAbnormalCloses() {
        List<String> seen = new ArrayList<>();
        var observer = new ConsoleObserver("d1", new ConsoleObserver.Events() {
            @Override
            public void status(String key, String status, Instant at) {
                seen.add(key + "=" + status);
            }

            @Override
            public void error(String kind) {
                seen.add(kind);
            }
        });
        AtomicInteger demand = new AtomicInteger();
        var socket = new FakeWebSocket(demand);
        observer.onText(socket, "{\"type\":\"command.status\",\"payload\":{\"idempotency", false);
        observer.onText(socket, "_key\":\"k\",\"status\":\"ACCEPTED\"}}", true);
        observer.onText(socket, "{\"type\":\"error\",\"payload\":{\"message\":\"device offline\"}}", true);
        observer.onText(socket, "{\"type\":\"snapshot\",\"payload\":{}}", true);
        observer.onText(socket, "not json", true);
        observer.onClose(socket, 1013, "resume required");
        assertThat(seen).containsExactly("k=ACCEPTED", "console_error", "bad_frame", "close_1013");
        assertThat(demand).hasValue(5);
    }

    /** Only counts the frames asked for. */
    private record FakeWebSocket(AtomicInteger demand) implements java.net.http.WebSocket {
        @Override
        public java.util.concurrent.CompletableFuture<java.net.http.WebSocket> sendText(CharSequence data, boolean last) {
            throw new UnsupportedOperationException();
        }

        @Override
        public java.util.concurrent.CompletableFuture<java.net.http.WebSocket> sendBinary(java.nio.ByteBuffer data,
                boolean last) {
            throw new UnsupportedOperationException();
        }

        @Override
        public java.util.concurrent.CompletableFuture<java.net.http.WebSocket> sendPing(java.nio.ByteBuffer message) {
            throw new UnsupportedOperationException();
        }

        @Override
        public java.util.concurrent.CompletableFuture<java.net.http.WebSocket> sendPong(java.nio.ByteBuffer message) {
            throw new UnsupportedOperationException();
        }

        @Override
        public java.util.concurrent.CompletableFuture<java.net.http.WebSocket> sendClose(int code, String reason) {
            throw new UnsupportedOperationException();
        }

        @Override
        public void request(long n) {
            demand.addAndGet((int) n);
        }

        @Override
        public String getSubprotocol() {
            return "";
        }

        @Override
        public boolean isOutputClosed() {
            return false;
        }

        @Override
        public boolean isInputClosed() {
            return false;
        }

        @Override
        public void abort() {}
    }
}
