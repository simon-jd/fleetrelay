package dev.fleetrelay.testsupport;

import static org.assertj.core.api.Assertions.assertThat;

import java.net.URI;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermission;
import java.time.Duration;
import java.util.Map;
import java.util.Set;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;

/** Exit code, log capture, HTTP 200 wait, and the SIGTERM-then-SIGKILL bound. */
class ManagedProcessTest {

    @Test
    @Timeout(15)
    void capturesBothStreamsAndTheExitCode(@TempDir Path dir) throws Exception {
        Path script = script(dir, """
                #!/bin/sh
                echo stdout-line
                echo stderr-line >&2
                exit 7
                """);
        try (ManagedProcess process = ManagedProcess.start(script, Map.of())) {
            process.awaitLogLine("stdout-line", Duration.ofSeconds(3));
            process.awaitLogLine("stderr-line", Duration.ofSeconds(3));
            process.close();
            assertThat(process.exitCode()).isEqualTo(7);
            assertThat(process.logFile()).startsWith(Path.of("target"));
            assertThat(Files.readString(process.logFile())).contains("stdout-line").contains("stderr-line");
        }
    }

    @Test
    @Timeout(15)
    void sigtermThenSigkillHonoursTheBound(@TempDir Path dir) throws Exception {
        Path script = script(dir, """
                #!/bin/sh
                exec python3 -c 'import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print("started", flush=True); time.sleep(60)'
                """);
        try (ManagedProcess process = ManagedProcess.start(script, Map.of())) {
            process.awaitLogLine("started", Duration.ofSeconds(3));
            long start = System.nanoTime();
            int code = process.stop(Duration.ofMillis(500));
            long elapsedMs = Duration.ofNanos(System.nanoTime() - start).toMillis();
            assertThat(process.alive()).isFalse();
            assertThat(code).isEqualTo(137);
            assertThat(elapsedMs).isGreaterThanOrEqualTo(450).isLessThan(4000);
        }
    }

    @Test
    @Timeout(15)
    void termExitsBeforeTheKillBound(@TempDir Path dir) throws Exception {
        Path script = script(dir, """
                #!/bin/sh
                exec python3 -c 'import signal,sys,time
                def stop(*_):
                    sys.exit(0)
                signal.signal(signal.SIGTERM, stop)
                print("ready", flush=True)
                time.sleep(60)'
                """);
        try (ManagedProcess process = ManagedProcess.start(script, Map.of())) {
            process.awaitLogLine("ready", Duration.ofSeconds(3));
            long start = System.nanoTime();
            int code = process.stop(Duration.ofSeconds(3));
            long elapsedMs = Duration.ofNanos(System.nanoTime() - start).toMillis();
            assertThat(code).isEqualTo(0);
            assertThat(elapsedMs).isLessThan(1500);
        }
    }

    @Test
    @Timeout(15)
    void waitsForHttp200(@TempDir Path dir) throws Exception {
        int port = FreePort.ephemeral();
        Path script = script(dir, """
                #!/bin/sh
                exec python3 -c 'from http.server import BaseHTTPRequestHandler, HTTPServer
                import os
                class H(BaseHTTPRequestHandler):
                    def do_GET(self):
                        self.send_response(200)
                        self.end_headers()
                    def log_message(self, fmt, *args):
                        pass
                HTTPServer(("127.0.0.1", int(os.environ["PORT"])), H).serve_forever()'
                """);
        try (ManagedProcess process = ManagedProcess.start(script, Map.of("PORT", Integer.toString(port)))) {
            process.awaitHttp200(URI.create("http://127.0.0.1:" + port + "/"), Duration.ofSeconds(5));
        }
    }

    private static Path script(Path dir, String body) throws Exception {
        Path script = dir.resolve("proc.sh");
        Files.writeString(script, body);
        Files.setPosixFilePermissions(script, Set.of(PosixFilePermission.OWNER_READ, PosixFilePermission.OWNER_WRITE,
                PosixFilePermission.OWNER_EXECUTE));
        return script;
    }
}
