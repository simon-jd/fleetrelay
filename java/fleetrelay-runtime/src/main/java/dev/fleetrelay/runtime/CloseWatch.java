package dev.fleetrelay.runtime;

import jakarta.servlet.http.HttpServletRequest;
import java.io.IOException;
import java.net.InetAddress;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.locks.LockSupport;

/**
 * Polls the kernel TCP table until the peer leaves ESTABLISHED. Tomcat's poller is not registered for read after a
 * body-less GET, so this is the signal that cancels an in-flight call.
 */
public final class CloseWatch {

    private static final Path TCP = Path.of("/proc/net/tcp");
    private static final Path TCP6 = Path.of("/proc/net/tcp6");
    private static final char[] HEX = "0123456789ABCDEF".toCharArray();

    private final AtomicBoolean stop;
    private final Thread thread;

    private CloseWatch(AtomicBoolean stop, Thread thread) {
        this.stop = stop;
        this.thread = thread;
    }

    public static CloseWatch start(HttpServletRequest request, Ctx ctx) {
        List<TcpKey> keys = keys(request);
        AtomicBoolean stop = new AtomicBoolean();
        Thread thread = Thread.ofVirtual().name("req-close").unstarted(() -> {
            while (!stop.get()) {
                if (peerClosed(keys)) {
                    ctx.cancel();
                    return;
                }
                LockSupport.parkNanos(10_000_000L);
            }
        });
        CloseWatch watch = new CloseWatch(stop, thread);
        thread.start();
        return watch;
    }

    public void stop() {
        stop.set(true);
        thread.interrupt();
        try {
            thread.join(Duration.ofMillis(200));
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    private record TcpKey(boolean v6, String local, String remote) {}

    private static List<TcpKey> keys(HttpServletRequest request) {
        try {
            byte[] local = InetAddress.getByName(request.getLocalAddr()).getAddress();
            byte[] remote = InetAddress.getByName(request.getRemoteAddr()).getAddress();
            String localPort = port(request.getLocalPort());
            String remotePort = port(request.getRemotePort());
            List<TcpKey> found = new ArrayList<>(2);
            found.add(new TcpKey(local.length != 4, procAddress(local) + ":" + localPort,
                    procAddress(remote) + ":" + remotePort));
            if (local.length == 4 && remote.length == 4) {
                found.add(new TcpKey(true, procAddress(v4Mapped(local)) + ":" + localPort,
                        procAddress(v4Mapped(remote)) + ":" + remotePort));
            }
            return found;
        } catch (IOException e) {
            return List.of();
        }
    }

    private static String port(int port) {
        char[] hex = new char[4];
        hex[0] = HEX[(port >>> 12) & 0xf];
        hex[1] = HEX[(port >>> 8) & 0xf];
        hex[2] = HEX[(port >>> 4) & 0xf];
        hex[3] = HEX[port & 0xf];
        return new String(hex);
    }

    /** Kernel {@code /proc/net} address: each 32-bit word is little-endian. */
    private static String procAddress(byte[] networkOrder) {
        char[] hex = new char[networkOrder.length * 2];
        int out = 0;
        for (int word = 0; word < networkOrder.length; word += 4) {
            for (int i = 3; i >= 0; i--) {
                int b = networkOrder[word + i] & 0xff;
                hex[out++] = HEX[b >>> 4];
                hex[out++] = HEX[b & 0xf];
            }
        }
        return new String(hex);
    }

    private static byte[] v4Mapped(byte[] v4) {
        byte[] mapped = new byte[16];
        mapped[10] = (byte) 0xff;
        mapped[11] = (byte) 0xff;
        mapped[12] = v4[0];
        mapped[13] = v4[1];
        mapped[14] = v4[2];
        mapped[15] = v4[3];
        return mapped;
    }

    private static boolean peerClosed(List<TcpKey> keys) {
        if (keys.isEmpty()) {
            return false;
        }
        String tcp = readTable(TCP);
        String tcp6 = readTable(TCP6);
        for (TcpKey key : keys) {
            String state = findState(key.v6 ? tcp6 : tcp, key.local, key.remote);
            if (state != null && !"01".equals(state)) {
                return true;
            }
        }
        return false;
    }

    private static String readTable(Path path) {
        try {
            return Files.readString(path);
        } catch (IOException e) {
            return "";
        }
    }

    private static String findState(String table, String local, String remote) {
        int start = 0;
        int length = table.length();
        while (start < length) {
            int end = table.indexOf('\n', start);
            if (end < 0) {
                end = length;
            }
            String state = stateOf(table, start, end, local, remote);
            if (state != null) {
                return state;
            }
            start = end + 1;
        }
        return null;
    }

    private static String stateOf(String table, int start, int end, String local, String remote) {
        int localAt = indexOfToken(table, start, end, local);
        if (localAt < 0) {
            return null;
        }
        int remoteAt = indexOfToken(table, localAt + local.length(), end, remote);
        if (remoteAt < 0) {
            return null;
        }
        int stateAt = skipSpace(table, remoteAt + remote.length(), end);
        int stateEnd = stateAt;
        while (stateEnd < end && table.charAt(stateEnd) > ' ') {
            stateEnd++;
        }
        if (stateEnd == stateAt) {
            return null;
        }
        return table.substring(stateAt, stateEnd);
    }

    private static int indexOfToken(String table, int start, int end, String token) {
        int at = table.indexOf(token, start);
        if (at < 0 || at + token.length() > end) {
            return -1;
        }
        return at;
    }

    private static int skipSpace(String table, int at, int end) {
        while (at < end && table.charAt(at) <= ' ') {
            at++;
        }
        return at;
    }
}
