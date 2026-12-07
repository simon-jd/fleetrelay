package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.testsupport.PostgresFixture;
import java.io.OutputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/**
 * Live JVM: cancel the first ping while a filler's startup is pending. The parent sees every frontend EOF before it
 * lets the child exit. An extra held socket and an inline close are the controls.
 */
@Timeout(180)
class OpenCancelIT {

    @Test
    void firstPingCancelEndsPeersWhileTheJvmIsAlive() throws Exception {
        Outcome outcome = run(false, null);
        assertThat(outcome.joinedLive).isTrue();
        assertThat(outcome.exit).isZero();
        assertThat(outcome.log).contains("opener interrupted=true");
        assertThat(outcome.log).contains("connector tasks=0, holder tokens=0");
        assertThat(outcome.log).doesNotContain("Interrupted during closing");
        assertThat(outcome.workers).isZero();
    }

    @Test
    void anExtraSocketMakesTheLiveEofWaitTimeOut() throws Exception {
        Outcome outcome = run(true, null);
        assertThatThrownBy(() -> assertThat(outcome.joinedLive).as("live EOF").isTrue())
                .isInstanceOf(AssertionError.class);
        assertThat(outcome.childAliveAtDeadline).isTrue();
    }

    @Test
    void inlineCloseLeavesHikariWorkers() throws Exception {
        Outcome outcome = run(false, "-Dfleetrelay.store.inline-close=true");
        assertThat(outcome.exit).isZero();
        assertThat(outcome.log).contains("opener interrupted=true");
        assertThat(outcome.log).contains("connector tasks=0, holder tokens=0");
        assertThat(outcome.log).contains("JVM-LIVE-ACK");
        assertThat(outcome.workers).isNotNegative();
        assertThatThrownBy(() -> assertThat(outcome.workers).as("Hikari workers").isZero())
                .isInstanceOf(AssertionError.class);
        assertThat(outcome.log).contains("inline-hold accepted=true released=left");
    }

    private static Outcome run(boolean holdExtra, String opt) throws Exception {
        Path dir = Path.of("target", "open-cancel");
        Files.createDirectories(dir);
        Path log = dir.resolve("child-" + holdExtra + "-" + (opt == null ? "on" : "inline") + ".log");
        Path dump = dir.resolve("child-" + holdExtra + "-" + (opt == null ? "on" : "inline") + ".threads");
        Files.deleteIfExists(log);
        Files.deleteIfExists(dump);
        try (PostgresFixture pg = PostgresFixture.open();
                PingFreezeProxy proxy = PingFreezeProxy.open(pg.dsn, holdExtra)) {
            String url = StoreHalfOpenIT.retarget(pg.dsn, proxy.port());
            url = url + (url.contains("?") ? "&" : "?") + "sslmode=disable&pool_min_conns=3&pool_max_conns=3";
            String java = Path.of(System.getProperty("java.home"), "bin", "java").toString();
            ProcessBuilder builder = new ProcessBuilder(java, "-cp", System.getProperty("java.class.path"),
                    "dev.fleetrelay.store.OpenCancelHarness", dump.toAbsolutePath().toString());
            builder.command().addAll(1, TestThreads.forwardedProperty());
            if (opt != null) {
                // The inline child reads the caller's pool local. That walker is in java.base.
                builder.command().add(1, "--add-opens=java.base/java.lang=ALL-UNNAMED");
                builder.command().add(1, opt);
            }
            builder.environment().put("DATABASE_URL", url);
            builder.redirectErrorStream(true);
            builder.redirectOutput(log.toFile());
            Process child = builder.start();
            try {
                long ready = System.nanoTime() + Duration.ofSeconds(20).toNanos();
                while (System.nanoTime() < ready && !proxy.pingAndFill()) {
                    if (!child.isAlive()) {
                        throw new AssertionError("child exited early\n" + Files.readString(log));
                    }
                    Thread.sleep(20);
                }
                assertThat(proxy.pingAndFill()).as("ping and fill\n%s", Files.readString(log)).isTrue();
                OutputStream stdin = child.getOutputStream();
                stdin.write(1);
                stdin.flush();
                boolean live = waitLive(child, proxy, log, Duration.ofSeconds(6));
                Integer exit = null;
                if (!holdExtra) {
                    stdin.write(2);
                    stdin.flush();
                    if (!child.waitFor(12, TimeUnit.SECONDS)) {
                        throw new AssertionError("child did not exit\n" + Files.readString(log));
                    }
                    exit = child.exitValue();
                }
                int workers = Files.exists(dump) ? countWorkers(dump) : -1;
                return new Outcome(live, child.isAlive(), exit == null ? -1 : exit, workers,
                        Files.readString(log));
            } finally {
                if (child.isAlive()) {
                    child.destroyForcibly();
                    child.waitFor(5, TimeUnit.SECONDS);
                }
            }
        }
    }

    private static boolean waitLive(Process child, PingFreezeProxy proxy, Path log, Duration bound) throws Exception {
        long deadline = System.nanoTime() + bound.toNanos();
        while (System.nanoTime() < deadline) {
            String text = Files.exists(log) ? Files.readString(log) : "";
            if (text.contains("JVM-LIVE-ACK") && proxy.allEof() && child.isAlive()) {
                return true;
            }
            if (!child.isAlive() && !text.contains("JVM-LIVE-ACK")) {
                return false;
            }
            Thread.sleep(15);
        }
        return false;
    }

    private static int countWorkers(Path dump) throws Exception {
        int count = 0;
        for (String line : Files.readAllLines(dump)) {
            if (line.contains("\"fleetrelay-pg-worker\"")) {
                count++;
            }
        }
        return count;
    }

    private record Outcome(boolean joinedLive, boolean childAliveAtDeadline, int exit, int workers, String log) {}
}
