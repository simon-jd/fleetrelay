package dev.fleetrelay.it;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.io.IOException;
import java.io.InputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayDeque;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.EnumSource;
import org.junit.jupiter.params.provider.ValueSource;

class HarnessLifecycleTest {
    @Test
    void serviceAddressesRejectReservedAndRepeatedCandidates() throws IOException {
        var candidates = new ArrayDeque<>(List.of(8080, 45001, 45001, 45002, 45001, 45003, 45002, 45004));
        Set<Integer> used = new HashSet<>(Set.of(8080));
        for (int expected = 45001; expected <= 45004; expected++) {
            assertThat(RealServicesDeliverCommandToSimulatorIT.address(used, candidates::remove))
                    .isEqualTo("127.0.0.1:" + expected);
        }
    }

    @ParameterizedTest
    @EnumSource(GoWire.Read.class)
    void readsOnlyThePartRequiredByTheGoCaller(GoWire.Read read) throws Exception {
        try (var listener = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
            listener.setSoTimeout(5000);
            String base = "http://127.0.0.1:" + listener.getLocalPort();
            var reply = new FutureTask<>(() -> switch (read) {
                case STATUS -> GoWire.request(base, "/readyz", null, read);
                case JSON -> GoWire.request(base, "/v1/commands/c", null, read);
                case ALL -> GoWire.get(base + "/metrics").body();
            });
            Thread.ofVirtual().start(reply);
            try (Socket peer = listener.accept()) {
                readHeaders(peer);
                String prefix = read == GoWire.Read.ALL ? "fleetrelay_outbox_pending 0" : "{\"status\":\"SUCCEEDED\"}";
                String headers = "HTTP/1.1 200 OK\r\nContent-Length: " + (prefix.length() + 1) + "\r\n\r\n";
                peer.getOutputStream().write(headers.getBytes(StandardCharsets.US_ASCII));
                if (read != GoWire.Read.STATUS) {
                    peer.getOutputStream().write(prefix.getBytes(StandardCharsets.US_ASCII));
                }
                if (read == GoWire.Read.ALL) {
                    peer.getOutputStream().write('\n');
                    assertThat(reply.get(5, TimeUnit.SECONDS)).isEqualTo((prefix + "\n").getBytes(StandardCharsets.US_ASCII));
                } else {
                    // Withhold the remaining body until the client has returned and closed the exchange.
                    byte[] body = reply.get(5, TimeUnit.SECONDS);
                    if (read == GoWire.Read.JSON) {
                        assertThat(GoWire.decode(body, GoWire.COMMAND).string("status")).isEqualTo("SUCCEEDED");
                    } else {
                        assertThat(body).isEmpty();
                    }
                    assertThat(peer.getInputStream().read()).isEqualTo(-1);
                }
            } finally {
                reply.cancel(true);
            }
        }
    }

    private static void readHeaders(Socket peer) throws IOException {
        peer.setSoTimeout(5000);
        InputStream input = peer.getInputStream();
        int suffix = 0;
        while (suffix != 0x0d0a0d0a) {
            int b = input.read();
            assertThat(b).isNotEqualTo(-1);
            suffix = (suffix << 8) | b;
        }
    }

    @ParameterizedTest
    @CsvSource({"ALL, false", "ALL, true", "JSON, false", "JSON, true"})
    void hangingResponseIsClosedOnTimeoutOrInterrupt(GoWire.Read read, boolean interrupt) throws Exception {
        try (var listener = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
            listener.setSoTimeout(5000);
            var failure = new AtomicReference<Throwable>();
            Thread caller = Thread.ofVirtual().start(() -> {
                try {
                    String base = "http://127.0.0.1:" + listener.getLocalPort();
                    if (read == GoWire.Read.JSON) {
                        GoWire.request(base, "/v1/commands/c", null, read);
                    } else {
                        GoWire.get(base + "/metrics");
                    }
                } catch (GoWire.RequestException e) {
                    failure.set(e);
                }
            });
            try (Socket peer = listener.accept()) {
                readHeaders(peer);
                InputStream input = peer.getInputStream();
                peer.getOutputStream().write(("HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n{")
                        .getBytes(StandardCharsets.US_ASCII));
                awaitClientRead(peer);
                if (interrupt) {
                    caller.interrupt();
                }
                assertThat(input.read()).as("peer observes the aborted HTTP exchange").isEqualTo(-1);
                assertThat(caller.join(Duration.ofSeconds(5))).isTrue();
                assertThat(failure.get()).hasMessageContaining(interrupt ? "interrupted" : "timeout");
            } finally {
                caller.interrupt();
            }
        }
    }

