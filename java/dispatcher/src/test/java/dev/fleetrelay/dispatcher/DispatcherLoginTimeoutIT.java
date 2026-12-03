package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.dispatcher.HalfOpenRig.Binary;
import dev.fleetrelay.dispatcher.PgPathProxy.EventKind;
import dev.fleetrelay.dispatcher.PgPathProxy.HeldSocket;
import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.ManagedProcess;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Optional;
import java.util.OptionalInt;
import java.util.Set;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInfo;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.parallel.ResourceLock;

/**
 * I4 at process level, Java dispatcher. Logins into a PostgreSQL address that accepts and never answers end at the
 * 10 s login bound and leave no connect thread or socket in the process (counted from its {@code /proc} entries); the
 * dispatcher keeps serving and drains once the address answers. Started against such an address it exits 1 at the
 * login bound, and a new process starts once the address answers.
 *
 * <p>Timings go to {@code target/it-evidence/P3-3-DispatcherLoginTimeoutIT.tsv}. Saved negative controls set
 * {@value HalfOpenRig#JAVA_OPTS_ENV}, appended to the Java dispatcher's JVM options, for example
 * {@code -Dfleetrelay.store.connect-executor=driver}.
 */
@Timeout(420)
@ResourceLock("fleetrelay-dispatcher-leadership")
class DispatcherLoginTimeoutIT {

    private static final Duration SILENT = Duration.ofSeconds(35);
    /** The leader's socket plus one login in progress: Hikari's adder opens one connection at a time. */
    private static final int ESTABLISHED_BOUND = 2;
    /** The 10 s login bound, plus 2 s. */
    private static final Duration HELD_CLOSE_BOUND = Duration.ofSeconds(12);
    /** The 10 s login bound, plus 15 s. */
    private static final Duration HEAL_BOUND = Duration.ofSeconds(25);
    /** The 10 s login bound, plus 5 s. */
    private static final Duration STARTUP_EXIT_BOUND = Duration.ofSeconds(15);
    private static final Duration PUBLISH_BOUND = Duration.ofSeconds(20);

    private static HalfOpenRig.Evidence evidence;

    @BeforeAll
    static void evidenceFile() {
        evidence = new HalfOpenRig.Evidence(DispatcherLoginTimeoutIT.class);
    }

