package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.Store;
import dev.fleetrelay.store.PostgresStore;
import dev.fleetrelay.testsupport.PostgresFixture;
import java.io.IOException;
import java.net.Socket;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.Test;

/** The REST contract on PostgreSQL (Go's durable mode), plus the PostgreSQL-only mappings (F26, F27, F06). */
class ControlHttpPostgresIT extends ControlHttpContractTest {

    private PostgresFixture fixture;
    private PostgresStore postgres;

    @Override
    Store newStore() {
        fixture = PostgresFixture.open();
        postgres = PostgresStore.open(fixture.dsn);
        return postgres;
    }

    @Override
    void closeStore() {
        if (postgres != null) {
            postgres.close();
        }
        if (fixture != null) {
            fixture.close();
        }
    }

    @Override
    String emptyDevicesBody() {
        return "{\"devices\":null}\n";
    }

    @Override
    String getGolden() {
        return "durable";
    }

    /**
     * Go's PostgreSQL store on its own fresh schema of the same server, run live (never skipped, never cached). Go
     * answers 500 {@code internal error} exactly where jsonb refuses the payload (SQLSTATE 22003 for a number
     * beyond numeric's 131072 digits before or 16383 after the point; 22021 for ill-formed UTF-8): the INSERT error
     * reaches {@code writeErr} unchanged. {@code restDecodeRowsMatchGo} then requires Java's same answer.
     */
    @Override
    tools.jackson.databind.JsonNode goDecodeHttp() throws Exception {
        try (PostgresFixture goSide = PostgresFixture.open()) {
            tools.jackson.databind.JsonNode go = DecodeReplay.durableRun(goSide.dsn);
            assertThat(go.get("mode").asString()).isEqualTo("durable");
            java.util.Set<String> internal = new java.util.TreeSet<>();
            for (tools.jackson.databind.JsonNode s : go.get("steps")) {
                if (s.get("status").asInt() == 500) {
                    assertThat(s.get("reply").asString()).isEqualTo("{\"error\":\"internal error\"}\n");
                    internal.add(s.get("name").asString());
                }
            }
            assertThat(internal).containsExactlyInAnyOrder("command-number-int-131073", "command-number-int-1000000",
                    "command-number-frac-16384", "command-number-exp-1", "command-number-exp-4",
                    "command-body-1048576", "command-utf8-payload", "command-utf8-payload-key",
                    // The core table's rows after a complete request (decodehttpgen rowSteps): the same limits.
                    "full-number-int-131073", "full-number-int-1000000", "full-number-frac-16384",
                    "full-number-frac-20000", "full-number-exp-1e131072", "full-number-exp-1em16384",
                    "full-utf8-payload-key");
            return go;
        }
    }

    /** pgx stores the instant truncated to µs; the GET re-renders it in UTC (TZ=UTC, AM4). */
    @Override
    String getExpiresAt(String requested) {
        return switch (requested) {
            case "2030-01-01T12:00:00.5+02:00" -> "2030-01-01T10:00:00.5Z";
            case "2030-06-01T00:00:00.123456789Z" -> "2030-06-01T00:00:00.123456Z";
            default -> throw new IllegalArgumentException(requested);
        };
    }

    /** The stored text is what pgx stores (the request cast to jsonb) and equals the generator's jsonb constant. */
    @Override
    void checkStoredPayload(String commandId, String name) throws IOException {
        String stored = fixture.jdbc.sql("SELECT payload::text FROM commands WHERE command_id = ?::uuid")
                .param(commandId).query(String.class).single();
        String cast = fixture.jdbc.sql("SELECT ?::jsonb::text").param(golden(name + "-request.txt"))
                .query(String.class).single();
        assertThat(stored).isEqualTo(cast).isEqualTo(golden(name + "-jsonb.txt"));
    }

