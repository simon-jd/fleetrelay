package dev.fleetrelay.core.json;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.core.ControlService;
import dev.fleetrelay.core.memory.MemoryStore;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CreateCommandRequest;
import dev.fleetrelay.core.model.Delivery;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.core.model.Lease;
import dev.fleetrelay.core.model.OutboxItem;
import dev.fleetrelay.core.model.Role;
import java.nio.charset.StandardCharsets;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.List;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.junit.jupiter.api.Test;
import tools.jackson.core.JsonParser;
import tools.jackson.core.ObjectReadContext;
import tools.jackson.core.StreamReadConstraints;
import tools.jackson.core.StreamReadFeature;
import tools.jackson.core.exc.StreamConstraintsException;
import tools.jackson.core.json.JsonFactory;

/**
 * P3-4 invariant I2a, core part: every number length the REST reader accepts survives the command path up to the
 * {@link RawJson} decode. A create-command body (the {@code commandBody} template of {@code encodinggen.go.txt}) is
 * decoded with {@link GoJson#restReader()}, created through {@link ControlService} and {@link MemoryStore}, routed
 * ({@code createAttempt} writes the {@code command.delivery} outbox item with {@link GoJson#write}), read back with
 * {@code GoJson.read(payload, Delivery.class)} (the call in MemoryStore's and PostgresStore's
 * {@code markOutboxPublished} and in the dispatcher's {@code Outbox.publish}) and published with
 * {@code markOutboxPublished}. The payload text must be byte-identical at every step. The gateway's readers are in
 * stream-gateway's {@code DeliveryNumberLimitTest}.
 *
 * <p>Lengths: 10 001 digits (one past the old limit), 131 073 (one past jsonb's integer limit, which only the
 * PostgreSQL store refuses), 1 000 000, and the longest that fits control-api's 1 MiB body. Negative controls: one
 * digit more than {@link GoJson#MAX_NUMBER_LENGTH} is refused by the REST reader, as no request under the body cap
 * can carry it (Go: 400 for the over-cap body); and (design §7.4) {@code GoJson.mapper()}'s databind configuration
 * on a test-local parser whose number limit is the old 10 000 digits refuses the outbox payload, which is what every
 * reader on this path did before P3-4, while the same parser at {@link GoJson#MAX_NUMBER_LENGTH} reads it.
 */
class CommandPathNumberLimitTest {

    private static final Instant NOW = Instant.parse("2026-01-01T00:00:00Z");

    /** The {@code maxNumberLength} GoJson set for every reader before P3-4 (the journal's still). */
    static final int OLD_NUMBER_LIMIT = 10_000;

    @ParameterizedTest
    @ValueSource(strings = {"cmd-number:int:10001", "cmd-number:int:131073", "cmd-number:int:1000000",
        "cmd-number:neg:10001", "cmd-number:frac:20000", "cmd-fit:1048576"})
    void everyAcceptedNumberSurvivesTheOutbox(String spec) {
        byte[] body = RestDecodeDifferentialTest.expand(spec);
        assertThat(body.length).isLessThanOrEqualTo(1 << 20);
        String number = numberOf(body);
        RestDecodeDifferentialTest.CommandReq in =
                GoJson.restReader().forType(RestDecodeDifferentialTest.CommandReq.class).readValue(body);
        assertThat(in.payload).isEqualTo("{\"n\":" + number + "}");

        MemoryStore store = new MemoryStore();
        ControlService svc = new ControlService(store, null, Duration.ofSeconds(30), Clock.fixed(NOW, ZoneOffset.UTC));
        DeviceSession session = svc.registerSession(new Device(in.deviceId, "", "", List.of(in.type), null, ""), "gw-1");
        Lease lease = svc.acquireLease(Role.OPERATOR, in.deviceId, "alice");
        Command created = svc.createCommand(new CreateCommandRequest("alice", "operator", in.deviceId, lease.id(),
                in.idempotencyKey, in.type, in.payload, "", GoTime.utc(NOW.plusSeconds(60)))).command();
        assertThat(created.payload()).isEqualTo(in.payload);

        store.createAttempt(created.id(), "gw-1", session.generation(), NOW, NOW.plusSeconds(3));
        OutboxItem delivery = store.claimOutbox(100).stream()
                .filter(item -> item.kind().equals("command.delivery")).findFirst().orElseThrow();
        assertThat(delivery.payload()).contains(number);
        Delivery read = GoJson.read(delivery.payload(), Delivery.class);
        assertThat(read.command().payload()).isEqualTo("{\"n\":" + number + "}");
        store.markOutboxPublished(delivery.id(), NOW);
        assertThat(store.getCommand(created.id()).payload()).isEqualTo(in.payload);

        // Negative control: the mapper's databind configuration with the old number limit refuses this payload; the
        // same parser at the new limit reads it, so the limit is the only difference.
        if (number.replace("-", "").replace("0.", "").length() > OLD_NUMBER_LIMIT) {
            assertThatThrownBy(() -> readWithNumberLimit(delivery.payload(), Delivery.class, OLD_NUMBER_LIMIT))
                    .isInstanceOf(StreamConstraintsException.class);
        }
        assertThat(readWithNumberLimit(delivery.payload(), Delivery.class, GoJson.MAX_NUMBER_LENGTH)).isEqualTo(read);
    }

