package dev.fleetrelay.controlapi;

import static dev.fleetrelay.controlapi.ControlHttpContractTest.INT;
import static dev.fleetrelay.controlapi.ControlHttpContractTest.OP;
import static dev.fleetrelay.controlapi.ControlHttpContractTest.VIEW;
import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.config.ListenAddress;
import dev.fleetrelay.core.Store;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.memory.MemoryStore;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.core.model.DispatchReceipt;
import dev.fleetrelay.store.PgBounds;
import dev.fleetrelay.store.PostgresStore;
import dev.fleetrelay.store.StoreThreads;
import dev.fleetrelay.store.ThreadModel;
import dev.fleetrelay.testsupport.PostgresFixture;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.URI;
import java.time.Duration;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.EnumSet;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.parallel.ResourceLock;
import org.junit.jupiter.api.parallel.Resources;
import org.springframework.cache.caffeine.CaffeineCache;
import org.springframework.cache.caffeine.CaffeineCacheManager;

@ResourceLock(Resources.SYSTEM_PROPERTIES)
class TerminalCacheIT {
    private static final EnumSet<CommandStatus> TERMINAL = EnumSet.of(CommandStatus.REJECTED, CommandStatus.SUCCEEDED,
            CommandStatus.FAILED, CommandStatus.EXPIRED, CommandStatus.CANCELLED);

    ThreadModel expectedMode() {
        return ThreadModel.VIRTUAL;
    }

    private ControlApiApplication.Running start(Store store, AtomicInteger reads, boolean enabled, String size) {
        assertThat(StoreThreads.mode()).isEqualTo(expectedMode());
        String oldEnable = System.getProperty(TerminalCommandCache.ENABLE_PROPERTY);
        String oldSize = System.getProperty(TerminalCommandCache.SIZE_PROPERTY);
        try {
            System.setProperty(TerminalCommandCache.ENABLE_PROPERTY, Boolean.toString(enabled));
            System.setProperty(TerminalCommandCache.SIZE_PROPERTY, size);
            Wiring wiring = new Wiring(store, null, store::ping, RawHttp.DEV_TOKENS, ListenAddress.parse("127.0.0.1:0"));
            return ControlApiApplication.start(wiring, StoreThreads.mode(), id -> {
                reads.incrementAndGet();
                return store.getCommand(id);
            });
        } finally {
            restoreProperty(TerminalCommandCache.ENABLE_PROPERTY, oldEnable);
            restoreProperty(TerminalCommandCache.SIZE_PROPERTY, oldSize);
        }
    }

    private static void restoreProperty(String name, String oldValue) {
        if (oldValue == null) {
            System.clearProperty(name);
        } else {
            System.setProperty(name, oldValue);
        }
    }

    private record Created(String id, String device, long generation, String epoch, String sequence) {
        String path() {
            return "/v1/commands/" + id;
        }
    }

    private static Created create(int port, String device) throws IOException {
        long generation = Long.parseLong(ControlHttpContractTest.register(port, device));
        RawHttp.Response lease = ControlHttpContractTest.lease(port, device);
        assertThat(lease.status()).as(lease.text()).isEqualTo(201);
        String body = ControlHttpContractTest.commandBody(device, RawHttp.json("lease_id", lease), "key-" + device,
                "{\"speed\":1}", Instant.now().plusSeconds(3600).toString());
        RawHttp.Response created = RawHttp.post(port, "/v1/commands", body, OP);
        assertThat(created.status()).as(created.text()).isEqualTo(201);
        return new Created(RawHttp.json("command_id", created), device, generation,
                RawHttp.json("lease_epoch", lease), RawHttp.json("device_sequence", created));
    }

    private static RawHttp.Response read(int port, String path, CommandStatus status, String auth) throws IOException {
        RawHttp.Response response = RawHttp.get(port, path, auth);
        assertThat(response.status()).as(response.text()).isEqualTo(200);
        assertThat(RawHttp.json("status", response)).isEqualTo(status.name());
        return response;
    }

