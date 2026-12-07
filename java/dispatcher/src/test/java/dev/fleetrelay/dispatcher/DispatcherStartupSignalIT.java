package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.dispatcher.HalfOpenRig.Binary;
import dev.fleetrelay.dispatcher.StartupSignalProxy.Mode;
import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.ManagedProcess;
import java.time.Duration;
import java.time.Instant;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.parallel.ResourceLock;

/**
 * SIGTERM during dispatcher startup. The signal context cancels the open or the dedicated leadership acquire, the
 * process exits 1 with that stage's message, and every accepted frontend reaches EOF inside 1.5 s. The held-reply
 * case freezes PostgreSQL's DataRow after the advisory lock was really granted.
 */
@Timeout(600)
@ResourceLock("fleetrelay-dispatcher-leadership")
class DispatcherStartupSignalIT {

    private static final long SIGNAL_BOUND_NANOS = 1_500_000_000L;

    private static final String HOLDERS = """
            SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND granted
              AND database=(SELECT oid FROM pg_database WHERE datname=current_database()) AND objsubid=1
              AND classid=((hashtext('fleetrelay-dispatcher-v1')::bigint >> 32) & 4294967295)::oid
              AND objid=(hashtext('fleetrelay-dispatcher-v1')::bigint & 4294967295)::oid""";

    @Test
    void silentInitialLoginExitsOnTheSignal() throws Exception {
        HalfOpenRig.eachBinary(binary -> signalCase(binary, Mode.SILENT, "postgres unavailable"));
    }

    @Test
    void dedicatedLoginWithAFillExitsOnTheSignal() throws Exception {
        signalCase(Binary.JAVA, Mode.LOGIN_FILL, "acquire dispatcher leadership");
    }

    @Test
    void frozenTryLockWithASilentPeerExitsOnTheSignal() throws Exception {
        HalfOpenRig.eachBinary(binary -> signalCase(binary, Mode.FROZEN_LOCK, "acquire dispatcher leadership"));
    }

    @Test
    void heldReplyDropsTheGrantedLock() throws Exception {
        HalfOpenRig.eachBinary(this::heldReply);
    }

    /** Removing the startup Ctx leaves the silent open on the caller. It is still in that stage at 1.5 s. */
    @Test
    void withoutTheStartupContextTheSilentLoginMissesTheDeadline() throws Exception {
        try (PrivateDb db = PrivateDb.open();
                StartupSignalProxy proxy = StartupSignalProxy.open(Mode.SILENT, db.dsn)) {
            ManagedProcess process = start(Binary.JAVA, db.dsn, proxy, "-Dfleetrelay.dispatcher.startup-ctx=off");
            try {
                awaitReady(proxy, process);
                signalTerm(process);
                assertThatThrownBy(() -> exitedWithin(process, System.nanoTime()))
                        .isInstanceOf(AssertionError.class);
                assertThat(Support.tail(process)).doesNotContain("acquire dispatcher leadership");
            } finally {
                stop(process);
            }
        }
    }

    /**
     * The acquire is cancelled, so the stage is leadership, but pool creators are not interrupted. Hikari's close
     * then waits out the login bound and the process is still alive at 1.5 s.
     */
    @Test
    void withoutCreatorInterruptTheFillMissesTheDeadline() throws Exception {
        try (PrivateDb db = PrivateDb.open();
                StartupSignalProxy proxy = StartupSignalProxy.open(Mode.LOGIN_FILL, db.dsn)) {
            ManagedProcess process = start(Binary.JAVA, db.dsn, proxy,
                    "-Dfleetrelay.store.skip-creator-interrupt=true");
            try {
                awaitReady(proxy, process);
                signalTerm(process);
                assertThatThrownBy(() -> exitedWithin(process, System.nanoTime()))
                        .as("creator interrupt removed")
                        .isInstanceOf(AssertionError.class);
                assertThat(Support.tail(process)).contains("\"msg\":\"acquire dispatcher leadership\"");
            } finally {
                stop(process);
            }
        }
    }

    private void signalCase(Binary binary, Mode mode, String stage) throws Exception {
        try (PrivateDb db = PrivateDb.open();
                StartupSignalProxy proxy = StartupSignalProxy.open(mode, db.dsn)) {
            ManagedProcess process = start(binary, db.dsn, proxy, "");
            try {
                awaitReady(proxy, process);
                long start = System.nanoTime();
                signalTerm(process);
                exitedWithin(process, start);
                reap(process);
                assertThat(process.exitCode()).as("%s\n%s", binary.label, Support.tail(process)).isEqualTo(1);
                String log = Support.tail(process);
                assertThat(log).contains("\"msg\":\"" + stage + "\"");
                if (stage.equals("postgres unavailable")) {
                    assertThat(log).doesNotContain("acquire dispatcher leadership");
                } else {
                    assertThat(log).doesNotContain("\"msg\":\"postgres unavailable\"");
                }
                awaitEof(proxy);
            } finally {
                stop(process);
            }
        }
    }