    @Test
    void silentLoginsEndAtTheBoundAndLeakNothing(TestInfo info) throws Exception {
        String test = info.getTestMethod().orElseThrow().getName();
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start();
                PgPathProxy proxy = PgPathProxy.open(HalfOpenRig.upstream(db.dsn))) {
            int port = FreePort.ephemeral();
            ManagedProcess process = HalfOpenRig.start(Binary.JAVA, HalfOpenRig.viaProxy(db.dsn, proxy),
                    redis.address, port);
            try {
                List<Integer> holders = HalfOpenRig.leading(db, redis, proxy, process, port);
                long pid = process.pid();
                assertThat(ProcStats.comm(pid)).as("the launcher execs the JVM").isEqualTo("java");
                int logFrom = HalfOpenRig.logLength(process);
                Instant silentAt = Instant.now();
                proxy.silentNew();
                long killed = HalfOpenRig.terminateAllBut(db, holders.get(0));
                assertThat(killed).as("pool backends terminated").isPositive();
                List<String> rows = HalfOpenRig.seed(db, "silent", 4);

                List<String> problems = new ArrayList<>();
                Set<Integer> lateHeld = new HashSet<>();
                int maxEstablished = 0;
                int maxConnectThreads = 0;
                int maxThreads = 0;
                for (int second = 1; second <= SILENT.toSeconds(); second++) {
                    HalfOpenRig.sleepUntil(silentAt.plusSeconds(second));
                    if (!process.alive()) {
                        problems.add(second + " s: process exited");
                        break;
                    }
                    int health = HalfOpenRig.status(port, "/healthz");
                    ProcStats.Sample sample = ProcStats.sample(pid, proxy.port());
                    maxEstablished = Math.max(maxEstablished, sample.established());
                    maxConnectThreads = Math.max(maxConnectThreads, sample.pgjdbcConnectThreads());
                    maxThreads = Math.max(maxThreads, sample.threads());
                    if (health != 200) {
                        problems.add(second + " s: /healthz " + health);
                    }
                    if (sample.pgjdbcConnectThreads() > 0) {
                        problems.add(second + " s: " + sample.pgjdbcConnectThreads() + " \""
                                + ProcStats.PGJDBC_CONNECT_COMM + "\" threads");
                    }
                    if (sample.established() > ESTABLISHED_BOUND) {
                        problems.add(second + " s: sockets to the proxy " + sample.sockets());
                    }
                    for (HeldSocket h : late(proxy.heldSockets(), sample.at())) {
                        if (lateHeld.add(h.clientPort())) {
                            problems.add(second + " s: held socket not closed in time " + h);
                        }
                    }
                }
                List<HeldSocket> held = proxy.heldSockets();
                evidence.row(test, Binary.JAVA, "max_established", maxEstablished, ESTABLISHED_BOUND);
                evidence.row(test, Binary.JAVA, "max_pgjdbc_connect_threads", maxConnectThreads, 0);
                evidence.recorded(test, Binary.JAVA, "max_threads", maxThreads);
                evidence.recorded(test, Binary.JAVA, "held_sockets", held.size());
                assertThat(problems).as("while logins go into the silent address: %s\n%s", problems,
                        Support.tail(process)).isEmpty();
                assertThat(held).as("logins kept going into the silent address").hasSizeGreaterThanOrEqualTo(2);
                assertThat(HalfOpenRig.firstLine(process, logFrom, HalfOpenRig.STORE_WARNINGS))
                        .as("store failures logged\n%s", Support.tail(process)).isPresent();
                assertThat(HalfOpenRig.lockHolders(db)).isEqualTo(holders);

                Instant healAt = Instant.now();
                proxy.forward();
                List<HeldSocket> heldAtHeal = proxy.heldSockets();
                Optional<Instant> healed = HalfOpenRig.await(healAt.plus(HEAL_BOUND),
                        () -> HalfOpenRig.delivered(db, redis, rows) && HalfOpenRig.status(port, "/readyz") == 200);
                evidence.row(test, Binary.JAVA, "drain_ms", HalfOpenRig.ms(healAt, healed.orElse(Instant.now())),
                        HEAL_BOUND);
                assertThat(healed).as("drained and ready within %s of forward: unpublished %d\n%s", HEAL_BOUND,
                        db.unpublished(), Support.tail(process)).isPresent();

                Instant lastAccept = heldAtHeal.stream().map(HeldSocket::acceptedAt).max(Instant::compareTo)
                        .orElseThrow();
                HalfOpenRig.sleepUntil(lastAccept.plus(HELD_CLOSE_BOUND));
                held = proxy.heldSockets();
                long worst = HalfOpenRig.worstClose(held);
                evidence.row(test, Binary.JAVA, "held_close_ms", worst, HELD_CLOSE_BOUND);
                assertThat(held).as("no client held after forward").hasSameSizeAs(heldAtHeal);
                assertThat(late(held, Instant.now())).as("held sockets the client did not close in time").isEmpty();
            } finally {
                HalfOpenRig.stop(process);
            }
        }
    }

    /**
     * Measured from the proxy's first accept, where the login starts: JVM start-up is not part of the login bound
     * and is recorded only.
     */
    @Test
    void startupAgainstASilentAddressExitsAtTheLoginBoundAndStartsOnceReachable(TestInfo info) throws Exception {
        String test = info.getTestMethod().orElseThrow().getName();
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start();
                PgPathProxy proxy = PgPathProxy.open(HalfOpenRig.upstream(db.dsn))) {
            proxy.silentNew();
            String dsn = HalfOpenRig.viaProxy(db.dsn, proxy);
            Instant startedAt = Instant.now();
            ManagedProcess first = HalfOpenRig.start(Binary.JAVA, dsn, redis.address, FreePort.ephemeral());
            try {
                HalfOpenRig.await(startedAt.plusSeconds(30),
                        () -> proxy.firstEvent(EventKind.ACCEPT).isPresent() || !first.alive());
                Instant accepted = proxy.firstEvent(EventKind.ACCEPT).orElseThrow(
                        () -> new AssertionError("no connection to the address\n" + Support.tail(first)));
                OptionalInt code = HalfOpenRig.awaitExit(first, accepted.plus(STARTUP_EXIT_BOUND));
                Instant exited = Instant.now();
                evidence.row(test, Binary.JAVA, "exit_ms", HalfOpenRig.ms(accepted, exited), STARTUP_EXIT_BOUND);
                evidence.recorded(test, Binary.JAVA, "start_to_exit_ms", HalfOpenRig.ms(startedAt, exited));
                assertThat(code).as("exit within %s of the first accept\n%s", STARTUP_EXIT_BOUND,
                        Support.tail(first)).isPresent();
                assertThat(code.getAsInt()).isEqualTo(1);
                assertThat(Support.tail(first)).contains("\"msg\":\"postgres unavailable\"");
                HalfOpenRig.await(accepted.plus(HELD_CLOSE_BOUND),
                        () -> proxy.heldSockets().stream().allMatch(h -> h.closedAt() != null));
                List<HeldSocket> held = proxy.heldSockets();
                long worst = HalfOpenRig.worstClose(held);
                evidence.row(test, Binary.JAVA, "held_close_ms", worst, HELD_CLOSE_BOUND);
                assertThat(held).as("held logins").isNotEmpty();
                assertThat(late(held, Instant.now().plus(HELD_CLOSE_BOUND))).as("held sockets closed late")
                        .isEmpty();
            } finally {
                HalfOpenRig.stop(first);
            }

            proxy.forward();
            int port = FreePort.ephemeral();
            Instant restartedAt = Instant.now();
            ManagedProcess second = HalfOpenRig.start(Binary.JAVA, dsn, redis.address, port);
            try {
                HalfOpenRig.leading(db, redis, proxy, second, port);
                List<String> rows = HalfOpenRig.seed(db, "reachable", 4);
                Instant seededAt = Instant.now();
                Instant drained = HalfOpenRig.awaitDelivered(db, redis, rows, second, seededAt.plus(PUBLISH_BOUND));
                evidence.row(test, Binary.JAVA, "drain_ms", HalfOpenRig.ms(seededAt, drained), PUBLISH_BOUND);
                evidence.recorded(test, Binary.JAVA, "restart_to_drain_ms", HalfOpenRig.ms(restartedAt, drained));
                assertThat(second.stop(Duration.ofSeconds(10))).isZero();
            } finally {
                HalfOpenRig.stop(second);
            }
        }
    }

    /** Held sockets accepted more than the bound before {@code now} that the client did not close within it. */
    private static List<HeldSocket> late(List<HeldSocket> held, Instant now) {
        return held.stream()
                .filter(h -> !h.acceptedAt().plus(HELD_CLOSE_BOUND).isAfter(now))
                .filter(h -> h.closedAt() == null
                        || Duration.between(h.acceptedAt(), h.closedAt()).compareTo(HELD_CLOSE_BOUND) > 0)
                .toList();
    }
}
