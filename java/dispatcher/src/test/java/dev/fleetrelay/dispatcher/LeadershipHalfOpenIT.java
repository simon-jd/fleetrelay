package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.dispatcher.HalfOpenRig.Binary;
import dev.fleetrelay.dispatcher.PgPathProxy.EventKind;
import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.ManagedProcess;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Optional;
import java.util.OptionalInt;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInfo;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.parallel.ResourceLock;

/**
 * I2 at process level. A frozen leadership path ends leadership within Go's 2 s check on both binaries, the frozen
 * backend keeps the lock until its connection is cut, and a successor then takes over. A TRY_LOCK that freezes ends
 * the Java dispatcher within the leadership read bound. The Java dispatcher runs with {@code pool_max_conns=1} and
 * still publishes while it leads, so its lock is not on the pool's connection.
 *
 * <p>Timings go to {@code target/it-evidence/P3-3-LeadershipHalfOpenIT.tsv}. Saved negative controls set
 * {@value HalfOpenRig#JAVA_OPTS_ENV}, appended to the Java dispatcher's JVM options, for example
 * {@code -Dfleetrelay.store.leader-read-bound-ms=0}.
 */
@Timeout(420)
@ResourceLock("fleetrelay-dispatcher-leadership")
class LeadershipHalfOpenIT {

    /** Go's 2 s check context, plus 1.5 s. */
    private static final Duration LOST_BOUND = Duration.ofMillis(3500);
    /** Go's deferred pool close can wait on an {@code asyncClose} of up to 15 s. */
    private static final Duration EXIT_BOUND = Duration.ofSeconds(40);
    private static final Duration RELEASE_BOUND = Duration.ofSeconds(5);
    private static final Duration SUCCESSOR_BOUND = Duration.ofSeconds(30);
    /** The 2 s leadership read bound, plus 3 s. */
    private static final Duration ACQUIRE_EXIT_BOUND = Duration.ofSeconds(5);

    private static HalfOpenRig.Evidence evidence;

    @BeforeAll
    static void evidenceFile() {
        evidence = new HalfOpenRig.Evidence(LeadershipHalfOpenIT.class);
    }

    @Test
    void frozenPathEndsLeadershipAndASuccessorTakesOver(TestInfo info) throws Exception {
        String test = info.getTestMethod().orElseThrow().getName();
        HalfOpenRig.eachBinary(binary -> frozenPath(test, binary));
    }

