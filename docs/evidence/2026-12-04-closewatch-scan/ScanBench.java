import java.lang.reflect.Method;
import java.nio.file.Files;
import java.nio.file.Path;

/**
 * Scan timings for the CloseWatch evidence. Diagnostics of the scan only.
 *
 * <p>Run from the repository root after the runtime module is compiled, with the module's compile
 * classpath (see commands.txt):
 * {@code java -cp <runtime classes>:<runtime dependencies> docs/evidence/2026-12-04-closewatch-scan/ScanBench.java 13917 20000}
 *
 * <p>Three scans of the same table and key:
 * <ul>
 *   <li>{@code new}: the committed {@code CloseWatch.findState}, called by reflection (it is package-private);</li>
 *   <li>{@code unbounded}: the scan before the fix, copied verbatim (its {@code indexOf} runs past the end of the line);</li>
 *   <li>{@code line-bounded}: the same scan with each search stopped at the end of the line.</li>
 * </ul>
 * Each argument is a number of data rows for a synthetic table in the kernel layout (lines padded to 150
 * characters), timed with the key missing and with the key on the last row. Then the live
 * {@code /proc/net/tcp} and {@code /proc/net/tcp6} of the host: the time to read each table, and the three
 * scans with a key that is not in it. Only row counts, character counts and times are printed.
 * Every timing is three untimed calls, then five timed calls; all five samples and the slowest are printed.
 */
public final class ScanBench {

    private static final String LOCAL = "0100007F:1F90";
    private static final String REMOTE = "0100007F:C3A4";
    private static final String HEADER =
            "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode";

    private static Method newScan;

    public static void main(String[] args) throws Exception {
        newScan = Class.forName("dev.fleetrelay.runtime.CloseWatch")
                .getDeclaredMethod("findState", CharSequence.class, String.class, String.class);
        newScan.setAccessible(true);
        System.out.println("scan-bench java=" + System.getProperty("java.version") + " cpus="
                + Runtime.getRuntime().availableProcessors());
        String[] rowCounts = args.length > 0 ? args : new String[] {"20000"};
        for (String arg : rowCounts) {
            int rows = Integer.parseInt(arg);
            String missing = synthetic(rows, false);
            String last = synthetic(rows, true);
            measure("synthetic-" + rows + "-missing", missing, LOCAL, REMOTE, null);
            measure("synthetic-" + rows + "-last", last, LOCAL, REMOTE, "0B");
        }

        timeRead("tcp", Path.of("/proc/net/tcp"));
        timeRead("tcp6", Path.of("/proc/net/tcp6"));
        String tcp = Files.readString(Path.of("/proc/net/tcp"));
        String tcp6 = Files.readString(Path.of("/proc/net/tcp6"));
        measure("live-tcp-missing", tcp, "FFFFFFFF:FFFF", "EEEEEEEE:EEEE", null);
        measure("live-tcp6-missing", tcp6, "0000000000000000FFFF0000FFFFFFFF:FFFF",
                "0000000000000000FFFF0000EEEEEEEE:EEEE", null);
    }

    private static void measure(String name, String table, String local, String remote, String expected)
            throws Exception {
        String neu = (String) newScan.invoke(null, table, local, remote);
        String old = unbounded(table, local, remote);
        String bounded = lineBounded(table, local, remote);
        if (!same(expected, neu) || !same(expected, old) || !same(expected, bounded)) {
            throw new IllegalStateException(name + " expected=" + expected + " new=" + neu + " unbounded=" + old
                    + " line-bounded=" + bounded);
        }
        System.out.println("table " + name + " lines=" + lines(table) + " chars=" + table.length()
                + " result=" + expected);
        time(name, "new", table, local, remote);
        time(name, "line-bounded", table, local, remote);
        time(name, "unbounded", table, local, remote);
    }

    private static void time(String name, String scan, String table, String local, String remote)
            throws Exception {
        for (int i = 0; i < 3; i++) {
            run(scan, table, local, remote);
        }
        long[] samples = new long[5];
        long slowest = 0;
        for (int i = 0; i < samples.length; i++) {
            long started = System.nanoTime();
            run(scan, table, local, remote);
            samples[i] = System.nanoTime() - started;
            slowest = Math.max(slowest, samples[i]);
        }
        print("scan " + name + " " + scan, samples, slowest);
    }