    /**
     * {@code GoJson.mapper()} reading from a test-local parser: production databind configuration (modules, name
     * matching, coercion), the mapper's stream limits except {@code maxNumberLength}, and source in locations, which
     * {@link RawJson} slices the payload from.
     */
    static <T> T readWithNumberLimit(String json, Class<T> type, int maxNumberLength) {
        JsonFactory factory = JsonFactory.builder().streamReadConstraints(StreamReadConstraints.builder()
                .maxNestingDepth(GoJson.MAX_NESTING).maxNumberLength(maxNumberLength)
                .maxStringLength(32 << 20).maxNameLength(32 << 20).build())
                .enable(StreamReadFeature.INCLUDE_SOURCE_IN_LOCATION).build();
        try (JsonParser p = factory.createParser(ObjectReadContext.empty(), json.getBytes(StandardCharsets.UTF_8))) {
            return GoJson.mapper().readValue(p, type);
        }
    }

    /** The control's parser takes the old limit's longest number and refuses one digit more. */
    @Test
    void theNegativeControlsParserHasTheOldLimit() {
        assertThat(OLD_NUMBER_LIMIT).isEqualTo(GoJson.JOURNAL_NUMBER_LENGTH);
        String fits = "{\"n\":" + RestDecodeDifferentialTest.digits(OLD_NUMBER_LIMIT) + "}";
        assertThat(readWithNumberLimit(fits, java.util.Map.class, OLD_NUMBER_LIMIT)).hasSize(1);
        String over = "{\"n\":" + RestDecodeDifferentialTest.digits(OLD_NUMBER_LIMIT + 1) + "}";
        assertThatThrownBy(() -> readWithNumberLimit(over, java.util.Map.class, OLD_NUMBER_LIMIT))
                .isInstanceOf(StreamConstraintsException.class);
    }

    @Test
    void oneDigitPastTheBodyCapIsRefusedByTheRestReader() {
        byte[] body = RestDecodeDifferentialTest.expand("cmd-number:int:" + (GoJson.MAX_NUMBER_LENGTH + 1));
        assertThatThrownBy(() -> GoJson.restReader().forType(RestDecodeDifferentialTest.CommandReq.class)
                .readValue(body)).isInstanceOf(StreamConstraintsException.class);
        byte[] longest = RestDecodeDifferentialTest.expand("cmd-number:int:" + GoJson.MAX_NUMBER_LENGTH);
        assertThat(GoJson.restReader().forType(RestDecodeDifferentialTest.CommandReq.class)
                .<RestDecodeDifferentialTest.CommandReq>readValue(longest).payload).hasSize(GoJson.MAX_NUMBER_LENGTH + 6);
    }

    @Test
    void theLongestNumberThatFitsTheBodyIsWhatTheRowsUse() {
        byte[] fit = RestDecodeDifferentialTest.expand("cmd-fit:1048576");
        assertThat(fit).hasSize(1 << 20);
        assertThat(numberOf(fit)).hasSize((1 << 20) - RestDecodeDifferentialTest.commandBody("").length);
    }

    private static String numberOf(byte[] body) {
        String text = new String(body, StandardCharsets.US_ASCII);
        int i = text.indexOf("{\"n\":") + 5;
        return text.substring(i, text.indexOf('}', i));
    }
}