    private static void forbidden(int port, String path) throws IOException {
        for (String[] headers : List.of(new String[0], new String[] {"Authorization: Bearer invalid"},
                new String[] {INT})) {
            RawHttp.Response response = RawHttp.get(port, path, headers);
            assertThat(response.status()).isEqualTo(403);
            assertThat(response.text()).isEqualTo("{\"error\":\"forbidden\"}\n");
        }
    }

    @Test
    void postgresReadsRespectStatusAndAuthorizationWithTheSwitchOnAndOff() throws IOException {
        AtomicInteger cachedReads = new AtomicInteger();
        AtomicInteger directReads = new AtomicInteger();
        try (PostgresFixture fixture = PostgresFixture.open(); PostgresStore store = PostgresStore.open(fixture.dsn);
                ControlApiApplication.Running on = start(store, cachedReads, true, "32");
                ControlApiApplication.Running off = start(store, directReads, false, "ignored")) {
            assertThat(off.context().containsBean(TerminalCommandCache.MANAGER_BEAN)).isFalse();
            var manager = on.context().getBean(TerminalCommandCache.MANAGER_BEAN, CaffeineCacheManager.class);
            var cache = manager.getCache(TerminalCommandCache.CACHE_NAME);
            assertThat(cache).isNotNull();
            for (CommandStatus status : CommandStatus.values()) {
                Created c = create(on.port(), "read-" + status.name());
                assertThat(cache.get(c.id())).isNull();
                assertThat(fixture.jdbc.sql("UPDATE commands SET status=? WHERE command_id=?::uuid")
                        .param(status.name()).param(c.id()).update()).isOne();
                int before = cachedReads.get();
                int directBefore = directReads.get();
                forbidden(on.port(), c.path());
                forbidden(off.port(), c.path());
                assertThat(cachedReads.get()).isEqualTo(before);
                assertThat(directReads.get()).isEqualTo(directBefore);
                var first = read(on.port(), c.path(), status, VIEW);
                assertThat(cachedReads.get()).isEqualTo(before + 1);
                forbidden(on.port(), c.path());
                assertThat(cachedReads.get()).isEqualTo(before + 1);
                assertThat(read(on.port(), c.path(), status, OP).body()).isEqualTo(first.body());
                assertThat(cachedReads.get()).as(status.name()).isEqualTo(before + (TERMINAL.contains(status) ? 1 : 2));
                assertThat(read(off.port(), c.path(), status, VIEW).body()).isEqualTo(first.body());
                assertThat(read(off.port(), c.path(), status, OP).body()).isEqualTo(first.body());
                assertThat(directReads.get()).isEqualTo(directBefore + 2);
            }
        }
    }

    @Test
    void aWarmTerminalReadSurvivesATestOnlySqlChange() throws IOException {
        AtomicInteger reads = new AtomicInteger();
        try (PostgresFixture fixture = PostgresFixture.open(); PostgresStore store = PostgresStore.open(fixture.dsn);
                ControlApiApplication.Running on = start(store, reads, true, "2")) {
            Created c = create(on.port(), "warm");
            store.transitionCommand(c.id(), CommandStatus.CANCELLED, "original", Instant.now());
            var first = read(on.port(), c.path(), CommandStatus.CANCELLED, VIEW);
            assertThat(RawHttp.json("result_detail", first)).isEqualTo("original");
            assertThat(fixture.jdbc.sql("UPDATE commands SET result_detail='out-of-band' WHERE command_id=?::uuid")
                    .param(c.id()).update()).isOne();
            assertThat(store.getCommand(c.id()).resultDetail()).isEqualTo("out-of-band");
            assertThat(read(on.port(), c.path(), CommandStatus.CANCELLED, VIEW).body()).isEqualTo(first.body());
            assertThat(reads.get()).isOne();
        }
    }

    @Test
    void onlyAWarmTerminalReadSurvivesLossOfTheDatabasePath() throws Exception {
        for (boolean enabled : List.of(false, true)) {
            checkDatabaseOutage(enabled);
        }
    }

