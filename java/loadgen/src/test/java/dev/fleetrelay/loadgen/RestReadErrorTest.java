package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.Instant;
import java.util.Locale;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentMap;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import org.HdrHistogram.Histogram;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

/**
 * REST throughput with {@code --rest-read}: a read-back that does not return 2xx with a status is an error by kind in
 * the window of the cycle's start, never a success and never a latency sample (P4-17 S4, P4-3 I3). Runs against a
 * fake control-api on a loopback socket.
 */
class RestReadErrorTest {

    private static final int CYCLES = 4;

    private FakeControlApi api;

    @BeforeEach
    void start() throws IOException {
        api = new FakeControlApi();
    }

    @AfterEach
    void stop() throws IOException {
        api.close();
    }

    @Test
    void readAnswered500IsCountedNotASuccess() {
        api.get = Answer.STATUS_500;
        Outcome outcome = run(true);
        assertThat(outcome.successes).isZero();
        assertThat(outcome.recorder.errors()).containsExactly(java.util.Map.entry("read_http_500", (long) CYCLES));
        assertThat(outcome.recorder.steadyCounts().errors()).containsEntry("read_http_500", (long) CYCLES);
        assertThat(outcome.samples()).isZero();
        assertThat(api.posts.get()).isEqualTo(CYCLES);
        assertThat(api.gets.get()).isEqualTo(CYCLES);
    }

    @Test
    void errorStatusWithAStatusInTheBodyIsStillAFailedRead() {
        api.get = Answer.STATUS_503_WITH_STATUS;
        Outcome outcome = run(true);
        assertThat(outcome.successes).isZero();
        assertThat(outcome.recorder.errors()).containsExactly(java.util.Map.entry("read_http_503", (long) CYCLES));
        assertThat(outcome.samples()).isZero();
    }

    @Test
    void readWithDroppedConnectionIsAnIoError() {
        api.get = Answer.DROP;
        Outcome outcome = run(true);
        assertThat(outcome.successes).isZero();
        assertThat(outcome.recorder.errors()).containsExactly(java.util.Map.entry("read_http_io", (long) CYCLES));
        assertThat(outcome.samples()).isZero();
        assertThat(api.gets.get()).isGreaterThanOrEqualTo(CYCLES);
    }

    @Test
    void readWithoutAStatusIsABadBody() {
        api.get = Answer.NO_STATUS;
        Outcome empty = run(true);
        assertThat(empty.successes).isZero();
        assertThat(empty.recorder.errors()).containsExactly(java.util.Map.entry("read_bad_body", (long) CYCLES));
        assertThat(empty.samples()).isZero();

        api.get = Answer.NOT_JSON;
        Outcome garbled = run(true);
        assertThat(garbled.successes).isZero();
        assertThat(garbled.recorder.errors()).containsExactly(java.util.Map.entry("read_bad_body", (long) CYCLES));
        assertThat(garbled.samples()).isZero();
    }

    @Test
    void successfulReadIsOneSuccessAndOneSample() {
        api.get = Answer.OK;
        Outcome outcome = run(true);
        assertThat(outcome.successes).isEqualTo(CYCLES);
        assertThat(outcome.recorder.errors()).isEmpty();
        assertThat(outcome.samples()).isEqualTo(CYCLES);
        assertThat(api.gets.get()).isEqualTo(CYCLES);
    }

    @Test
    void withoutRestReadNothingIsReadAndTheSubmitCounts() {
        api.get = Answer.STATUS_500;
        Outcome outcome = run(false);
        assertThat(outcome.successes).isEqualTo(CYCLES);
        assertThat(outcome.recorder.errors()).isEmpty();
        assertThat(outcome.samples()).isEqualTo(CYCLES);
        assertThat(api.gets.get()).isZero();
    }

    @Test
    void failedSubmitIsNotReadAndKeepsItsKind() {
        api.post = Answer.STATUS_500;
        Outcome outcome = run(true);
        assertThat(outcome.successes).isZero();
        assertThat(outcome.recorder.errors()).containsExactly(java.util.Map.entry("http_500", (long) CYCLES));
        assertThat(outcome.samples()).isZero();
        assertThat(api.gets.get()).isZero();
    }

    @Test
    void errorKindNames() {
        assertThat(Loadgen.restErrorKind(false, -1)).isEqualTo("http_io");
        assertThat(Loadgen.restErrorKind(false, 201)).isEqualTo("http_bad_body");
        assertThat(Loadgen.restErrorKind(false, 503)).isEqualTo("http_503");
        assertThat(Loadgen.restErrorKind(true, -1)).isEqualTo("read_http_io");
        assertThat(Loadgen.restErrorKind(true, 200)).isEqualTo("read_bad_body");
        assertThat(Loadgen.restErrorKind(true, 404)).isEqualTo("read_http_404");
    }