    /**
     * P3-4 (I2a, PostgreSQL store): a payload number jsonb keeps is published from the outbox with the number intact.
     * {@code markOutboxPublished} reads the {@code command.delivery} row with {@code GoJson.read(payload,
     * Delivery.class)}; jsonb renders {@code 1e131071} as 131 072 digits, which the old 10 000-digit mapper limit
     * refused there (the row would never be published). Both numbers are the longest jsonb holds before the point.
     */
    @Test
    void outboxPublicationKeepsLongJsonbNumbers() throws IOException {
        int port = app.port();
        String digits = DecodeReplay.digits(131_072);
        String[] payloads = {"{\"n\":" + digits + "}", "{\"e\":1e131071}"};
        String[] stored = {"{\"n\": " + digits + "}", "{\"e\": 1" + "0".repeat(131_071) + "}"};
        for (int i = 0; i < payloads.length; i++) {
            // One device each: a device's earlier unfinished command would hold back the next one's routing.
            String device = "dnum-" + i;
            String generation = register(port, device);
            String leaseId = RawHttp.json("lease_id", lease(port, device));
            java.time.Instant now = java.time.Instant.now();
            RawHttp.Response created = RawHttp.post(port, "/v1/commands",
                    commandBody(device, leaseId, "k-num-" + i, payloads[i], "2030-01-01T00:00:00Z"), OP);
            assertThat(created.status()).as(created.text().substring(0, 100)).isEqualTo(201);
            String id = RawHttp.json("command_id", created);
            assertThat(fixture.jdbc.sql("SELECT payload::text FROM commands WHERE command_id = ?::uuid").param(id)
                    .query(String.class).single()).isEqualTo(stored[i]);
            postgres.createAttempt(id, "gw-a", Long.parseLong(generation), now, now.plusSeconds(3));
            dev.fleetrelay.core.model.OutboxItem item = postgres.claimOutbox(1000).stream()
                    .filter(o -> o.kind().equals("command.delivery") && o.aggregateId().equals(id))
                    .findFirst().orElseThrow();
            postgres.markOutboxPublished(item.id(), now);
            dev.fleetrelay.core.model.Delivery d =
                    dev.fleetrelay.core.json.GoJson.read(item.payload(), dev.fleetrelay.core.model.Delivery.class);
            assertThat(d.command().payload()).isEqualTo(dev.fleetrelay.core.json.GoJson.compact(stored[i]));
            assertThat(fixture.jdbc.sql("SELECT published_at IS NOT NULL FROM outbox WHERE outbox_id = ?::uuid")
                    .param(item.id()).query(Boolean.class).single()).isTrue();
        }
    }

    /** F27, inventory §15.6: the invalid UUID reaches PostgreSQL (22P02) and is 500, not a client-side 404. */
    @Test
    void invalidUuidIsInternalError() throws IOException {
        RawHttp.Response r = RawHttp.get(app.port(), "/v1/commands/not-a-uuid", VIEW);
        assertThat(r.statusLine()).isEqualTo("HTTP/1.1 500 ");
        assertThat(r.text()).isEqualTo("{\"error\":\"internal error\"}\n");
    }

    /** Inventory §15.5: any error in the lease lookup, an invalid UUID included, is 409 stale control lease. */
    @Test
    void leaseLookupFailureIsStaleLease() throws IOException {
        int port = app.port();
        register(port, "d1");
        lease(port, "d1");
        RawHttp.Response r = RawHttp.post(port, "/v1/commands",
                commandBody("d1", "not-a-lease", "k", "{}", "2030-01-01T00:00:00Z"), OP);
        assertThat(r.status()).isEqualTo(409);
        assertThat(r.text()).isEqualTo("{\"error\":\"stale control lease\"}\n");
    }