    private void checkDatabaseOutage(boolean enabled) throws Exception {
        try (PostgresFixture fixture = PostgresFixture.open()) {
            URI db = URI.create(fixture.dsn);
            String host = db.getHost() == null ? "localhost" : db.getHost();
            var upstream = new InetSocketAddress(host, db.getPort() < 0 ? 5432 : db.getPort());
            try (HalfOpenProxy proxy = new HalfOpenProxy(upstream);
                    PostgresStore observer = PostgresStore.open(fixture.dsn);
                    PostgresStore api = PostgresStore.open(proxyDsn(db, proxy.port()),
                            PgBounds.DEFAULT.withCall(Duration.ofSeconds(3)).withRead(Duration.ofSeconds(2))
                                    .withLogin(Duration.ofSeconds(2)))) {
                AtomicInteger reads = new AtomicInteger();
                try (var app = start(api, reads, enabled, "8")) {
                    int port = app.port();
                    assertThat(RawHttp.get(port, "/readyz").status()).isEqualTo(200);
                    Created warm = create(port, "warm");
                    Created cold = create(port, "cold");
                    Created mutable = create(port, "mutable");
                    assertThat(List.of(warm.id(), cold.id(), mutable.id())).doesNotHaveDuplicates();
                    observer.transitionCommand(warm.id(), CommandStatus.CANCELLED, "warm", Instant.now());
                    observer.transitionCommand(cold.id(), CommandStatus.CANCELLED, "cold", Instant.now());
                    assertThat(observer.getCommand(cold.id()).status()).isEqualTo(CommandStatus.CANCELLED);
                    byte[] snapshot = read(port, warm.path(), CommandStatus.CANCELLED, VIEW).body();
                    read(port, mutable.path(), CommandStatus.PENDING_TRANSPORT, VIEW);
                    assertThat(reads.get()).isEqualTo(2);

                    proxy.blackhole();
                    try {
                        var unavailable = RawHttp.get(port, "/readyz");
                        assertThat(unavailable.status()).isEqualTo(503);
                        assertThat(RawHttp.json("status", unavailable)).isEqualTo("unavailable");
                        assertThat(observer.getCommand(warm.id()).status()).isEqualTo(CommandStatus.CANCELLED);
                        assertThat(observer.getCommand(cold.id()).status()).isEqualTo(CommandStatus.CANCELLED);
                        assertDatabaseError(port, cold);
                        assertDatabaseError(port, mutable);
                        assertThat(reads.get()).isEqualTo(4);
                        if (enabled) {
                            assertThat(read(port, warm.path(), CommandStatus.CANCELLED, OP).body()).isEqualTo(snapshot);
                            assertThat(reads.get()).isEqualTo(4);
                        } else {
                            assertDatabaseError(port, warm);
                            assertThat(reads.get()).isEqualTo(5);
                        }
                        observer.transitionCommand(mutable.id(), CommandStatus.CANCELLED, "during outage",
                                Instant.now());
                    } finally {
                        proxy.heal();
                    }

                    awaitDatabaseReady(port);
                    int before = reads.get();
                    var recovered = read(port, mutable.path(), CommandStatus.CANCELLED, VIEW);
                    assertThat(RawHttp.json("result_detail", recovered)).isEqualTo("during outage");
                    var firstCold = read(port, cold.path(), CommandStatus.CANCELLED, VIEW);
                    assertThat(RawHttp.json("result_detail", firstCold)).isEqualTo("cold");
                    assertThat(reads.get()).isEqualTo(before + 2);
                    assertThat(read(port, cold.path(), CommandStatus.CANCELLED, OP).body()).isEqualTo(firstCold.body());
                    assertThat(reads.get()).isEqualTo(before + (enabled ? 2 : 3));
                }
            }
        }
    }

    static String proxyDsn(URI db, int port) {
        String user = db.getRawUserInfo() == null ? "" : db.getRawUserInfo() + "@";
        // The fixture always includes its isolated search_path in the query.
        return db.getScheme() + "://" + user + "127.0.0.1:" + port + db.getRawPath() + "?" + db.getRawQuery();
    }

    private static void assertDatabaseError(int port, Created command) throws IOException {
        var response = RawHttp.get(port, command.path(), VIEW);
        assertThat(response.status()).as(response.text()).isEqualTo(500);
        assertThat(response.text()).isEqualTo(HungStoreReplyIT.STORE_ERROR);
    }

