package dev.fleetrelay.core.json;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.fasterxml.jackson.annotation.JsonProperty;
import dev.fleetrelay.core.ControlException;
import dev.fleetrelay.core.ErrorKind;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandAttempt;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.core.model.Delivery;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.core.model.Device;
import java.io.ByteArrayInputStream;
import java.io.StringReader;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.Instant;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.annotation.JsonDeserialize;

/** Java-only checks that the model serializes like Go's {@code encoding/json}. */
class GoJsonTest {

    private static final Instant T = Instant.parse("2026-08-31T20:00:00Z");

    @Test
    void commandFieldOrderOmitEmptyAndCompactPayload() {
        Command c = new Command("c1", "k", "alice", "vacuum-2", 1, "l1", 2, "PAUSE_TASK", "{ \"a\" : [1, 2] }",
                DeliveryPolicy.REQUIRE_ONLINE, GoTime.utc(T.plusMillis(500)), CommandStatus.PENDING_TRANSPORT, "",
                GoTime.utc(T), GoTime.utc(T));
        assertThat(GoJson.write(c)).isEqualTo("{\"command_id\":\"c1\",\"idempotency_key\":\"k\",\"operator_id\":\"alice\","
                + "\"device_id\":\"vacuum-2\",\"device_sequence\":1,\"lease_id\":\"l1\",\"lease_epoch\":2,"
                + "\"command_type\":\"PAUSE_TASK\",\"payload\":{\"a\":[1,2]},\"delivery_policy\":\"REQUIRE_ONLINE\","
                + "\"expires_at\":\"2026-08-31T20:00:00.5Z\",\"status\":\"PENDING_TRANSPORT\","
                + "\"created_at\":\"2026-08-31T20:00:00Z\",\"updated_at\":\"2026-08-31T20:00:00Z\"}");
    }

    @Test
    void deliveryRoundTrip() {
        Command c = new Command("c1", "k", "alice", "vacuum-2", 1, "l1", 2, "PAUSE_TASK", "{\"x\":\"<&>\"}",
                DeliveryPolicy.QUEUE_UNTIL, GoTime.utc(T), CommandStatus.DISPATCHED, "done", GoTime.utc(T),
                GoTime.utc(T));
        Delivery d = new Delivery(c, new CommandAttempt("c1", 1, "gw-a", 3, GoTime.utc(T),
                GoTime.utc(T.plusSeconds(1))));
        String json = GoJson.write(d);
        assertThat(json).contains("\"payload\":{\"x\":\"\\u003c\\u0026\\u003e\"}").contains("\"result_detail\":\"done\"");
        Delivery back = GoJson.read(json, Delivery.class);
        // Like Go's json.RawMessage, the decoded payload keeps the HTML-escaped text of the encoded document.
        assertThat(back.command().payload()).isEqualTo("{\"x\":\"\\u003c\\u0026\\u003e\"}");
        assertThat(back.attempt()).isEqualTo(d.attempt());
        assertThat(GoJson.write(back)).isEqualTo(json);
    }

    @Test
    void goStringEscapes() {
        Device d = new Device("a<b>&c\u0001 ", "", "", null, GoTime.ZERO, "");
        assertThat(GoJson.write(d)).isEqualTo("{\"device_id\":\"a\\u003cb\\u003e\\u0026c\\u0001\\u2028\","
                + "\"display_name\":\"\",\"adapter_type\":\"\",\"capabilities\":null,"
                + "\"last_seen_at\":\"0001-01-01T00:00:00Z\",\"state\":\"\"}");
    }

    @Test
    void validMatchesJsonValid() {
        assertThat(GoJson.valid("{}")).isTrue();
        assertThat(GoJson.valid(" [1, \"x\"] ")).isTrue();
        assertThat(GoJson.valid("{")).isFalse();
        assertThat(GoJson.valid("{} {}")).isFalse();
        assertThat(GoJson.valid("")).isFalse();
    }

    @Test
    void errorTextAndHttpMapping() {
        ControlException e = ControlException.wrap(ErrorKind.INVALID, "payload must be JSON");
        assertThat(e.getMessage()).isEqualTo("invalid request: payload must be JSON");
        assertThat(ControlException.httpStatus(e)).isEqualTo(400);
        assertThat(ControlException.httpMessage(ControlException.of(ErrorKind.NOT_FOUND))).isEqualTo("not found");
        assertThat(ControlException.httpStatus(new IllegalStateException())).isEqualTo(500);
        org.assertj.core.api.Assertions.assertThatThrownBy(
                        () -> CommandStatus.validateTransition(CommandStatus.SUCCEEDED, CommandStatus.FAILED))
                .hasMessage("invalid command state transition: SUCCEEDED -> FAILED");
    }

