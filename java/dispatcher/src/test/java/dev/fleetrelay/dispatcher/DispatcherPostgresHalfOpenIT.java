package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.dispatcher.HalfOpenRig.Binary;
import dev.fleetrelay.dispatcher.PgPathProxy.HeldSocket;
import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.ManagedProcess;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInfo;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.parallel.ResourceLock;

/**
 * I3 at process level. A running dispatcher whose pooled PostgreSQL path freezes detects it within Go's batch bound,
 * keeps leadership, health and its process, publishes nothing, and drains the outbox once the path heals. The leader
 * pair is found by its {@code pg_try_advisory_lock} mark and exempt from every fault here. Both binaries recover from
 * a freeze without the new store bounds as well (Go's deadlines through {@code Ctx}); the hole case needs the login
 * bound. The duplicate-publication window is not narrowed: a failed confirmation keeps its envelope and id, so only
 * presence in the stream is checked.
 *
 * <p>Timings go to {@code target/it-evidence/P3-3-DispatcherPostgresHalfOpenIT.tsv}. Saved negative controls set
 * {@value HalfOpenRig#JAVA_OPTS_ENV}, appended to the Java dispatcher's JVM options, for example
 * {@code -Dfleetrelay.store.login-bound-ms=0 -Dfleetrelay.store.call-bound-ms=0 -Dfleetrelay.store.read-bound-ms=0}.
 */
@Timeout(420)
@ResourceLock("fleetrelay-dispatcher-leadership")
class DispatcherPostgresHalfOpenIT {

    private static final Duration FREEZE = Duration.ofSeconds(20);
    /** Go's 15 s batch context, plus 2 s. */
    private static final Duration FIRST_WARNING_BOUND = Duration.ofSeconds(17);
    private static final Duration RECOVERY_BOUND = Duration.ofSeconds(20);
    /** Long enough for one held login to end at the 10 s login bound and the next to start inside the hole. */
    private static final Duration HOLE = Duration.ofSeconds(12);
    /** The 10 s login bound, plus 15 s. */
    private static final Duration HEAL_BOUND = Duration.ofSeconds(25);
    /** The 10 s login bound, plus 2 s. */
    private static final Duration HELD_CLOSE_BOUND = Duration.ofSeconds(12);

    private static HalfOpenRig.Evidence evidence;

    @BeforeAll
    static void evidenceFile() {
        evidence = new HalfOpenRig.Evidence(DispatcherPostgresHalfOpenIT.class);
    }

    @Test
    void freezeThenThaw(TestInfo info) throws Exception {
        String test = info.getTestMethod().orElseThrow().getName();
        HalfOpenRig.eachBinary(binary -> freezeThen(test, binary, false));
    }

    @Test
    void freezeThenCut(TestInfo info) throws Exception {
        String test = info.getTestMethod().orElseThrow().getName();
        HalfOpenRig.eachBinary(binary -> freezeThen(test, binary, true));
    }