    @Test
    void readCommandReportsTheHttpStatus() {
        ControlClient control = client();
        api.get = Answer.OK;
        assertThat(control.readCommand("c-1")).isEqualTo(new ControlClient.Read(true, 200, "PENDING"));
        api.get = Answer.STATUS_500;
        assertThat(control.readCommand("c-1")).isEqualTo(new ControlClient.Read(false, 500, null));
        api.get = Answer.STATUS_503_WITH_STATUS;
        assertThat(control.readCommand("c-1")).isEqualTo(new ControlClient.Read(false, 503, null));
        api.get = Answer.NO_STATUS;
        assertThat(control.readCommand("c-1")).isEqualTo(new ControlClient.Read(false, 200, null));
        api.get = Answer.DROP;
        assertThat(control.readCommand("c-1")).isEqualTo(new ControlClient.Read(false, -1, null));
    }

    private Outcome run(boolean read) {
        ControlClient control = client();
        Instant origin = Instant.now();
        LatencyRecorder recorder = new LatencyRecorder(origin, Duration.ZERO);
        AtomicLong successes = new AtomicLong();
        ConcurrentMap<Long, Histogram> bySecond = new ConcurrentHashMap<>();
        for (int i = 0; i < CYCLES; i++) {
            Loadgen.restCycle(control, read, "dev-" + i, "lease-" + i, origin, recorder, successes, bySecond);
        }
        return new Outcome(successes.get(), recorder, bySecond);
    }

    private ControlClient client() {
        return new ControlClient("http://127.0.0.1:" + api.port(), "token", Duration.ofSeconds(5));
    }

    private record Outcome(long successes, LatencyRecorder recorder, ConcurrentMap<Long, Histogram> bySecond) {
        long samples() {
            return bySecond.values().stream().mapToLong(Histogram::getTotalCount).sum();
        }
    }

    private enum Answer { OK, STATUS_500, STATUS_503_WITH_STATUS, DROP, NO_STATUS, NOT_JSON }

    /** HTTP/1.1, one request per connection ({@code Connection: close}). */
    private static final class FakeControlApi implements AutoCloseable {
        final ServerSocket socket = new ServerSocket(0, 50, InetAddress.getLoopbackAddress());
        final AtomicInteger posts = new AtomicInteger();
        final AtomicInteger gets = new AtomicInteger();
        volatile Answer post = Answer.OK;
        volatile Answer get = Answer.OK;
        private final Thread acceptor;

        FakeControlApi() throws IOException {
            acceptor = Thread.ofVirtual().name("fake-control-api").start(this::accept);
        }

        int port() {
            return socket.getLocalPort();
        }

        private void accept() {
            while (!socket.isClosed()) {
                try {
                    Socket connection = socket.accept();
                    Thread.ofVirtual().start(() -> serve(connection));
                } catch (IOException e) {
                    return;
                }
            }
        }

        private void serve(Socket connection) {
            try (connection) {
                InputStream in = new BufferedInputStream(connection.getInputStream());
                String requestLine = line(in);
                if (requestLine == null) {
                    return;
                }
                int length = 0;
                for (String header = line(in); header != null && !header.isEmpty(); header = line(in)) {
                    String lower = header.toLowerCase(Locale.ROOT);
                    if (lower.startsWith("content-length:")) {
                        length = Integer.parseInt(lower.substring("content-length:".length()).trim());
                    }
                }
                in.readNBytes(length);
                boolean isPost = requestLine.startsWith("POST ");
                Answer answer;
                String okBody;
                if (isPost) {
                    int n = posts.incrementAndGet();
                    answer = post;
                    okBody = "{\"command_id\":\"c-" + n + "\",\"status\":\"PENDING\"}";
                } else {
                    gets.incrementAndGet();
                    answer = get;
                    okBody = "{\"command_id\":\"c-1\",\"status\":\"PENDING\"}";
                }
                OutputStream out = connection.getOutputStream();
                switch (answer) {
                    case OK -> respond(out, isPost ? 201 : 200, okBody);
                    case STATUS_500 -> respond(out, 500, "{\"error\":\"internal\"}");
                    case STATUS_503_WITH_STATUS -> respond(out, 503, okBody);
                    case NO_STATUS -> respond(out, 200, "{}");
                    case NOT_JSON -> respond(out, 200, "not json");
                    case DROP -> {
                        // close without a response
                    }
                }
            } catch (IOException e) {
                // the client went away
            }
        }

        private static void respond(OutputStream out, int status, String body) throws IOException {
            byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
            String head = "HTTP/1.1 " + status + " X\r\nContent-Type: application/json\r\nContent-Length: "
                    + bytes.length + "\r\nConnection: close\r\n\r\n";
            out.write(head.getBytes(StandardCharsets.US_ASCII));
            out.write(bytes);
            out.flush();
        }

        private static String line(InputStream in) throws IOException {
            ByteArrayOutputStream buffer = new ByteArrayOutputStream();
            int b;
            while ((b = in.read()) != -1) {
                if (b == '\n') {
                    String text = buffer.toString(StandardCharsets.US_ASCII);
                    return text.endsWith("\r") ? text.substring(0, text.length() - 1) : text;
                }
                buffer.write(b);
            }
            return buffer.size() == 0 ? null : buffer.toString(StandardCharsets.US_ASCII);
        }

        @Override
        public void close() throws IOException {
            socket.close();
            acceptor.interrupt();
        }
    }
}