    /**
     * Java only. Go acquires under its signal context alone ({@code cmd/dispatcher/main.go:36}, no deadline), so a
     * frozen TRY_LOCK keeps the Go process waiting until it is signalled; not run here.
     */
    @Test
    void acquisitionFreezeExitsWithinTheReadBound(TestInfo info) throws Exception {
        String test = info.getTestMethod().orElseThrow().getName();
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start();
                PgPathProxy proxy = PgPathProxy.open(HalfOpenRig.upstream(db.dsn))) {
            proxy.freezeOnPattern(PgPathProxy.LEADER_PATTERN);
            ManagedProcess process = HalfOpenRig.start(Binary.JAVA, dsn(Binary.JAVA, HalfOpenRig.viaProxy(db.dsn,
                    proxy)), redis.address, FreePort.ephemeral());
            try {
                HalfOpenRig.await(Instant.now().plusSeconds(30),
                        () -> proxy.firstEvent(EventKind.MARK).isPresent() || !process.alive());
                Instant marked = proxy.firstEvent(EventKind.MARK).orElseThrow(
                        () -> new AssertionError("TRY_LOCK never reached the proxy\n" + Support.tail(process)));
                assertThat(proxy.firstEvent(EventKind.PATTERN_FREEZE)).isPresent();
                OptionalInt code = HalfOpenRig.awaitExit(process, marked.plus(ACQUIRE_EXIT_BOUND));
                long exitMs = HalfOpenRig.ms(marked, Instant.now());
                evidence.row(test, Binary.JAVA, "exit_ms", exitMs, ACQUIRE_EXIT_BOUND);
                assertThat(code).as("exit within %s of the TRY_LOCK freeze\n%s", ACQUIRE_EXIT_BOUND,
                        Support.tail(process)).isPresent();
                assertThat(code.getAsInt()).isEqualTo(1);
                assertThat(Support.tail(process)).contains("\"msg\":\"acquire dispatcher leadership\"");
            } finally {
                HalfOpenRig.stop(process);
            }
        }
    }

    private void frozenPath(String test, Binary binary) throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start();
                PgPathProxy proxy = PgPathProxy.open(HalfOpenRig.upstream(db.dsn))) {
            int port = FreePort.ephemeral();
            ManagedProcess leader = HalfOpenRig.start(binary, dsn(binary, HalfOpenRig.viaProxy(db.dsn, proxy)),
                    redis.address, port);
            List<Integer> holders;
            List<String> frozenRows;
            try {
                holders = HalfOpenRig.leading(db, redis, proxy, leader, port);

                int logFrom = HalfOpenRig.logLength(leader);
                Instant frozenAt = Instant.now();
                proxy.freezeAll(false);
                frozenRows = HalfOpenRig.seed(db, "frozen", 4);
                Optional<Instant> lost = HalfOpenRig.awaitLine(leader, logFrom, List.of(HalfOpenRig.LOST),
                        frozenAt.plus(LOST_BOUND).plusSeconds(2));
                assertThat(lost).as("\"%s\" after the freeze\n%s", HalfOpenRig.LOST, Support.tail(leader))
                        .isPresent();
                long lostMs = HalfOpenRig.ms(frozenAt, lost.get());
                evidence.row(test, binary, "lost_ms", lostMs, LOST_BOUND);
                assertThat(lostMs).as("leadership lost after the freeze, ms").isLessThanOrEqualTo(
                        LOST_BOUND.toMillis());

                OptionalInt code = HalfOpenRig.awaitExit(leader, frozenAt.plus(EXIT_BOUND));
                long exitMs = HalfOpenRig.ms(frozenAt, Instant.now());
                evidence.row(test, binary, "exit_ms", exitMs, EXIT_BOUND);
                assertThat(code).as("exit within %s of the freeze\n%s", EXIT_BOUND, Support.tail(leader))
                        .isPresent();
                assertThat(code.getAsInt()).isZero();

                // The process is gone, the path still frozen: PostgreSQL has not seen the connection end.
                assertThat(HalfOpenRig.lockHolders(db)).as("lock holder while frozen").isEqualTo(holders);
                assertThat(HalfOpenRig.published(db, frozenRows)).as("published rows seeded during the freeze")
                        .isEmpty();
                assertThat(HalfOpenRig.inStream(redis.probe, frozenRows)).isEmpty();

                Instant cutAt = Instant.now();
                proxy.cut();
                Optional<Instant> released = HalfOpenRig.await(cutAt.plus(RELEASE_BOUND),
                        () -> HalfOpenRig.lockHolders(db).isEmpty());
                long releaseMs = HalfOpenRig.ms(cutAt, released.orElse(Instant.now()));
                evidence.row(test, binary, "release_ms", releaseMs, RELEASE_BOUND);
                assertThat(released).as("lock released within %s of the cut: %s", RELEASE_BOUND,
                        HalfOpenRig.lockHolders(db)).isPresent();
            } finally {
                HalfOpenRig.stop(leader);
            }

            int successorPort = FreePort.ephemeral();
            Instant startedAt = Instant.now();
            ManagedProcess successor = HalfOpenRig.start(binary, dsn(binary, db.dsn), redis.address, successorPort);
            try {
                Instant drained = HalfOpenRig.awaitDelivered(db, redis, frozenRows, successor,
                        startedAt.plus(SUCCESSOR_BOUND));
                evidence.row(test, binary, "successor_drain_ms", HalfOpenRig.ms(startedAt, drained), SUCCESSOR_BOUND);
                assertThat(HalfOpenRig.lockHolders(db)).as("successor lock holder").hasSize(1)
                        .doesNotContainAnyElementsOf(holders);
                assertThat(successor.stop(Duration.ofSeconds(10))).isZero();
            } finally {
                HalfOpenRig.stop(successor);
            }
        }
    }

    /** The Java dispatcher runs with one pooled connection, so the lock cannot sit on the pool's connection. */
    private static String dsn(Binary binary, String base) {
        return binary == Binary.JAVA ? HalfOpenRig.poolMax(base, 1) : base;
    }
}