    /**
     * The window of {@code HttpClient.send}: the exchange thread's wait for the headers was interrupted, the response
     * future is not cancelled yet, and the response completes right then. Code that relies on that thread to cancel
     * the exchange drops the response with its connection open. The fixed caller cancels the exchange itself before
     * it interrupts the exchange thread, so that thread never reaches the window and the hold stays unused.
     */
    @ParameterizedTest
    @CsvSource({"ALL, false", "ALL, true", "JSON, false", "JSON, true"})
    void responseCompletingInTheInterruptedSendWindowIsClosed(GoWire.Read read, boolean interrupt) throws Exception {
        var hold = new GoWire.Hold(GoWire.Point.INTERRUPTED);
        heldCall(hold, read, interrupt, (peer, caller) -> {
            if (interrupt) {
                caller.interrupt();
            }
            if (enteredBeforeEof(hold, peer)) {
                writePartialResponse(peer);
                assertThat(hold.awaitResponse(5, TimeUnit.SECONDS))
                        .as("response completed while the exchange thread is in the window")
                        .isTrue();
                hold.release();
            }
        });
    }

    /**
     * The exchange thread is held before it waits for the headers, and the server sends nothing. Interrupting that
     * thread changes nothing until it moves on, so the caller has to cancel the exchange itself.
     */
    @ParameterizedTest
    @CsvSource({"ALL, false", "ALL, true", "JSON, false", "JSON, true"})
    void abortCancelsTheExchangeWhileTheExchangeThreadIsHeldBeforeTheHeaders(GoWire.Read read, boolean interrupt)
            throws Exception {
        var hold = new GoWire.Hold(GoWire.Point.AWAIT);
        heldCall(hold, read, interrupt, (peer, caller) -> {
            assertThat(hold.awaitEntered(5, TimeUnit.SECONDS)).as("exchange thread held before the wait").isTrue();
            if (interrupt) {
                caller.interrupt();
            }
        });
    }

    /**
     * The exchange thread is held after it has the response and before it reads the body. Interrupting that thread
     * changes nothing until it reaches the read, so the caller has to close the body itself.
     */
    @ParameterizedTest
    @CsvSource({"ALL, false", "ALL, true", "JSON, false", "JSON, true"})
    void abortClosesTheBodyWhileTheExchangeThreadIsHeldBeforeTheRead(GoWire.Read read, boolean interrupt)
            throws Exception {
        var hold = new GoWire.Hold(GoWire.Point.BODY);
        heldCall(hold, read, interrupt, (peer, caller) -> {
            writePartialResponse(peer);
            assertThat(hold.awaitEntered(5, TimeUnit.SECONDS)).as("exchange thread held before the read").isTrue();
            if (interrupt) {
                caller.interrupt();
            }
        });
    }

    @FunctionalInterface
    private interface FakeServer {
        void serve(Socket peer, Thread caller) throws Exception;
    }