    private static void timeRead(String name, Path path) throws Exception {
        for (int i = 0; i < 3; i++) {
            Files.readString(path);
        }
        long[] samples = new long[5];
        long slowest = 0;
        int lines = 0;
        for (int i = 0; i < samples.length; i++) {
            long started = System.nanoTime();
            String table = Files.readString(path);
            samples[i] = System.nanoTime() - started;
            slowest = Math.max(slowest, samples[i]);
            lines = Math.max(lines, lines(table));
        }
        print("read live-" + name + " max-lines=" + lines, samples, slowest);
    }

    private static void print(String label, long[] samples, long slowest) {
        StringBuilder out = new StringBuilder(label).append(" ms=");
        for (int i = 0; i < samples.length; i++) {
            out.append(i == 0 ? "" : ",").append(ms(samples[i]));
        }
        System.out.println(out.append(" slowest-ms=").append(ms(slowest)));
    }

    private static void run(String scan, String table, String local, String remote) throws Exception {
        switch (scan) {
            case "new" -> newScan.invoke(null, table, local, remote);
            case "line-bounded" -> lineBounded(table, local, remote);
            default -> unbounded(table, local, remote);
        }
    }

    private static String ms(long nanos) {
        return String.format("%.3f", nanos / 1_000_000.0);
    }

    private static boolean same(String left, String right) {
        return left == null ? right == null : left.equals(right);
    }

    private static String synthetic(int rows, boolean keyOnLast) {
        StringBuilder builder = new StringBuilder((rows + 1) * 151);
        builder.append(pad(HEADER));
        for (int i = 0; i < rows; i++) {
            boolean last = keyOnLast && i == rows - 1;
            String local = last ? LOCAL : String.format("A%07X:%04X", i, i & 0xffff);
            String remote = last ? REMOTE : String.format("B%07X:%04X", i, (i * 3) & 0xffff);
            String state = last ? "0B" : "01";
            String body = String.format(
                    "%4d: %s %s %s 00000000:00000000 00:00000000 00000000  1000        0 %d 1 0000000000000000 20 4 30 10 -1",
                    i, local, remote, state, 1000 + i);
            builder.append(pad(body));
        }
        return builder.toString();
    }

    private static String pad(String body) {
        if (body.length() < 150) {
            body = body + " ".repeat(150 - body.length());
        }
        return body + "\n";
    }

    private static int lines(String table) {
        int count = 0;
        int length = table.length();
        for (int i = 0; i < length; i++) {
            if (table.charAt(i) == '\n') {
                count++;
            }
        }
        if (length > 0 && table.charAt(length - 1) != '\n') {
            count++;
        }
        return count;
    }

    // The scan before the fix (CloseWatch at the base commit). With bounded == false, stateOf and
    // indexOfToken are that code; the flag and the loop it selects are the only additions.

    private static String unbounded(String table, String local, String remote) {
        int start = 0;
        int length = table.length();
        while (start < length) {
            int end = table.indexOf('\n', start);
            if (end < 0) {
                end = length;
            }
            String state = stateOf(table, start, end, local, remote, false);
            if (state != null) {
                return state;
            }
            start = end + 1;
        }
        return null;
    }

    // The same scan with every token search stopped at the end of its line.

    private static String lineBounded(String table, String local, String remote) {
        int start = 0;
        int length = table.length();
        while (start < length) {
            int end = table.indexOf('\n', start);
            if (end < 0) {
                end = length;
            }
            String state = stateOf(table, start, end, local, remote, true);
            if (state != null) {
                return state;
            }
            start = end + 1;
        }
        return null;
    }

    private static String stateOf(String table, int start, int end, String local, String remote, boolean bounded) {
        int localAt = indexOfToken(table, start, end, local, bounded);
        if (localAt < 0) {
            return null;
        }
        int remoteAt = indexOfToken(table, localAt + local.length(), end, remote, bounded);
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

    private static int indexOfToken(String table, int start, int end, String token, boolean bounded) {
        if (bounded) {
            for (int at = start; at + token.length() <= end; at++) {
                if (table.startsWith(token, at)) {
                    return at;
                }
            }
            return -1;
        }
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
