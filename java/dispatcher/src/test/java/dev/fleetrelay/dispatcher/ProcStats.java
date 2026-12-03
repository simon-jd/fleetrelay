package dev.fleetrelay.dispatcher;

import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.file.Files;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.stream.Stream;

/**
 * Thread and socket evidence of a child process, read from {@code /proc} (Linux). A task or descriptor that goes away
 * while it is read is skipped. pgjdbc's platform connect thread is named "PostgreSQL JDBC driver connection thread";
 * the kernel keeps 15 bytes of a thread name, so its {@code comm} is {@link #PGJDBC_CONNECT_COMM}.
 */
final class ProcStats {

    static final String PGJDBC_CONNECT_COMM = "PostgreSQL JDBC";

    private static final Map<String, String> STATES = Map.ofEntries(
            Map.entry("01", "ESTABLISHED"), Map.entry("02", "SYN_SENT"), Map.entry("03", "SYN_RECV"),
            Map.entry("04", "FIN_WAIT1"), Map.entry("05", "FIN_WAIT2"), Map.entry("06", "TIME_WAIT"),
            Map.entry("07", "CLOSE"), Map.entry("08", "CLOSE_WAIT"), Map.entry("09", "LAST_ACK"),
            Map.entry("0A", "LISTEN"), Map.entry("0B", "CLOSING"));

    /**
     * One reading. {@code threads} is recorded, never asserted. {@code sockets} counts the process's TCP sockets whose
     * remote port is the given port, by state name.
     */
    record Sample(Instant at, int threads, int pgjdbcConnectThreads, Map<String, Integer> sockets) {
        int established() {
            return sockets.getOrDefault("ESTABLISHED", 0);
        }
    }

    private ProcStats() {}

    static Sample sample(long pid, int remotePort) {
        List<String> names = threadNames(pid);
        int connect = (int) names.stream().filter(n -> n.startsWith(PGJDBC_CONNECT_COMM)).count();
        return new Sample(Instant.now(), names.size(), connect, socketsTo(pid, remotePort));
    }

    /** The process's {@code comm}, empty when it has gone. */
    static String comm(long pid) {
        String comm = read(Path.of("/proc", Long.toString(pid), "comm"));
        return comm == null ? "" : comm.strip();
    }

    /** {@code comm} of every task of the process. */
    static List<String> threadNames(long pid) {
        List<String> names = new ArrayList<>();
        try (Stream<Path> tasks = Files.list(Path.of("/proc", Long.toString(pid), "task"))) {
            for (Path task : tasks.toList()) {
                String name = read(task.resolve("comm"));
                if (name != null) {
                    names.add(name.strip());
                }
            }
        } catch (NoSuchFileException e) {
            return names;
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
        return names;
    }

    /** The process's TCP sockets (descriptor inodes matched in {@code net/tcp} and {@code tcp6}) by remote port. */
    static Map<String, Integer> socketsTo(long pid, int remotePort) {
        Set<String> inodes = socketInodes(pid);
        Map<String, Integer> byState = new TreeMap<>();
        for (String table : new String[] {"tcp", "tcp6"}) {
            String text = read(Path.of("/proc", Long.toString(pid), "net", table));
            if (text == null) {
                continue;
            }
            List<String> lines = text.lines().toList();
            for (String line : lines.subList(Math.min(1, lines.size()), lines.size())) {
                String[] f = line.trim().split("\\s+");
                if (f.length < 10 || !inodes.contains(f[9])) {
                    continue;
                }
                int port = Integer.parseInt(f[2].substring(f[2].indexOf(':') + 1), 16);
                if (port == remotePort) {
                    byState.merge(STATES.getOrDefault(f[3], f[3]), 1, Integer::sum);
                }
            }
        }
        return byState;
    }

    private static Set<String> socketInodes(long pid) {
        Set<String> inodes = new HashSet<>();
        try (Stream<Path> fds = Files.list(Path.of("/proc", Long.toString(pid), "fd"))) {
            for (Path fd : fds.toList()) {
                try {
                    String target = Files.readSymbolicLink(fd).toString();
                    if (target.startsWith("socket:[")) {
                        inodes.add(target.substring(8, target.length() - 1));
                    }
                } catch (IOException ignored) {
                    // the descriptor closed meanwhile
                }
            }
        } catch (NoSuchFileException e) {
            return inodes;
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
        return inodes;
    }

    /** Null when the file went away: the task or the process ended between listing and reading. */
    private static String read(Path file) {
        try {
            return Files.readString(file);
        } catch (IOException e) {
            return null;
        }
    }
}