    /**
     * One call with {@code hold} set, against a server that has read the request and then runs {@code server}.
     * Afterwards the peer must read EOF within its 5 s timeout, and the call must have failed with "interrupted" or
     * "timeout". A hold that {@code server} did not release is released only after these checks.
     */
    private static void heldCall(GoWire.Hold hold, GoWire.Read read, boolean interrupt, FakeServer server)
            throws Exception {
        GoWire.hold = hold;
        try (var listener = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
            listener.setSoTimeout(5000);
            var failure = new AtomicReference<Throwable>();
            Thread caller = Thread.ofVirtual().start(() -> {
                try {
                    String base = "http://127.0.0.1:" + listener.getLocalPort();
                    if (read == GoWire.Read.JSON) {
                        GoWire.request(base, "/v1/commands/c", null, read);
                    } else {
                        GoWire.get(base + "/metrics");
                    }
                } catch (GoWire.RequestException e) {
                    failure.set(e);
                }
            });
            try (Socket peer = listener.accept()) {
                readHeaders(peer);
                server.serve(peer, caller);
                assertThat(peer.getInputStream().read()).as("peer observes the aborted HTTP exchange").isEqualTo(-1);
                assertThat(caller.join(Duration.ofSeconds(5))).isTrue();
                assertThat(failure.get()).hasMessageContaining(interrupt ? "interrupted" : "timeout");
            } finally {
                hold.release();
                caller.interrupt();
                caller.join(Duration.ofSeconds(5));
            }
        } finally {
            GoWire.hold = null;
        }
    }

    private static void writePartialResponse(Socket peer) throws IOException {
        peer.getOutputStream().write(("HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n{")
                .getBytes(StandardCharsets.US_ASCII));
        peer.getOutputStream().flush();
    }

    /**
     * Waits up to 5 s until the exchange thread enters {@code hold} (true) or the peer reads EOF (false). The client
     * sends nothing after the request, so any byte fails the test.
     */
    private static boolean enteredBeforeEof(GoWire.Hold hold, Socket peer) throws IOException, InterruptedException {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
        peer.setSoTimeout(20);
        try {
            while (System.nanoTime() < deadline) {
                if (hold.awaitEntered(0, TimeUnit.MILLISECONDS)) {
                    return true;
                }
                try {
                    assertThat(peer.getInputStream().read()).as("client sends nothing after the request").isEqualTo(-1);
                    return false;
                } catch (SocketTimeoutException notYet) {
                    // Neither yet.
                }
            }
            throw new AssertionError("neither the hold nor EOF within 5 s");
        } finally {
            peer.setSoTimeout(5000);
        }
    }

    /**
     * Waits up to 5 s until the client's end of {@code peer} holds no unread bytes, so that a close by the client sends
     * FIN and the peer reads EOF. Linux answers the close of a socket that still holds unread bytes with RST, and the
     * JDK client closes its socket at once, without shutting down output first, when that socket is not registered
     * with the client's selector: between a read that found nothing and the selector applying the next read
     * registration. A caller that aborts in that gap, after the server has written, makes the peer read
     * "Connection reset" instead of EOF, with the base GoWire as with this one. The client's unread byte count is the
     * rx_queue column of its row in /proc/net/tcp or /proc/net/tcp6.
     */
    private static void awaitClientRead(Socket peer) throws IOException, InterruptedException {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
        while (true) {
            long unread = clientUnread(peer.getPort(), peer.getLocalPort());
            if (unread == 0) {
                return;
            }
            if (System.nanoTime() - deadline > 0) {
                throw new AssertionError("the client left " + unread + " bytes unread for 5 s");
            }
            Thread.sleep(1);
        }
    }

    /** The rx_queue of the TCP socket from {@code clientPort} to {@code serverPort} on this host. */
    private static long clientUnread(int clientPort, int serverPort) throws IOException {
        for (String table : List.of("/proc/net/tcp", "/proc/net/tcp6")) {
            List<String> rows;
            try {
                rows = Files.readAllLines(Path.of(table));
            } catch (NoSuchFileException noIpv6) {
                continue;
            }
            for (String row : rows.subList(1, rows.size())) {
                // sl, local_address, rem_address, st, tx_queue:rx_queue, ...; addresses end in :<hex port>
                String[] f = row.trim().split("\\s+");
                if (hexPort(f[1]) == clientPort && hexPort(f[2]) == serverPort) {
                    return Long.parseLong(f[4].substring(f[4].indexOf(':') + 1), 16);
                }
            }
        }
        throw new AssertionError("no TCP socket from port " + clientPort + " to port " + serverPort);
    }

    private static int hexPort(String address) {
        return Integer.parseInt(address.substring(address.lastIndexOf(':') + 1), 16);
    }

