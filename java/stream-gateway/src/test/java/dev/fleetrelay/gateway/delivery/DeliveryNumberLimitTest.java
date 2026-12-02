package dev.fleetrelay.gateway.delivery;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.sun.net.httpserver.HttpServer;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.json.GoTime;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.gateway.connect.ControlClient;
import dev.fleetrelay.runtime.Ctx;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import tools.jackson.core.JsonParser;
import tools.jackson.core.ObjectReadContext;
import tools.jackson.core.StreamReadConstraints;
import tools.jackson.core.StreamReadFeature;
import tools.jackson.core.exc.StreamConstraintsException;
import tools.jackson.core.json.JsonFactory;

/**
 * P3-4 invariant I2a, gateway part: the gateway reads every payload control-api accepts with the number intact, up
 * to the {@code RawJson} decode (what the device then receives is P3-5's Struct conversion).
 *
 * <ul>
 *   <li><b>Delivery entry</b>: {@code DeliveryLoop.route} decodes the stream entry's {@code command} field, which
 *       the dispatcher writes as {@code GoJson.write(delivery.command())}, with {@code GoJson.read(raw,
 *       Command.class)}. {@code route} is private and needs a Redis client, so the test makes the same call; a guard
 *       requires that {@code DeliveryLoop.java} still decodes the entry with exactly that call.
 *   <li><b>Command-status reply</b>: {@code ControlClient.getCommand}, the real exchange over a loopback
 *       {@link HttpServer} on {@code 127.0.0.1} port 0 that answers with the bytes control-api writes for the command
 *       ({@code GoJson.write(command) + "\n"}, ControlRouter's {@code write}; its marker step is a no-op for these
 *       marker-free rows). Go's {@code g.do} decodes that reply with {@code json.NewDecoder(resp.Body).Decode}, with
 *       no size cap. Rows: a 10 001-digit number; the longest number that fits a 1 MiB create body; the durable
 *       shape of eight {@code 1e131071} (jsonb renders each as 131 072 digits, Go compacts the reply); a string of
 *       175 000 {@code <} (six bytes each in the reply). The setup asserts that the last three replies are longer
 *       than {@code 1 << 20} bytes, so no row can pass by shrinking.
 * </ul>
 *
 * <p>Negative controls: {@code GoJson.mapper()}'s databind configuration on a test-local parser whose number limit is
 * the old 10 000 digits (design §7.4) refuses the 10 001-digit entry and reply, and the same parser at
 * {@link GoJson#MAX_NUMBER_LENGTH} reads them. The reply rows over 1 MiB fail while {@code ControlClient.getCommand} reads at most
 * 1 MiB of the reply (it did until the gateway's command-status fix); this test is what makes P3-4 depend on it.
 */
class DeliveryNumberLimitTest {

    /** {@code commandBody} of core's {@code encodinggen.go.txt}: the template whose longest fitting number row 2 uses. */
    private static final String BODY_HEAD = "{\"device_id\":\"dev-1\",\"lease_id\":\"lease-1\",\"idempotency_key\":\"key-1\","
            + "\"command_type\":\"PAUSE_TASK\",\"payload\":{\"n\":";
    private static final String BODY_TAIL = "}}";
    private static final String ID = "3f8a2c1e-0b7d-4e6a-9c5f-1d2e3f4a5b6c";

    private HttpServer server;
    private final Map<String, byte[]> replies = new LinkedHashMap<>();

    @BeforeEach
    void startServer() throws IOException {
        server = HttpServer.create(new InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0);
        server.createContext("/v1/commands/", exchange -> {
            byte[] reply = replies.get(exchange.getRequestURI().getPath());
            int status = reply == null ? 404 : 200;
            if (reply == null) {
                reply = "{\"error\":\"not found\"}\n".getBytes(StandardCharsets.UTF_8);
            }
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            exchange.sendResponseHeaders(status, reply.length);
            try (OutputStream out = exchange.getResponseBody()) {
                out.write(reply);
            }
        });
        server.start();
    }

    @AfterEach
    void stopServer() {
        if (server != null) {
            server.stop(0);
        }
    }

    static String digits(int n) {
        byte[] b = new byte[n];
        for (int i = 0; i < n; i++) {
            b[i] = (byte) ('1' + i % 9);
        }
        return new String(b, StandardCharsets.US_ASCII);
    }

    static Command command(String id, String payload) {
        Instant at = Instant.parse("2026-01-01T00:00:00Z");
        return new Command(id, "key-1", "dev-operator", "dev-1", 1, "lease-1", 1, "PAUSE_TASK", payload,
                DeliveryPolicy.REQUIRE_ONLINE, GoTime.utc(at.plusSeconds(60)), CommandStatus.SUCCEEDED, "",
                GoTime.utc(at), GoTime.utc(at));
    }

    /** The longest payload number that fits a 1 MiB create body of the core template: 1 048 444 digits. */
    static int longestFittingDigits() {
        return (1 << 20) - BODY_HEAD.length() - BODY_TAIL.length();
    }

