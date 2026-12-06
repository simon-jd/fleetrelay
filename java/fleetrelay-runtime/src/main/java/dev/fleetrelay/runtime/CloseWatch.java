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

    /**
     * Linear, column-exact scan of one kernel TCP table. One pass over {@code table}: column 1 must equal
     * {@code local} and column 2 must equal {@code remote} as whole fields, and the result is column 3.
     */
    static String findState(CharSequence table, String local, String remote) {
        int length = table.length();
        int index = 0;
        while (index < length) {
            int field = 0;
            boolean localOk = false;
            boolean remoteOk = false;
            int stateFrom = -1;
            int stateTo = 0;
            while (index < length) {
                char current = table.charAt(index);
                if (current == '\n') {
                    index++;
                    break;
                }
                if (current <= ' ') {
                    index++;
                    continue;
                }
                int from = index;
                index++;
                while (index < length) {
                    char next = table.charAt(index);
                    if (next <= ' ') {
                        break;
                    }
                    index++;
                }
                if (field == 1) {
                    localOk = fieldEquals(table, from, index, local);
                    if (!localOk) {
                        index = skipPastLine(table, index, length);
                        break;
                    }
                } else if (field == 2) {
                    remoteOk = fieldEquals(table, from, index, remote);
                    if (!remoteOk) {
                        index = skipPastLine(table, index, length);
                        break;
                    }
                } else if (field == 3) {
                    stateFrom = from;
                    stateTo = index;
                    index = skipPastLine(table, index, length);
                    break;
                }
                field++;
            }
            if (localOk && remoteOk && stateFrom >= 0) {
                return copyField(table, stateFrom, stateTo);
            }
        }
        return null;
    }

    /** Whole field, the same rule as {@code regionMatches} with equal length. */
    private static boolean fieldEquals(CharSequence table, int from, int to, String token) {
        int need = token.length();
        if (to - from != need) {
            return false;
        }
        if (table instanceof String text) {
            return text.regionMatches(from, token, 0, need);
        }
        for (int i = 0; i < need; i++) {
            if (table.charAt(from + i) != token.charAt(i)) {
                return false;
            }
        }
        return true;
    }

    private static int skipPastLine(CharSequence table, int index, int length) {
        while (index < length) {
            char current = table.charAt(index);
            index++;
            if (current == '\n') {
                return index;
            }
        }
        return index;
    }

    private static String copyField(CharSequence table, int from, int to) {
        if (table instanceof String text) {
            return text.substring(from, to);
        }
        char[] copy = new char[to - from];
        for (int i = 0; i < copy.length; i++) {
            copy[i] = table.charAt(from + i);
        }
        return new String(copy);
    }
}