    @ParameterizedTest
    @EnumSource(GoWire.Read.class)
    void prematureEofPreservesRestErrorAndRejectsIncompleteMetrics(GoWire.Read read) throws Exception {
        try (var listener = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
            listener.setSoTimeout(5000);
            String base = "http://127.0.0.1:" + listener.getLocalPort();
            String path = read == GoWire.Read.JSON ? "/v1/commands/c" : "/readyz";
            var reply = new FutureTask<>(() -> read == GoWire.Read.ALL
                    ? GoWire.get(base + "/metrics").body() : GoWire.request(base, path, null, read));
            Thread.ofVirtual().start(reply);
            try {
                try (Socket peer = listener.accept()) {
                    readHeaders(peer);
                    String status = read == GoWire.Read.ALL ? "200 OK" : "503 Service Unavailable";
                    peer.getOutputStream().write(("HTTP/1.1 " + status + "\r\nContent-Length: 80\r\n\r\n"
                            + "dispatcher unavailable").getBytes(StandardCharsets.US_ASCII));
                }
                var failure = assertThatThrownBy(() -> reply.get(5, TimeUnit.SECONDS))
                        .cause().isInstanceOf(GoWire.RequestException.class);
                if (read != GoWire.Read.ALL) {
                    failure.hasMessage(path + ": 503 dispatcher unavailable");
                }
            } finally {
                reply.cancel(true);
            }
        }
    }

    @Test
    void terminatedWorkerDoesNotKeepBuildSessionLive() throws Exception {
        Process parent = new ProcessBuilder("python3", "-c", """
                import os, sys
                pid = os.fork()
                if pid == 0:
                    os.setsid()
                    os._exit(0)
                os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
                print(pid, flush=True)
                try:
                    sys.stdin.readline()
                finally:
                    os.waitpid(pid, 0)
                """).start();
        try {
            long zombie = Long.parseLong(parent.inputReader().readLine());
            assertThat(GoRaceBinaries.hasLiveMembers(zombie, System.nanoTime() + TimeUnit.SECONDS.toNanos(5)))
                    .as("the external parent still holds the zombie").isFalse();
        } finally {
            parent.getOutputStream().close();
            assertThat(parent.waitFor(5, TimeUnit.SECONDS)).isTrue();
            assertThat(parent.exitValue()).isZero();
        }
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void cancelledBuildReapsLeaderAndWorker(boolean interrupt, @TempDir Path dir) throws Exception {
        Path ready = dir.resolve("ready");
        var failure = new AtomicReference<Throwable>();
        List<String> command = List.of("sh", "-c", "sleep 60 & echo $$ $! > tmp && mv tmp ready; wait");
        Thread caller = Thread.ofPlatform().start(() -> {
            try {
                GoRaceBinaries.run(command, dir, dir.resolve("log"),
                        interrupt ? Duration.ofSeconds(30) : Duration.ofSeconds(2));
            } catch (IOException e) {
                failure.set(e);
            }
        });
        try {
            long deadline = System.nanoTime() + Duration.ofSeconds(5).toNanos();
            while (!Files.exists(ready) && System.nanoTime() < deadline) {
                Thread.sleep(10);
            }
            String[] pids = Files.readString(ready).strip().split(" ");
            if (interrupt) {
                caller.interrupt();
            }
            assertThat(caller.join(Duration.ofSeconds(8))).isTrue();
            assertThat(failure.get()).hasMessageContaining(interrupt ? "interrupted" : "timed out");
            assertThat(pids).hasSize(2);
            assertThat(ProcessHandle.of(Long.parseLong(pids[0]))).as("reaped build leader").isEmpty();
            try {
                String stat = Files.readString(Path.of("/proc", pids[1], "stat"));
                // Field 3 follows the parenthesized command name, which can contain spaces or ')'.
                char state = stat.charAt(stat.lastIndexOf(')') + 2);
                assertThat(state).as("worker %s after cancellation", pids[1]).isIn('Z', 'X');
            } catch (NoSuchFileException reaped) {
                // The worker's new parent already collected its exit status.
            }
        } finally {
            caller.interrupt();
            caller.join();
        }
    }
}