    /**
     * F06: Go cancels the request context when the client goes away; Java does not. The store call starts only after
     * the client has reset the connection, still commits, and a retry with the same key replays it (200).
     */
    @Test
    void disconnectedCreateCommits() throws Exception {
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch closed = new CountDownLatch(1);
        AtomicReference<Boolean> interrupted = new AtomicReference<>();
        Store gated = intercept(postgres, "createCommand", args -> {
            entered.countDown();
            try {
                closed.await(10, TimeUnit.SECONDS);
                Thread.sleep(300);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
            interrupted.set(Thread.currentThread().isInterrupted());
            return postgres.createCommand((dev.fleetrelay.core.model.CreateCommandRequest) args[0],
                    (java.time.Instant) args[1]);
        });
        try (ControlApiApplication.Running other = RawHttp.start(gated, null)) {
            int port = other.port();
            register(port, "d1");
            String leaseId = RawHttp.json("lease_id", lease(port, "d1"));
            String body = commandBody("d1", leaseId, "k-gone", "{}", "2030-01-01T00:00:00Z");
            try (Socket socket = new Socket("127.0.0.1", port)) {
                socket.getOutputStream().write(RawHttp.request("POST", "/v1/commands", body, OP));
                socket.getOutputStream().flush();
                assertThat(entered.await(10, TimeUnit.SECONDS)).isTrue();
                socket.setSoLinger(true, 0);
            }
            closed.countDown();
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(10);
            Integer rows = 0;
            while (System.nanoTime() < deadline && rows == 0) {
                rows = fixture.jdbc.sql("SELECT count(*) FROM commands WHERE idempotency_key = 'k-gone'")
                        .query(Integer.class).single();
                Thread.sleep(50);
            }
            assertThat(rows).isEqualTo(1);
            assertThat(interrupted.get()).isFalse();
            RawHttp.Response retry = RawHttp.post(port, "/v1/commands", body, OP);
            assertThat(retry.status()).isEqualTo(200);
            String stored = fixture.jdbc.sql("SELECT command_id::text FROM commands WHERE idempotency_key = 'k-gone'")
                    .query(String.class).single();
            assertThat(RawHttp.json("command_id", retry)).isEqualTo(stored);
        }
    }

    /**
     * D-23 in durable mode: an offset of 24 hours or more (+24:00, -24:00, +23:60, -23:60, +24:60) fails the create
     * transaction on both Go and Java (500, no command and no outbox row; the replay is 500 again); +23:59 commits on
     * both. Pinned here.
     */
    @Test
    void offsetOf24HoursFailsTheTransaction() throws IOException {
        int port = app.port();
        String[] offsets = {"+24:00", "-24:00", "+23:60", "-23:60", "+24:60"};
        for (int i = 0; i < offsets.length; i++) {
            register(port, "d24-" + i);
            String leaseId = RawHttp.json("lease_id", lease(port, "d24-" + i));
            String body = commandBody("d24-" + i, leaseId, "k24-" + i, "{}", "2030-01-01T12:00:00" + offsets[i]);
            for (int attempt = 0; attempt < 2; attempt++) {
                RawHttp.Response r = RawHttp.post(port, "/v1/commands", body, OP);
                assertThat(r.statusLine()).as(offsets[i]).isEqualTo("HTTP/1.1 500 ");
                assertThat(r.text()).isEqualTo("{\"error\":\"internal error\"}\n");
            }
        }
        assertThat(fixture.jdbc.sql("SELECT count(*) FROM commands WHERE idempotency_key LIKE 'k24-%'")
                .query(Integer.class).single()).isZero();
        assertThat(fixture.jdbc.sql("SELECT count(*) FROM outbox WHERE kind = 'command.created'")
                .query(Integer.class).single()).isZero();
        register(port, "dctl");
        String leaseId = RawHttp.json("lease_id", lease(port, "dctl"));
        assertThat(RawHttp.post(port, "/v1/commands", commandBody("dctl", leaseId, "kctl", "{}",
                "2030-01-01T12:00:00+23:59"), OP).status()).isEqualTo(201);
    }

    @Override
    boolean actorBytesRefused() {
        return true;
    }
}