    private static void awaitDatabaseReady(int port) throws IOException, InterruptedException {
        long deadline = System.nanoTime() + Duration.ofSeconds(20).toNanos();
        do {
            var ready = RawHttp.get(port, "/readyz");
            if (ready.status() == 200) {
                return;
            }
            assertThat(ready.status()).as(ready.text()).isEqualTo(503);
            Thread.sleep(100);
        } while (System.nanoTime() < deadline);
        throw new AssertionError("PostgreSQL readiness did not recover after restoring the API connection");
    }

    @Test
    void evictionSendsOnlyTheMissingKeyBackToPostgres() throws IOException {
        AtomicInteger reads = new AtomicInteger();
        try (PostgresFixture fixture = PostgresFixture.open(); PostgresStore store = PostgresStore.open(fixture.dsn);
                ControlApiApplication.Running on = start(store, reads, true, "1")) {
            var manager = on.context().getBean(TerminalCommandCache.MANAGER_BEAN, CaffeineCacheManager.class);
            var entries = ((CaffeineCache) manager.getCache(TerminalCommandCache.CACHE_NAME)).getNativeCache();
            var commands = List.of(create(on.port(), "evict-first"), create(on.port(), "evict-second"));
            for (Created c : commands) {
                store.transitionCommand(c.id(), CommandStatus.CANCELLED, "released", Instant.now());
                read(on.port(), c.path(), CommandStatus.CANCELLED, VIEW);
            }
            assertThat(reads.get()).isEqualTo(2);
            entries.cleanUp();
            assertThat(entries.asMap()).hasSize(1);
            Created retained = commands.stream().filter(c -> entries.asMap().containsKey(c.id())).findFirst()
                    .orElseThrow();
            Created evicted = commands.stream().filter(c -> !c.equals(retained)).findFirst().orElseThrow();
            read(on.port(), retained.path(), CommandStatus.CANCELLED, VIEW);
            assertThat(reads.get()).isEqualTo(2);
            read(on.port(), evicted.path(), CommandStatus.CANCELLED, VIEW);
            assertThat(reads.get()).isEqualTo(3);
        }
    }

    @Test
    void memoryReadsBypassTheCacheEvenWithTheSwitchOn() throws IOException {
        for (boolean enabled : List.of(false, true)) {
            MemoryStore memory = new MemoryStore();
            AtomicInteger reads = new AtomicInteger();
            try (ControlApiApplication.Running app = start(memory, reads, enabled, "ignored")) {
                assertThat(app.context().containsBean(TerminalCommandCache.MANAGER_BEAN)).isFalse();
                Created c = create(app.port(), "memory");
                memory.transitionCommand(c.id(), CommandStatus.CANCELLED, "released", Instant.now());
                var first = read(app.port(), c.path(), CommandStatus.CANCELLED, VIEW);
                assertThat(read(app.port(), c.path(), CommandStatus.CANCELLED, OP).body()).isEqualTo(first.body());
                assertThat(reads.get()).isEqualTo(2);
            }
        }
    }

    @Test
    void missingCommandBecomesReadableWhenAnotherWriterInsertsIt() throws IOException {
        AtomicInteger reads = new AtomicInteger();
        try (PostgresFixture fixture = PostgresFixture.open(); PostgresStore store = PostgresStore.open(fixture.dsn);
                ControlApiApplication.Running on = start(store, reads, true, "2")) {
            Created template = create(on.port(), "late-insert");
            String id = UUID.randomUUID().toString();
            String path = "/v1/commands/" + id;
            for (int n = 1; n <= 2; n++) {
                var missing = RawHttp.get(on.port(), path, VIEW);
                assertThat(missing.status()).isEqualTo(404);
                assertThat(missing.text()).isEqualTo("{\"error\":\"not found\"}\n");
                assertThat(reads.get()).isEqualTo(n);
            }
            assertThat(fixture.jdbc.sql("""
                    INSERT INTO commands (command_id, operator_id, device_id, idempotency_key, device_sequence,
                            lease_id, lease_epoch, command_type, payload, delivery_policy, expires_at, status)
                    SELECT ?::uuid, operator_id, device_id, 'late-insert-key', device_sequence + 1,
                           lease_id, lease_epoch, command_type, payload, delivery_policy, expires_at, 'REJECTED'
                    FROM commands WHERE command_id=?::uuid
                    """).param(id).param(template.id()).update()).isOne();
            assertThat(RawHttp.json("command_id", read(on.port(), path, CommandStatus.REJECTED, VIEW))).isEqualTo(id);
            assertThat(reads.get()).isEqualTo(3);
        }
    }

