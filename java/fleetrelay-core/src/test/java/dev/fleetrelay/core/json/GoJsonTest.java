package dev.fleetrelay.core.json;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.ControlException;
import dev.fleetrelay.core.ErrorKind;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandAttempt;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.core.model.Delivery;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.core.model.Device;
import java.time.Instant;
import org.junit.jupiter.api.Test;

/** Java-only checks that the model serializes like Go's {@code encoding/json}. */
class GoJsonTest {

    private static final Instant T = Instant.parse("2026-08-31T20:00:00Z");

    @Test
    void commandFieldOrderOmitEmptyAndCompactPayload() {
        Command c = new Command("c1", "k", "alice", "vacuum-2", 1, "l1", 2, "PAUSE_TASK", "{ \"a\" : [1, 2] }",
                DeliveryPolicy.REQUIRE_ONLINE, T.plusMillis(500), CommandStatus.PENDING_TRANSPORT, "", T, T);
        assertThat(GoJson.write(c)).isEqualTo("{\"command_id\":\"c1\",\"idempotency_key\":\"k\",\"operator_id\":\"alice\","
                + "\"device_id\":\"vacuum-2\",\"device_sequence\":1,\"lease_id\":\"l1\",\"lease_epoch\":2,"
                + "\"command_type\":\"PAUSE_TASK\",\"payload\":{\"a\":[1,2]},\"delivery_policy\":\"REQUIRE_ONLINE\","
                + "\"expires_at\":\"2026-08-31T20:00:00.5Z\",\"status\":\"PENDING_TRANSPORT\","
                + "\"created_at\":\"2026-08-31T20:00:00Z\",\"updated_at\":\"2026-08-31T20:00:00Z\"}");
    }

    @Test
    void deliveryRoundTrip() {
        Command c = new Command("c1", "k", "alice", "vacuum-2", 1, "l1", 2, "PAUSE_TASK", "{\"x\":\"<&>\"}",
                DeliveryPolicy.QUEUE_UNTIL, T, CommandStatus.DISPATCHED, "done", T, T);
        Delivery d = new Delivery(c, new CommandAttempt("c1", 1, "gw-a", 3, T, T.plusSeconds(1)));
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
}