    private static Map<String, String> rows() {
        Map<String, String> rows = new LinkedHashMap<>();
        rows.put("int-10001", "{\"n\":" + digits(10_001) + "}");
        rows.put("fit-1MiB", "{\"n\":" + digits(longestFittingDigits()) + "}");
        StringBuilder eight = new StringBuilder("{");
        for (char k = 'a'; k <= 'h'; k++) {
            eight.append(k == 'a' ? "" : ",").append('"').append(k).append("\":1").append("0".repeat(131_071));
        }
        rows.put("jsonb-eight-131072", eight.append('}').toString());
        rows.put("html-175000", "{\"s\":\"" + "<".repeat(175_000) + "\"}");
        return rows;
    }

    @Test
    void deliveryEntryKeepsEveryNumber() throws IOException {
        for (int n : new int[] {10_001, 131_072, 1_000_000, longestFittingDigits()}) {
            String payload = "{\"n\":" + digits(n) + "}";
            String entry = GoJson.write(command(ID, payload));
            Command read = GoJson.read(entry, Command.class);
            assertThat(read.payload()).as("%d digits", n).isEqualTo(payload);
            assertThat(read).isEqualTo(command(ID, payload));
        }
        String source = Files.readString(Path.of("src/main/java/dev/fleetrelay/gateway/delivery/DeliveryLoop.java"));
        assertThat(source).as("DeliveryLoop.route decodes the entry with GoJson.read(raw, Command.class)")
                .contains("command = GoJson.read(raw, Command.class);");
    }

    @Test
    void commandStatusReplyKeepsEveryPayload() {
        ControlClient client = new ControlClient("http://127.0.0.1:" + server.getAddress().getPort(),
                "internal-token", "operator-token");
        List<String> problems = new ArrayList<>();
        int i = 0;
        for (Map.Entry<String, String> row : rows().entrySet()) {
            String id = ID.substring(0, ID.length() - 2) + String.format("%02d", i++);
            Command want = command(id, row.getValue());
            byte[] reply = (GoJson.write(want) + "\n").getBytes(StandardCharsets.UTF_8);
            if (!row.getKey().equals("int-10001")) {
                assertThat(reply.length).as(row.getKey() + " reply length").isGreaterThan(1 << 20);
            }
            replies.put("/v1/commands/" + id, reply);
            // The reply's payload member is what RawJson.Serializer wrote, GoJson.compact of the stored text (the '<'
            // row's characters as six-byte escapes); a json.RawMessage, Go's or Java's, keeps that text as it is.
            String member = GoJson.compact(row.getValue());
            assertThat(new String(reply, StandardCharsets.UTF_8)).contains("\"payload\":" + member + ",");
            Command decoded = command(id, member);
            try {
                Command got = client.getCommand(Ctx.background(), id);
                if (got == null || !member.equals(got.payload()) || !decoded.equals(got)) {
                    problems.add(row.getKey() + " (reply " + reply.length + " bytes): got "
                            + (got == null ? "null" : "a different command"));
                }
            } catch (RuntimeException e) {
                problems.add(row.getKey() + " (reply " + reply.length + " bytes): " + e);
            }
        }
        assertThat(problems).as("getCommand rows that lose the payload").isEmpty();
    }

    @Test
    void theOldNumberLimitRefusesTheSameBytes() {
        String payload = "{\"n\":" + digits(10_001) + "}";
        String entry = GoJson.write(command(ID, payload));
        assertThatThrownBy(() -> readWithNumberLimit(entry, 10_000)).isInstanceOf(StreamConstraintsException.class);
        assertThatThrownBy(() -> readWithNumberLimit(entry + "\n", 10_000))
                .isInstanceOf(StreamConstraintsException.class);
        assertThat(readWithNumberLimit(entry, GoJson.MAX_NUMBER_LENGTH)).isEqualTo(GoJson.read(entry, Command.class));
    }

    /**
     * {@code GoJson.mapper()} on a test-local parser: production databind configuration, the mapper's stream limits
     * except {@code maxNumberLength} (10 000 is what GoJson set for every reader before P3-4), and source in
     * locations, which {@code RawJson} slices the payload from.
     */
    private static Command readWithNumberLimit(String json, int maxNumberLength) {
        JsonFactory factory = JsonFactory.builder().streamReadConstraints(StreamReadConstraints.builder()
                .maxNestingDepth(GoJson.MAX_NESTING).maxNumberLength(maxNumberLength)
                .maxStringLength(32 << 20).maxNameLength(32 << 20).build())
                .enable(StreamReadFeature.INCLUDE_SOURCE_IN_LOCATION).build();
        try (JsonParser p = factory.createParser(ObjectReadContext.empty(), json.getBytes(StandardCharsets.UTF_8))) {
            return GoJson.mapper().readValue(p, Command.class);
        }
    }
}
