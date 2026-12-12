package dev.fleetrelay.controlapi;

import static dev.fleetrelay.controlapi.ControlHttpContractTest.OP;
import static dev.fleetrelay.controlapi.ControlHttpContractTest.VIEW;
import static dev.fleetrelay.controlapi.DevicesTtlCacheTest.devices;
import static dev.fleetrelay.controlapi.DevicesTtlCacheTest.withTtl;
import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.store.PostgresStore;
import dev.fleetrelay.store.StoreThreads;
import dev.fleetrelay.store.ThreadModel;
import dev.fleetrelay.testsupport.PostgresFixture;
import dev.fleetrelay.testsupport.RedisFixture;
import io.lettuce.core.RedisClient;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.parallel.ResourceLock;
import org.junit.jupiter.api.parallel.Resources;

/** The device list cache over HTTP with PostgreSQL rows and Redis presence, next to a service without it. */
@ResourceLock(Resources.SYSTEM_PROPERTIES)
class DevicesTtlIT {
    private static final long SHORT_TTL_MS = 200;

    ThreadModel expectedMode() {
        return ThreadModel.VIRTUAL;
    }

    @Test
    void aListIsReusedForTheTtlAndThenReadFromPostgresAndRedisAgain() throws Exception {
        assertThat(StoreThreads.mode()).isEqualTo(expectedMode());
        String device = "ttl-a-" + UUID.randomUUID();
        String gateway = "gw-" + device;
        try (PostgresFixture pg = PostgresFixture.open(); RedisFixture redis = RedisFixture.open();
                PostgresStore store = PostgresStore.open(pg.dsn);
                RedisPresence presence = new RedisPresence(redis.address);
                RedisClient client = RedisClient.create("redis://" + redis.address);
                var connection = client.connect();
                var kept = withTtl("600000", () -> RawHttp.start(store, presence));
                var brief = withTtl(Long.toString(SHORT_TTL_MS), () -> RawHttp.start(store, presence));
                var direct = withTtl(null, () -> RawHttp.start(store, presence))) {
            ControlHttpContractTest.register(direct.port(), device);
            connection.sync().set(RedisKeys.presence(device),
                    "{\"gateway_id\":\"" + gateway + "\",\"gateway_instance\":\"i-1\"}");
            connection.sync().set(RedisKeys.gatewayAlive(gateway), "i-1");

            String online = devices(direct.port(), VIEW);
            assertThat(online).contains("\"device_id\":\"" + device + "\"", "\"state\":\"ONLINE\"");
            assertThat(devices(kept.port(), VIEW)).isEqualTo(online);
            assertThat(devices(brief.port(), VIEW)).isEqualTo(online);
            long briefRead = System.nanoTime();

            connection.sync().del(RedisKeys.presence(device));
            ControlHttpContractTest.register(direct.port(), "ttl-b-" + UUID.randomUUID());
            String offline = devices(direct.port(), OP);
            assertThat(offline).contains("\"device_id\":\"ttl-b-").doesNotContain("ONLINE");
            assertThat(devices(kept.port(), OP)).isEqualTo(online);
            assertThat(RawHttp.get(kept.port(), "/v1/devices").status()).isEqualTo(403);

            long left = TimeUnit.MILLISECONDS.toNanos(SHORT_TTL_MS) - (System.nanoTime() - briefRead);
            if (left > 0) {
                TimeUnit.NANOSECONDS.sleep(left);
            }
            try (ExecutorService readers = Executors.newVirtualThreadPerTaskExecutor()) {
                List<Future<String>> bodies = new ArrayList<>();
                for (int i = 0; i < 16; i++) {
                    bodies.add(readers.submit(() -> devices(brief.port(), VIEW)));
                }
                for (Future<String> body : bodies) {
                    assertThat(body.get(10, TimeUnit.SECONDS)).isEqualTo(offline);
                }
            }
            assertThat(devices(kept.port(), VIEW)).isEqualTo(online);
        }
    }
}
