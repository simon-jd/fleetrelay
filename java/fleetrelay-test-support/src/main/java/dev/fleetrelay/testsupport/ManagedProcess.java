package dev.fleetrelay.testsupport;

import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.time.Instant;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.TimeUnit;

/**
 * A child process started in its own session, with stdout and stderr appended to one file under {@code target/}.
 * {@link #stop(Duration)} sends SIGTERM to the process group and SIGKILL after the bound. {@link #close()} always
 * reaps the process.
 */
public final class ManagedProcess implements AutoCloseable {

    private static final Duration DEFAULT_GRACE = Duration.ofSeconds(10);

    private final Process process;
    private final Path logFile;
    private boolean reaped;
    private Integer exitCode;

    private ManagedProcess(Process process, Path logFile) {
        this.process = process;
        this.logFile = logFile;
    }

    public static ManagedProcess start(Path binary, Map<String, String> env) throws IOException {
        Path dir = Path.of("target", "managed-process");
        Files.createDirectories(dir);
        Path log = dir.resolve(UUID.randomUUID() + ".log");
        Files.writeString(log, "");
        ProcessBuilder builder = new ProcessBuilder("setsid", binary.toAbsolutePath().toString());
        builder.environment().putAll(env);
        builder.redirectErrorStream(true);
        builder.redirectOutput(ProcessBuilder.Redirect.appendTo(log.toFile()));
        return new ManagedProcess(builder.start(), log);
    }

    public Path logFile() {
        return logFile;
    }

    public long pid() {
        return process.pid();
    }

    public boolean alive() {
        return process.isAlive();
    }

    /** {@code null} until the process has been reaped. */
    public Integer exitCode() {
        return exitCode;
    }

    public void awaitLogLine(String line, Duration bound) {
        Instant deadline = Instant.now().plus(bound);
        while (Instant.now().isBefore(deadline)) {
            String text = readLog();
            if (text.contains(line)) {
                return;
            }
            if (!process.isAlive() && !readLog().contains(line)) {
                throw new IllegalStateException("process exited " + safeExit() + " before log line " + line
                        + "\n" + tail(text));
            }
            sleep(Duration.ofMillis(20));
        }
        throw new IllegalStateException("timed out waiting for log line " + line + "\n" + tail(readLog()));
    }

    public void awaitHttp200(URI url, Duration bound) {
        HttpClient client = HttpClient.newBuilder().connectTimeout(Duration.ofMillis(300)).build();
        HttpRequest request = HttpRequest.newBuilder(url).timeout(Duration.ofMillis(500)).GET().build();
        Instant deadline = Instant.now().plus(bound);
        String last = "no response";
        while (Instant.now().isBefore(deadline)) {
            try {
                HttpResponse<Void> response = client.send(request, HttpResponse.BodyHandlers.discarding());
                if (response.statusCode() == 200) {
                    return;
                }
                last = "HTTP " + response.statusCode();
            } catch (IOException e) {
                last = e.getClass().getSimpleName() + ": " + e.getMessage();
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                throw new IllegalStateException("interrupted waiting for " + url, e);
            }
            sleep(Duration.ofMillis(30));
        }
        throw new IllegalStateException("timed out waiting for HTTP 200 from " + url + " (" + last + ")");
    }

    /**
     * SIGTERM, then SIGKILL if the process group is still alive when {@code sigkillAfter} elapses. Returns the
     * exit code of the session leader.
     */
    public int stop(Duration sigkillAfter) {
        if (reaped) {
            return exitCode;
        }
        signal("TERM");
        boolean exited = waitFor(sigkillAfter);
        if (!exited) {
            signal("KILL");
            process.destroyForcibly();
            if (!waitFor(Duration.ofSeconds(5))) {
                throw new IllegalStateException("process " + process.pid() + " survived SIGKILL");
            }
        }
        exitCode = process.exitValue();
        reaped = true;
        return exitCode;
    }

    @Override
    public void close() {
        if (!reaped) {
            if (process.isAlive()) {
                stop(DEFAULT_GRACE);
            } else {
                exitCode = process.exitValue();
                reaped = true;
            }
        }
    }

    private boolean waitFor(Duration bound) {
        try {
            return process.waitFor(bound.toMillis(), TimeUnit.MILLISECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            signal("KILL");
            process.destroyForcibly();
            try {
                process.waitFor(5, TimeUnit.SECONDS);
            } catch (InterruptedException again) {
                Thread.currentThread().interrupt();
            }
            return !process.isAlive();
        }
    }

    private void signal(String name) {
        long pid = process.pid();
        boolean delivered = false;
        try {
            Process killer = new ProcessBuilder("kill", "-s", name, "--", "-" + pid).start();
            if (killer.waitFor(2, TimeUnit.SECONDS)) {
                delivered = killer.exitValue() == 0;
            }
        } catch (IOException ignored) {
            // the process may already be gone
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
        if (delivered) {
            // A second SIGTERM races a handler that is already exiting and becomes 128+15.
            return;
        }
        if ("TERM".equals(name)) {
            process.destroy();
        } else {
            process.destroyForcibly();
        }
    }

    private String readLog() {
        try {
            return Files.readString(logFile);
        } catch (IOException e) {
            return "";
        }
    }

    private int safeExit() {
        try {
            return process.exitValue();
        } catch (IllegalThreadStateException e) {
            return -1;
        }
    }

    private static String tail(String text) {
        if (text.length() <= 2000) {
            return text;
        }
        return text.substring(text.length() - 2000);
    }

    private static void sleep(Duration duration) {
        try {
            Thread.sleep(duration.toMillis());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("interrupted", e);
        }
    }
}