    @Test
    void compactKeepsGoNumberSpellingAndEscapes() {
        assertThat(GoJson.compact("0.12345678901234567890")).isEqualTo("0.12345678901234567890");
        assertThat(GoJson.compact("1.50")).isEqualTo("1.50");
        assertThat(GoJson.compact("100.00")).isEqualTo("100.00");
        assertThat(GoJson.compact("0.0001")).isEqualTo("0.0001");
        assertThat(GoJson.compact("12345678.5")).isEqualTo("12345678.5");
        assertThat(GoJson.compact("1e400")).isEqualTo("1e400");
        assertThat(GoJson.compact("1e-400")).isEqualTo("1e-400");
        assertThat(GoJson.compact("-0")).isEqualTo("-0");
        assertThat(GoJson.compact("\"é\"")).isEqualTo("\"é\"");
        assertThat(GoJson.compact("\"\\/\"")).isEqualTo("\"\\/\"");
        assertThat(GoJson.compact("\"\\u001f\"")).isEqualTo("\"\\u001f\"");
        assertThat(GoJson.compact("{\"a\":1,\"a\":2}")).isEqualTo("{\"a\":1,\"a\":2}");
        assertThat(GoJson.compact("\"\u2028\"")).isEqualTo("\"\\u2028\"");
        assertThat(GoJson.compact("\"\u2029\"")).isEqualTo("\"\\u2029\"");
        assertThat(GoJson.compact("\"<&>\"")).isEqualTo("\"\\u003c\\u0026\\u003e\"");
        assertThat(GoJson.compact("9007199254740993")).isEqualTo("9007199254740993");
        assertThat(GoJson.compact("9223372036854775808")).isEqualTo("9223372036854775808");
        assertThatThrownBy(() -> GoJson.compact("00"));
        assertThatThrownBy(() -> GoJson.compact("-01"));
        assertThatThrownBy(() -> GoJson.compact("1."));
        assertThatThrownBy(() -> GoJson.compact(".1"));
        assertThatThrownBy(() -> GoJson.compact("+1"));
        assertThatThrownBy(() -> GoJson.compact("truee"));
    }

    @Test
    void rawJsonCapturesSourceText() {
        record Box(@JsonProperty("payload") @JsonDeserialize(using = RawJson.Deserializer.class) String payload) {}
        Box box = GoJson.read("{\"payload\":{ \"a\" : 1.50 }}", Box.class);
        assertThat(box.payload()).isEqualTo("{\"a\":1.50}");
        Box big = GoJson.read("{\"payload\":9007199254740993}", Box.class);
        assertThat(big.payload()).isEqualTo("9007199254740993");
        Box huge = GoJson.read("{\"payload\":9223372036854775808}", Box.class);
        assertThat(huge.payload()).isEqualTo("9223372036854775808");
        // The escape text is the source, not the character it would decode to.
        Box escaped = GoJson.read("{\"payload\":\"a\\u003Cb\"}", Box.class);
        assertThat(escaped.payload()).isEqualTo("\"a\\u003Cb\"");
        Box slash = GoJson.read("{\"payload\":\"a\\/b\"}", Box.class);
        assertThat(slash.payload()).isEqualTo("\"a\\/b\"");
        Box html = GoJson.read("{\"payload\":\"é<\"}", Box.class);
        assertThat(html.payload()).isEqualTo("\"é\\u003c\"");
    }

    @Test
    void stringRawPayloadFromStreamReaderAndLongInput() throws Exception {
        record Box(@JsonProperty("payload") @JsonDeserialize(using = RawJson.Deserializer.class) String payload) {}
        String html = "{\"payload\":\"<>&\"}";
        String want = "\"\\u003c\\u003e\\u0026\"";
        byte[] bytes = html.getBytes(StandardCharsets.UTF_8);
        assertThat(GoJson.read(html, Box.class).payload()).isEqualTo(want);
        Box fromBytes = GoJson.mapper().readerFor(Box.class).readValue(bytes);
        Box fromStream = GoJson.mapper().readerFor(Box.class).readValue(new ByteArrayInputStream(bytes));
        Box fromReader = GoJson.mapper().readerFor(Box.class).readValue(new StringReader(html));
        Box fromRest = GoJson.restReader().forType(Box.class).readValue(new ByteArrayInputStream(bytes));
        Box fromJournal = GoJson.strictReader().forType(Box.class).readValue(new ByteArrayInputStream(bytes));
        assertThat(fromBytes.payload()).isEqualTo(want);
        assertThat(fromStream.payload()).isEqualTo(want);
        assertThat(fromReader.payload()).isEqualTo(want);
        assertThat(fromRest.payload()).isEqualTo(want);
        assertThat(fromJournal.payload()).isEqualTo(want);

        String xs = "x".repeat(40_000);
        String big = "{\"payload\":\"a\\u003Cb" + xs + "\"}";
        String bigWant = "\"a\\u003Cb" + xs + "\"";
        assertThat(GoJson.read(big, Box.class).payload()).isEqualTo(bigWant);
        Box bigStream = GoJson.mapper().readerFor(Box.class)
                .readValue(new ByteArrayInputStream(big.getBytes(StandardCharsets.UTF_8)));
        assertThat(bigStream.payload()).isEqualTo(bigWant);
        String line = "{\"payload\":\"\u2028\"}";
        String lineWant = GoJson.compact("\"\u2028\"");
        assertThat(GoJson.read(line, Box.class).payload()).isEqualTo(lineWant);
        Box lineStream = GoJson.strictReader().forType(Box.class)
                .readValue(new ByteArrayInputStream(line.getBytes(StandardCharsets.UTF_8)));
        assertThat(lineStream.payload()).isEqualTo(lineWant);
    }