    @Test
    void dispatchedAndTimedOutReadsObserveLateSuccessAndFailure() throws IOException {
        AtomicInteger reads = new AtomicInteger();
        try (PostgresFixture fixture = PostgresFixture.open(); PostgresStore api = PostgresStore.open(fixture.dsn);
                PostgresStore dispatcher = PostgresStore.open(fixture.dsn);
                ControlApiApplication.Running on = start(api, reads, true, "8")) {
            var manager = on.context().getBean(TerminalCommandCache.MANAGER_BEAN, CaffeineCacheManager.class);
            var cache = manager.getCache(TerminalCommandCache.CACHE_NAME);
            assertThat(cache).isNotNull();
            for (CommandStatus result : List.of(CommandStatus.SUCCEEDED, CommandStatus.FAILED)) {
                Created c = create(on.port(), "late-" + result.name());
                Instant routed = Instant.now().truncatedTo(ChronoUnit.MICROS);
                Instant due = routed.plus(1, ChronoUnit.MICROS);
                dispatcher.createAttempt(c.id(), "gw-a", c.generation(), routed, due);
                dispatcher.markDispatched(new DispatchReceipt(c.id(), c.device(), "gw-a", c.generation()), routed);
                var delivery = dispatcher.claimOutbox(1000).stream()
                        .filter(item -> item.aggregateId().equals(c.id()) && item.kind().equals("command.delivery"))
                        .findFirst().orElseThrow();
                dispatcher.markOutboxPublished(delivery.id(), routed);
                int before = reads.get();
                read(on.port(), c.path(), CommandStatus.DISPATCHED, VIEW);
                Instant scanTime = Instant.now().truncatedTo(ChronoUnit.MICROS);
                assertThat(scanTime).isAfterOrEqualTo(due);
                var resolved = dispatcher.resolveAttemptDeadline(c.id(), 1, scanTime);
                assertThat(resolved.changed()).isTrue();
                assertThat(resolved.command().status()).isEqualTo(CommandStatus.ACK_TIMEOUT);
                read(on.port(), c.path(), CommandStatus.ACK_TIMEOUT, VIEW);
                read(on.port(), c.path(), CommandStatus.ACK_TIMEOUT, OP);
                assertThat(reads.get()).isEqualTo(before + 3);
                String detail = "late-" + result.name();
                String ack = """
                        {"device_id":"%s","gateway_id":"gw-a","session_generation":%d,"lease_epoch":%s,
                         "device_sequence":%s,"result":"%s","detail":"%s"}
                        """.formatted(c.device(), c.generation(), c.epoch(), c.sequence(), result.name(), detail);
                var acknowledged = RawHttp.post(on.port(), c.path() + "/ack", ack, INT);
                assertThat(acknowledged.status()).as(acknowledged.text()).isEqualTo(200);
                assertThat(acknowledged.text()).endsWith(",\"duplicate\":false}\n");
                var committed = dispatcher.getCommand(c.id());
                assertThat(committed.status()).isEqualTo(result);
                assertThat(committed.resultDetail()).isEqualTo(detail);
                assertThat(committed.updatedAt().toInstant()).isAfterOrEqualTo(scanTime);
                assertThat(cache.get(c.id())).as("ACK must leave the first terminal GET cold").isNull();
                var first = read(on.port(), c.path(), result, VIEW);
                assertThat(first.text()).isEqualTo(GoJson.write(committed) + "\n");
                assertThat(reads.get()).isEqualTo(before + 4);
                assertThat(read(on.port(), c.path(), result, OP).body()).isEqualTo(first.body());
                assertThat(reads.get()).isEqualTo(before + 4);
            }
        }
    }
}