    /**
     * Java only. Go's pool connects with {@code connect_timeout} or 2 min ({@code pgxpool/pool.go:269-272}), so a
     * held login stalls a Go replacement that long; recorded from code and P2-3's measurements, not run here.
     */
    @Test
    void holeThenHealOldStayDead(TestInfo info) throws Exception {
        String test = info.getTestMethod().orElseThrow().getName();
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start();
                PgPathProxy proxy = PgPathProxy.open(HalfOpenRig.upstream(db.dsn))) {
            int port = FreePort.ephemeral();
            ManagedProcess process = HalfOpenRig.start(Binary.JAVA, HalfOpenRig.viaProxy(db.dsn, proxy),
                    redis.address, port);
            try {
                List<Integer> holders = HalfOpenRig.leading(db, redis, proxy, process, port);
                Instant holeAt = Instant.now();
                proxy.silentNew();
                long killed = HalfOpenRig.terminateAllBut(db, holders.get(0));
                assertThat(killed).as("pool backends terminated").isPositive();
                List<String> rows = HalfOpenRig.seed(db, "hole", 4);
                HalfOpenRig.sleepUntil(holeAt.plus(HOLE));
                Instant healAt = Instant.now();
                proxy.forward();
                List<HeldSocket> inHole = proxy.heldSockets();
                evidence.recorded(test, Binary.JAVA, "held_in_hole", inHole.size());
                assertThat(inHole).as("logins into the hole").isNotEmpty();
                Instant drained = HalfOpenRig.awaitDelivered(db, redis, rows, process, healAt.plus(HEAL_BOUND));
                evidence.row(test, Binary.JAVA, "drain_ms", HalfOpenRig.ms(healAt, drained), HEAL_BOUND);
                assertThat(HalfOpenRig.lockHolders(db)).isEqualTo(holders);

                // Held clients stay silent after the heal; each ends at the client's login bound.
                Instant lastAccept = inHole.stream().map(HeldSocket::acceptedAt).max(Instant::compareTo).orElseThrow();
                HalfOpenRig.sleepUntil(lastAccept.plus(HELD_CLOSE_BOUND));
                List<HeldSocket> held = proxy.heldSockets();
                assertThat(held).as("clients held after the heal").hasSameSizeAs(inHole);
                long worst = HalfOpenRig.worstClose(held);
                evidence.row(test, Binary.JAVA, "held_close_ms", worst, HELD_CLOSE_BOUND);
                assertThat(held).allSatisfy(h -> assertThat(h.closedAt()).as("client close of %s", h).isNotNull());
                assertThat(worst).as("held socket closed after its accept, ms").isLessThanOrEqualTo(
                        HELD_CLOSE_BOUND.toMillis());
            } finally {
                HalfOpenRig.stop(process);
            }
        }
    }

    private void freezeThen(String test, Binary binary, boolean cut) throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start();
                PgPathProxy proxy = PgPathProxy.open(HalfOpenRig.upstream(db.dsn))) {
            int port = FreePort.ephemeral();
            ManagedProcess process = HalfOpenRig.start(binary, HalfOpenRig.viaProxy(db.dsn, proxy), redis.address,
                    port);
            try {
                List<Integer> holders = HalfOpenRig.leading(db, redis, proxy, process, port);
                long streamBefore = redis.probe.xlen(RedisKeys.FLEET_EVENTS);
                int logFrom = HalfOpenRig.logLength(process);
                Instant frozenAt = Instant.now();
                proxy.freezeAll(true);
                List<String> rows = HalfOpenRig.seed(db, "frozen", 4);
                List<String> problems = new ArrayList<>();
                for (int second = 1; second <= FREEZE.toSeconds(); second++) {
                    HalfOpenRig.sleepUntil(frozenAt.plusSeconds(second));
                    if (!process.alive()) {
                        problems.add(second + " s: process exited");
                        break;
                    }
                    int health = HalfOpenRig.status(port, "/healthz");
                    if (health != 200) {
                        problems.add(second + " s: /healthz " + health);
                    }
                }
                assertThat(problems).as("during the freeze: %s\n%s", problems, Support.tail(process)).isEmpty();
                assertThat(HalfOpenRig.firstLine(process, logFrom, List.of(HalfOpenRig.LOST))).isEmpty();
                assertThat(HalfOpenRig.lockHolders(db)).as("lock holder during the freeze").isEqualTo(holders);
                Optional<String> warning = HalfOpenRig.firstLine(process, logFrom, HalfOpenRig.STORE_WARNINGS);
                assertThat(warning).as("store failure logged during the freeze\n%s", Support.tail(process))
                        .isPresent();
                Instant warnedAt = HalfOpenRig.lineTime(warning.get()).orElseThrow();
                long warningMs = HalfOpenRig.ms(frozenAt, warnedAt);
                evidence.row(test, binary, "first_warning_ms", warningMs, FIRST_WARNING_BOUND);
                assertThat(warningMs).as("first store warning after the freeze, ms").isLessThanOrEqualTo(
                        FIRST_WARNING_BOUND.toMillis());
                assertThat(HalfOpenRig.published(db, rows)).as("published during the freeze").isEmpty();
                assertThat(redis.probe.xlen(RedisKeys.FLEET_EVENTS)).as("stream entries during the freeze")
                        .isEqualTo(streamBefore);

                Instant healAt = Instant.now();
                if (cut) {
                    // The leader pair is exempt from every fault in this class, the cut included.
                    proxy.cut(true);
                } else {
                    proxy.thaw();
                }
                Instant drained = HalfOpenRig.awaitDelivered(db, redis, rows, process, healAt.plus(RECOVERY_BOUND));
                evidence.row(test, binary, "drain_ms", HalfOpenRig.ms(healAt, drained), RECOVERY_BOUND);
                assertThat(HalfOpenRig.lockHolders(db)).as("lock holder after the heal").isEqualTo(holders);
            } finally {
                HalfOpenRig.stop(process);
            }
        }
    }
}
