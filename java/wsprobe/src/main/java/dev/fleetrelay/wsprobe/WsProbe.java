package dev.fleetrelay.wsprobe;

import java.io.IOException;
import java.io.PrintStream;
import java.net.ConnectException;
import java.net.URI;
import java.time.Duration;
import java.time.Instant;
import java.util.concurrent.TimeoutException;

/**
 * Port of {@code tests/e2e/wsprobe/main.go}. Exit 0 when a terminal command status arrives. Exit 2 on a
 * mismatch, a read error, or the 30 second deadline. Arguments are ignored, as in Go.
 */
public final class WsProbe {

    static final String DEFAULT_URL = "ws://127.0.0.1:13000/ws";
    static final String ORIGIN = "http://localhost:3000";
    static final Duration TIMEOUT = Duration.ofSeconds(30);
    /** {@code coder/websocket} default read limit. wsprobe never calls {@code SetReadLimit}. */
    static final int READ_LIMIT = 32768;

    private final String url;
    private final NanoClock clock;
    private final ProbeIo io;
    private final PrintStream out;
    /** {@code System.nanoTime} at {@code run}, matching {@code context.WithTimeout}'s monotonic budget. */
    private final long startNanos;
    private final long budgetNanos;

    WsProbe(String url, NanoClock clock, ProbeIo io, PrintStream out, long startNanos) {
        this.url = url;
        this.clock = clock;
        this.io = io;
        this.out = out;
        this.startNanos = startNanos;
        this.budgetNanos = TIMEOUT.toNanos();
    }

    public static void main(String[] args) {
        System.exit(run(resolveUrl(System.getenv("WSPROBE_URL")), Instant::now, new JdkProbeIo(), System.out, System.err));
    }

    /** Unset or empty {@code WSPROBE_URL} keeps {@link #DEFAULT_URL}. */
    static String resolveUrl(String env) {
        if (env == null || env.isEmpty()) {
            return DEFAULT_URL;
        }
        return env;
    }

    static int run(String url, NanoClock clock, ProbeIo io, PrintStream out, PrintStream err) {
        try {
            new WsProbe(url, clock, io, out, System.nanoTime()).drive();
            return 0;
        } catch (ProbeFailure e) {
            err.println(e.getMessage());
            return 2;
        } catch (Throwable t) {
            String message = t.getMessage();
            err.println(message == null || message.isEmpty() ? t.toString() : message);
            return 2;
        }
    }

    private void drive() {
        try {
            try {
                io.connect(URI.create(url), ORIGIN, remaining());
            } catch (IOException e) {
                throw new ProbeFailure(dialFailure(url, e));
            }
            io.sendText(Messages.authenticate(), remaining());
            Inbound got = read();
            if (!"authenticated".equals(got.type)) {
                throw new ProbeFailure("missing authenticated response");
            }

            io.sendText(Messages.subscribe(), remaining());
            got = read();
            if (!"snapshot".equals(got.type)) {
                throw new ProbeFailure("missing snapshot response");
            }

            io.sendText(Messages.leaseAcquire(), remaining());
            got = read();
            if (!"lease.changed".equals(got.type)) {
                throw new ProbeFailure("missing lease.changed response");
            }
            String leaseId = Inbound.leaseId(got.payloadRaw);
            if (leaseId.isEmpty()) {
                throw new ProbeFailure("empty lease id");
            }

            Instant keyedAt = clock.instant();
            Instant expiresAt = clock.instant().plus(Duration.ofMinutes(1));
            io.sendText(
                    Messages.commandRequest(leaseId, "ws-e2e-" + Messages.unixNano(keyedAt), Messages.rfc3339NanoUtc(expiresAt)),
                    remaining());
            got = read();
            if (!"command.status".equals(got.type)) {
                throw new ProbeFailure("missing command.status response");
            }
            String commandId = Inbound.commandId(got.payloadRaw);
            String status = Inbound.commandStatus(got.payloadRaw);
            if (commandId.isEmpty()) {
                throw new ProbeFailure("empty command id");
            }
            out.print("command_id=" + commandId + " initial_status=" + status + "\n");

            while (true) {
                Inbound follow = read();
                if (!"command.status".equals(follow.type)) {
                    continue;
                }
                String currentId = Inbound.commandId(follow.payloadRaw);
                String current = Inbound.commandStatus(follow.payloadRaw);
                if (currentId.equals(commandId) && terminal(current)) {
                    out.print("ws_terminal_status=" + current + "\n");
                    return;
                }
            }
        } catch (TimeoutException e) {
            throw new ProbeFailure("context deadline exceeded");
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new ProbeFailure("context deadline exceeded");
        } catch (PeerClose e) {
            throw new ProbeFailure(e.getMessage());
        } catch (IOException e) {
            String message = e.getMessage();
            throw new ProbeFailure(message == null || message.isEmpty() ? e.toString() : message);
        } finally {
            io.close();
        }
    }

    private Inbound read() throws IOException, InterruptedException, TimeoutException {
        String text = io.receiveText(remaining());
        Inbound msg = Inbound.parse(text);
        out.print(msg.stdoutLine());
        return msg;
    }

    private Duration remaining() {
        return remaining(startNanos, budgetNanos, System.nanoTime());
    }

    /**
     * Time left in the 30s budget. {@code nowNanos - startNanos} is the monotonic elapsed time, including a
     * {@code nanoTime} wrap. A negative elapsed value is past the budget.
     */
    static Duration remaining(long startNanos, long budgetNanos, long nowNanos) {
        long elapsed = nowNanos - startNanos;
        if (elapsed < 0 || elapsed >= budgetNanos) {
            throw new ProbeFailure("context deadline exceeded");
        }
        return Duration.ofNanos(budgetNanos - elapsed);
    }

    /** Dial failures name the URL. A {@link ConnectException} with no message is a refused connection. */
    static String dialFailure(String url, IOException error) {
        String httpUrl = url.startsWith("ws://") ? "http://" + url.substring("ws://".length()) : url;
        String detail = error.getMessage();
        if (detail == null || detail.isEmpty()) {
            detail = error instanceof ConnectException ? "connect: connection refused" : error.toString();
        }
        return "failed to WebSocket dial: Get \"" + httpUrl + "\": dial " + detail;
    }

    /** The four statuses {@code main.go} waits for. {@code CANCELLED} and {@code REJECTED} do not finish the probe. */
    static boolean terminal(String status) {
        return "SUCCEEDED".equals(status)
                || "FAILED".equals(status)
                || "ACK_TIMEOUT".equals(status)
                || "EXPIRED".equals(status);
    }

    @FunctionalInterface
    interface NanoClock {
        Instant instant();
    }
}
