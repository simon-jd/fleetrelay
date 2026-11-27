package dev.fleetrelay.gateway;

import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.gateway.redis.GatewayRedis;
import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.RedisOps;
import io.lettuce.core.RedisCommandExecutionException;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ContextConfiguration;

/** G4. The alive key stays above 1500 ms while {@code XREADGROUP BLOCK} is in flight on its own connection. */
@SpringBootTest(classes = GatewayApplication.class, webEnvironment = SpringBootTest.WebEnvironment.DEFINED_PORT)
@ContextConfiguration(initializers = GatewayLivenessIT.Init.class)
@DirtiesContext(classMode = DirtiesContext.ClassMode.AFTER_CLASS)
@Timeout(60)
class GatewayLivenessIT {

    @Autowired GatewayRedis gatewayRedis;
    @Autowired GatewayEnvironment environment;
    @Autowired GatewayClaim claim;

    private RedisOps redis;

    public static class Init extends GatewayLab {
        public Init() {
            super("GatewayLivenessIT");
        }
    }

    @BeforeEach
    void open() {
        GatewayRedis.refreshFault = null;
        GatewayLab.awaitReady();
        redis = RedisOps.open(GatewayLab.current.redis.address);
    }

    @AfterEach
    void close() {
        GatewayRedis.refreshFault = null;
        if (redis != null) {
            redis.close();
        }
    }

    @Test
    void aliveTtlStaysAboveTheBlockFloor() throws Exception {
        Sample sample = sample(5000);
        assertTrue(sample.minPttl >= 1500, "min pttl " + sample.minPttl);
        assertTrue(sample.sawBlockedXread, "no blocked xreadgroup");
    }

    @Test
    void refreshFailureKeepsTheLoopAndTheKey() throws Exception {
        ListAppender<ILoggingEvent> logs = new ListAppender<>();
        logs.start();
        Logger logger = (Logger) LoggerFactory.getLogger(LivenessLoop.class);
        logger.addAppender(logs);
        try {
            GatewayRedis.refreshFault = () -> {
                throw new RedisCommandExecutionException("injected refresh failure");
            };
            GatewayLab.waitUntil(java.time.Duration.ofSeconds(5), () -> logs.list.stream()
                    .anyMatch(event -> event.getFormattedMessage().contains("refresh gateway liveness")), "warn");
            assertTrue(claim.liveness().thread().isAlive());
            String key = RedisKeys.gatewayAlive(environment.gatewayId());
            GatewayLab.waitUntil(java.time.Duration.ofSeconds(5), () -> redis.pttl(key) >= 2500, "ttl recovered");
            Sample sample = sample(2000);
            assertTrue(sample.minPttl >= 1500, "min pttl " + sample.minPttl);
            assertTrue(redis.pttl(key) >= 0, "alive key missing");
        } finally {
            logger.detachAppender(logs);
        }
    }

    private Sample sample(long millis) throws InterruptedException {
        String key = RedisKeys.gatewayAlive(environment.gatewayId());
        long shared = gatewayRedis.sharedClientId();
        long min = Long.MAX_VALUE;
        boolean blocked = false;
        long deadline = System.nanoTime() + java.time.Duration.ofMillis(millis).toNanos();
        while (System.nanoTime() < deadline) {
            long ttl = redis.pttl(key);
            min = Math.min(min, ttl);
            if (RedisOps.blockedXread(redis.clientList(), shared)) {
                blocked = true;
            }
            assertNotEquals(shared, -1L);
            Thread.sleep(100);
        }
        return new Sample(min, blocked);
    }

    private record Sample(long minPttl, boolean sawBlockedXread) {}
}