    private void heldReply(Binary binary) throws Exception {
        try (PrivateDb db = PrivateDb.open();
                StartupSignalProxy proxy = StartupSignalProxy.open(Mode.HELD_REPLY, db.dsn)) {
            ManagedProcess process = start(binary, db.dsn, proxy, "");
            try {
                awaitReady(proxy, process);
                assertThat(awaitHolders(db, 1L)).as("%s holders before signal", binary.label).isEqualTo(1L);
                long start = System.nanoTime();
                signalTerm(process);
                exitedWithin(process, start);
                reap(process);
                assertThat(process.exitCode()).as("%s\n%s", binary.label, Support.tail(process)).isEqualTo(1);
                assertThat(Support.tail(process)).contains("\"msg\":\"acquire dispatcher leadership\"");
                awaitEof(proxy);
                assertThat(awaitHolders(db, 0L)).as("%s holders after eof", binary.label).isZero();
                Boolean acquired = db.jdbc.sql(
                        "SELECT pg_try_advisory_lock(hashtext('fleetrelay-dispatcher-v1'))")
                        .query(Boolean.class).single();
                assertThat(acquired).as("%s successor", binary.label).isTrue();
            } finally {
                stop(process);
            }
        }
    }

    private static ManagedProcess start(Binary binary, String dsn, StartupSignalProxy proxy, String javaOpts)
            throws Exception {
        String url = Support.retarget(dsn, "127.0.0.1", proxy.port());
        url = url + (url.contains("?") ? "&" : "?") + "pool_min_conns=3&pool_max_conns=3";
        Map<String, String> env = new HashMap<>();
        env.put("DATABASE_URL", url);
        env.put("REDIS_ADDR", "127.0.0.1:9");
        env.put("METRICS_ADDR", "127.0.0.1:" + FreePort.ephemeral());
        env.put("FLEETRELAY_JAVA_OPTS", binary == Binary.JAVA ? Support.withThreadOpts(javaOpts) : "");
        return ManagedProcess.start(binary.path(), env);
    }

    private static void awaitReady(StartupSignalProxy proxy, ManagedProcess process) {
        Instant until = Instant.now().plusSeconds(20);
        while (Instant.now().isBefore(until)) {
            if (!process.alive()) {
                process.close();
                throw new AssertionError("exited " + process.exitCode() + " before the stage was ready\n"
                        + Support.tail(process) + "\n" + rows(proxy));
            }
            if (proxy.ready()) {
                return;
            }
            Support.sleep(Duration.ofMillis(20));
        }
        throw new AssertionError("stage not ready\n" + rows(proxy) + "\n" + Support.tail(process));
    }

    /** Throws {@link AssertionError} when the process is still alive 1.5 s after {@code startNanos}. */
    private static void exitedWithin(ManagedProcess process, long startNanos) {
        while (process.alive() && System.nanoTime() - startNanos < SIGNAL_BOUND_NANOS) {
            Support.sleep(Duration.ofMillis(5));
        }
        long elapsedMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - startNanos);
        assertThat(process.alive()).as("exited within 1500 ms (observed %d ms)\n%s", elapsedMs,
                Support.tail(process)).isFalse();
        assertThat(elapsedMs).isLessThan(1500L);
    }

    private static void awaitEof(StartupSignalProxy proxy) {
        Instant until = Instant.now().plusSeconds(2);
        while (Instant.now().isBefore(until) && !proxy.allEof()) {
            Support.sleep(Duration.ofMillis(20));
        }
        assertThat(proxy.allEof()).as(rows(proxy)).isTrue();
    }

    private static long awaitHolders(PrivateDb db, long want) {
        Instant until = Instant.now().plusSeconds(2);
        long seen = holders(db);
        while (seen != want && Instant.now().isBefore(until)) {
            Support.sleep(Duration.ofMillis(20));
            seen = holders(db);
        }
        return seen;
    }

    private static long holders(PrivateDb db) {
        return db.jdbc.sql(HOLDERS).query(Long.class).single();
    }

    private static void signalTerm(ManagedProcess process) throws Exception {
        Process killer = new ProcessBuilder("kill", "-s", "TERM", "--", "-" + process.pid()).start();
        killer.waitFor();
    }

    private static void reap(ManagedProcess process) {
        if (process.exitCode() == null) {
            process.close();
        }
    }

    private static void stop(ManagedProcess process) {
        if (process.alive()) {
            process.stop(Duration.ofSeconds(2));
        } else if (process.exitCode() == null) {
            process.close();
        }
    }

    private static String rows(StartupSignalProxy proxy) {
        StringBuilder text = new StringBuilder();
        for (int i = 0; i < proxy.rows.size(); i++) {
            StartupSignalProxy.Row row = proxy.rows.get(i);
            text.append(i).append(":startup=").append(row.startup).append(",eof=").append(row.eof).append(' ');
        }
        return text.toString();
    }
}
