package dev.fleetrelay.it;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

/**
 * Probe child, run by RegParent; not a test of the module. Drives GoWire the way the interrupt rows of
 * HarnessLifecycleTest.hangingResponseIsClosedOnTimeoutOrInterrupt do: a fake server reads the request, writes the
 * headers and one body byte, and interrupts the caller. The server waits for the parent's word before it writes, so
 * the parent can first stop the client's selector from applying its read registration.
 *
 * <p>args: {@code ALL|JSON hold|control now|await}. With {@code now} the server interrupts the caller right after the
 * write, as the test did before it waited. With {@code await} it first waits until the client socket's rx_queue is 0
 * (the client has read the bytes), as the test does now; while the selector is stopped it reports the unread byte
 * count after 1 s, then asks the parent to resume the selector.
 */
public final class RstChild {
    public static void main(String[] args) throws Exception {
        boolean json = args[0].equals("JSON");
        boolean hold = args[1].equals("hold");
        boolean await = args[2].equals("await");
        var stdin = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        try (var listener = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
            listener.setSoTimeout(5000);
            var failure = new AtomicReference<Throwable>();
            String base = "http://127.0.0.1:" + listener.getLocalPort();
            Thread caller = Thread.ofVirtual().name("caller").start(() -> {
                try {
                    if (json) {
                        GoWire.request(base, "/v1/commands/c", null, GoWire.Read.JSON);
                    } else {
                        GoWire.get(base + "/metrics");
                    }
                    System.out.println("CHILD caller returned normally");
                } catch (GoWire.RequestException e) {
                    failure.set(e);
                }
            });
            try (Socket peer = listener.accept()) {
                peer.setSoTimeout(5000);
                InputStream input = peer.getInputStream();
                int suffix = 0;
                while (suffix != 0x0d0a0d0a) {
                    int b = input.read();
                    if (b < 0) {
                        throw new IllegalStateException("eof in request headers");
                    }
                    suffix = (suffix << 8) | b;
                }
                System.out.println("REQUEST READ");
                System.out.flush();
                System.out.println("CHILD parent said: " + stdin.readLine());
                peer.getOutputStream().write("HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n{"
                        .getBytes(StandardCharsets.US_ASCII));
                peer.getOutputStream().flush();
                if (await) {
                    long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(1);
                    long unread = clientUnread(peer.getPort(), peer.getLocalPort());
                    while (unread != 0 && System.nanoTime() < deadline) {
                        Thread.sleep(1);
                        unread = clientUnread(peer.getPort(), peer.getLocalPort());
                    }
                    System.out.println("CHILD unread bytes in the client socket 1 s after the write: " + unread);
                    resume(stdin);
                    long t = System.nanoTime();
                    while (clientUnread(peer.getPort(), peer.getLocalPort()) != 0) {
                        Thread.sleep(1);
                    }
                    System.out.println("CHILD unread bytes reached 0 after "
                            + TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - t) + " ms");
                }
                caller.interrupt();
                long t0 = System.nanoTime();
                System.out.println("CHILD caller interrupted");
                boolean joined = caller.join(Duration.ofSeconds(5));
                System.out.println("CHILD caller joined=" + joined + " failure=" + failure.get());
                peer.setSoTimeout(3000);
                String outcome = read(input);
                String when = await ? "interrupted after the client read the response bytes"
                        : hold ? "interrupted while the read registration was not applied" : "interrupted at once";
                System.out.println("RESULT " + when + ": " + outcome + " after "
                        + TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - t0) + " ms");
                if (!await) {
                    resume(stdin);
                }
            }
        }
        System.exit(0);
    }

    private static void resume(BufferedReader stdin) throws IOException {
        System.out.println("RESUME");
        System.out.flush();
        System.out.println("CHILD parent said: " + stdin.readLine());
    }

    /** The rx_queue of the TCP socket from clientPort to serverPort, read as HarnessLifecycleTest reads it. */
    static long clientUnread(int clientPort, int serverPort) throws IOException {
        for (String table : List.of("/proc/net/tcp", "/proc/net/tcp6")) {
            List<String> rows;
            try {
                rows = Files.readAllLines(Path.of(table));
            } catch (NoSuchFileException noIpv6) {
                continue;
            }
            for (String row : rows.subList(1, rows.size())) {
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

    private static String read(InputStream input) {
        try {
            int r = input.read();
            return r == -1 ? "PEER EOF" : "PEER read byte " + r;
        } catch (SocketTimeoutException e) {
            return "PEER TIMEOUT (connection left open)";
        } catch (IOException e) {
            return "PEER " + e;
        }
    }
}