    @Test
    void nullDeliveryFillsZeroCommandAndAttempt() {
        Delivery d = GoJson.read("{\"command\":null,\"attempt\":null}", Delivery.class);
        assertThat(d.command()).isNotNull();
        assertThat(d.attempt()).isNotNull();
        assertThat(d.attempt().routedAt()).isEqualTo(GoTime.ZERO);
        assertThat(Duration.between(d.attempt().routedAt().toInstant(), d.attempt().deadline().toInstant()))
                .isZero();
        String json = GoJson.write(new Delivery(null, null));
        assertThat(json).contains("\"delivery_policy\":\"\"").contains("\"status\":\"\"");
        assertThat(json).doesNotContain("\"delivery_policy\":null").doesNotContain("\"status\":null");
        assertThat(json).contains("\"payload\":null")
                .contains("\"expires_at\":\"0001-01-01T00:00:00Z\"")
                .contains("\"routed_at\":\"0001-01-01T00:00:00Z\"")
                .contains("\"attempt_deadline\":\"0001-01-01T00:00:00Z\"");
        assertThat(json).doesNotContain("REQUIRE_ONLINE");
        Command real = new Command("c", "", "", "", 0, "", 0, "", "{}", DeliveryPolicy.REQUIRE_ONLINE, GoTime.ZERO,
                CommandStatus.PENDING_TRANSPORT, "", GoTime.ZERO, GoTime.ZERO);
        assertThat(GoJson.write(real)).contains("\"delivery_policy\":\"REQUIRE_ONLINE\"")
                .contains("\"status\":\"PENDING_TRANSPORT\"");
        Delivery back = GoJson.read(json, Delivery.class);
        assertThat(back.command().status()).isNull();
        assertThat(back.command().deliveryPolicy()).isNull();
        assertThat(GoJson.write(back)).isEqualTo(json);
        assertThatThrownBy(() -> GoJson.read("{\"status\":\"NOPE\"}", Command.class));
        assertThatThrownBy(() -> GoJson.read("{\"status\":1}", Command.class));
        assertThatThrownBy(() -> GoJson.read("{\"delivery_policy\":true}", Command.class));
    }

    @Test
    void everyErrorKindMatchesWriteErr() {
        record Row(ErrorKind kind, int status, String fixed) {}
        Row[] rows = {
            new Row(ErrorKind.CONFLICT, 409, null),
            new Row(ErrorKind.FORBIDDEN, 403, "forbidden"),
            new Row(ErrorKind.INVALID, 400, null),
            new Row(ErrorKind.NOT_FOUND, 404, "not found"),
            new Row(ErrorKind.OFFLINE, 422, "device is offline"),
            new Row(ErrorKind.STALE_LEASE, 409, null),
            new Row(ErrorKind.STALE_SESSION, 409, null),
            new Row(ErrorKind.EXPIRED, 400, null),
            new Row(ErrorKind.INVALID_STATE, 409, null),
            new Row(ErrorKind.UNAVAILABLE, 503, "dependency unavailable"),
            new Row(ErrorKind.ACK_CONFLICT, 409, null)
        };
        assertThat(ErrorKind.values()).hasSize(rows.length);
        for (Row row : rows) {
            String full = row.kind.message() + ": detail";
            String want = row.fixed == null ? full : row.fixed;
            assertThat(row.kind.httpStatus()).isEqualTo(row.status);
            assertThat(row.kind.httpMessage(full)).isEqualTo(want);
            ControlException wrapped = ControlException.wrap(row.kind, "detail");
            assertThat(ControlException.httpStatus(wrapped)).isEqualTo(row.status);
            assertThat(ControlException.httpMessage(wrapped)).isEqualTo(want);
        }
    }
}
