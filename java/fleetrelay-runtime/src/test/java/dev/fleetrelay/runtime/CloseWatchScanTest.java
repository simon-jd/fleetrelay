package dev.fleetrelay.runtime;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import org.junit.jupiter.api.Test;

/**
 * Differential and linear-time checks for the kernel TCP table scan.
 * The unbounded search below is the previous scan, kept as the reference.
 */
class CloseWatchScanTest {

    private static final String HEADER =
            "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n";
    private static final String HEADER6 =
            "  sl  local_address                         remote_address                        st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n";

    private static final String LOCAL = "0100007F:1F90";
    private static final String REMOTE = "0100007F:C3A4";
    private static final String OTHER_LOCAL = "0A0A0A0A:0050";
    private static final String OTHER_REMOTE = "0B0B0B0B:0051";
    private static final int ROWS = 20_000;
    private static final long BOUND_NS = 50_000_000L;
    /** The only kinds of difference the old scan may show on a kernel row: a match outside the key's columns. */
    private static final Set<String> CROSS_COLUMN_KINDS =
            Set.of("local-off-column", "remote-off-column", "both-tokens-off-column");

    @Test
    void keyOnFirstMiddleAndLastRow() {
        String table = HEADER + row(0, LOCAL, REMOTE, "01", 10) + row(1, OTHER_LOCAL, OTHER_REMOTE, "02", 11)
                + row(2, "0C0C0C0C:0052", "0D0D0D0D:0053", "03", 12);
        agree(table, LOCAL, REMOTE, "01");
        agree(table, OTHER_LOCAL, OTHER_REMOTE, "02");
        agree(table, "0C0C0C0C:0052", "0D0D0D0D:0053", "03");
        String repeated = table + row(3, LOCAL, REMOTE, "0B", 13);
        agree(repeated, LOCAL, REMOTE, "01");
    }

    @Test
    void missingKey() {
        String table = HEADER + row(0, LOCAL, REMOTE, "01", 10) + row(1, OTHER_LOCAL, OTHER_REMOTE, "02", 11);
        agree(table, "FFFFFFFF:FFFF", "EEEEEEEE:EEEE", null);
        agree(table, LOCAL, OTHER_REMOTE, null);
        agree("", LOCAL, REMOTE, null);
    }

    @Test
    void headerOnly() {
        agree(HEADER, LOCAL, REMOTE, null);
        agree(HEADER6, LOCAL, REMOTE, null);
    }

    @Test
    void noTrailingNewline() {
        String table = HEADER + row(0, OTHER_LOCAL, OTHER_REMOTE, "02", 11) + row(1, LOCAL, REMOTE, "04", 12);
        assertTrue(table.endsWith("\n"));
        String cut = table.substring(0, table.length() - 1);
        agree(cut, LOCAL, REMOTE, "04");
        agree(cut, "FFFFFFFF:FFFF", "EEEEEEEE:EEEE", null);
    }

    @Test
    void tcp6V4Mapped() {
        String local = "0000000000000000FFFF00000100007F:1F90";
        String remote = "0000000000000000FFFF00000100007F:C3A4";
        String otherLocal = "0000000000000000FFFF00000A0A0A0A:0050";
        String otherRemote = "0000000000000000FFFF00000B0B0B0B:0051";
        String lastLocal = "0000000000000000FFFF00000C0C0C0C:0052";
        String lastRemote = "0000000000000000FFFF00000D0D0D0D:0053";
        String table = HEADER6 + row(0, local, remote, "01", 21) + row(1, otherLocal, otherRemote, "06", 22)
                + row(2, lastLocal, lastRemote, "0A", 23);
        agree(table, local, remote, "01");
        agree(table, otherLocal, otherRemote, "06");
        agree(table, lastLocal, lastRemote, "0A");
        agree(table, "0000000000000000FFFF0000FFFFFFFF:FFFF", "0000000000000000FFFF0000EEEEEEEE:EEEE", null);
    }

    @Test
    void localTokenOnlyAsReverseRemote() {
        String forward = row(0, LOCAL, REMOTE, "01", 30);
        String reverse = row(1, REMOTE, LOCAL, "0A", 31);
        agree(HEADER + forward + reverse, LOCAL, REMOTE, "01");
        agree(HEADER + forward + reverse, REMOTE, LOCAL, "0A");
        agree(HEADER + reverse, LOCAL, REMOTE, null);
    }

    @Test
    void remoteTokenOnlyOnAnotherRow() {
        String table = HEADER + row(0, LOCAL, OTHER_REMOTE, "01", 40) + row(1, OTHER_LOCAL, REMOTE, "02", 41);
        agree(table, LOCAL, REMOTE, null);
    }

    @Test
    void everyStateFrom01To0B() {
        String[] states = {"01", "02", "03", "04", "05", "06", "07", "08", "09", "0A", "0B"};
        for (String state : states) {
            agree(HEADER + row(0, LOCAL, REMOTE, state, 50), LOCAL, REMOTE, state);
        }
    }

    @Test
    void crossColumnLocalInRemoteColumn() {
        String line = "   7: AAAAAAAA:0001 " + LOCAL + " 06 00000000:00000000 00:00000000 00000000  1000        0 9 1 "
                + REMOTE + " 20 4 30 10 -1\n";
        String table = HEADER + line;
        assertEquals("20", findState(table, LOCAL, REMOTE));
        assertNull(columnExact(table, LOCAL, REMOTE));
        assertNull(CloseWatch.findState(table, LOCAL, REMOTE));
    }

    @Test
    void crossColumnLocalInsideTxQueue() {
        String line = "   8: AAAAAAAA:0001 BBBBBBBB:0002 01 " + LOCAL + "0000 00:00000000 00000000  1000        0 9 1 "
                + REMOTE + " 20 4 30 10 -1\n";
        String table = HEADER + line;
        assertEquals("20", findState(table, LOCAL, REMOTE));
        assertNull(columnExact(table, LOCAL, REMOTE));
        assertNull(CloseWatch.findState(table, LOCAL, REMOTE));
    }

    @Test
    void crossColumnRemoteInLaterColumn() {
        String line = "   9: " + LOCAL + " BBBBBBBB:0002 01 00000000:00000000 00:00000000 00000000  1000        0 9 1 "
                + REMOTE + " 20 4 30 10 -1\n";
        String table = HEADER + line;
        assertEquals("20", findState(table, LOCAL, REMOTE));
        assertNull(columnExact(table, LOCAL, REMOTE));
        assertNull(CloseWatch.findState(table, LOCAL, REMOTE));
    }

    @Test
    void crossColumnRemotePrefixOfTxQueue() {
        String listen = "0100007F:0050";
        String zero = "00000000:0000";
        String earlier = row(0, listen, OTHER_REMOTE, "01", 60);
        String listener = row(1, listen, zero, "0A", 61);
        String table = HEADER + earlier + listener;
        assertEquals("0000", findState(table, listen, zero));
        assertEquals("0A", columnExact(table, listen, zero));
        assertEquals("0A", CloseWatch.findState(table, listen, zero));
    }

    @Test
    void substringOfLocalColumn() {
        String suffix = LOCAL.substring(1);
        String table = HEADER + row(0, LOCAL, REMOTE, "01", 70);
        assertEquals("01", findState(table, suffix, REMOTE));
        assertNull(columnExact(table, suffix, REMOTE));
        assertNull(CloseWatch.findState(table, suffix, REMOTE));
    }

    @Test
    void prefixOfAddressColumns() {
        String table = HEADER + row(0, LOCAL, REMOTE, "01", 71);
        String localPrefix = LOCAL.substring(0, LOCAL.length() - 1);
        assertEquals("01", findState(table, localPrefix, REMOTE));
        assertNull(columnExact(table, localPrefix, REMOTE));
        assertNull(CloseWatch.findState(table, localPrefix, REMOTE));
        String remotePrefix = REMOTE.substring(0, REMOTE.length() - 1);
        assertEquals("4", findState(table, LOCAL, remotePrefix));
        assertNull(columnExact(table, LOCAL, remotePrefix));
        assertNull(CloseWatch.findState(table, LOCAL, remotePrefix));
    }

    @Test
    void liveProcTables() throws Exception {
        long startedNs = System.nanoTime();
        String tcp = Files.readString(Path.of("/proc/net/tcp"));
        String tcp6 = Files.readString(Path.of("/proc/net/tcp6"));
        int tcpDiffs = compareLive("tcp", tcp);
        int tcp6Diffs = compareLive("tcp6", tcp6);
        finishLive(startedNs, tcp, tcp6, tcpDiffs, tcp6Diffs);
    }

    @Test
    void linearTimeMissingAndLastRow() {
        timeCase("missing", synthetic(false));
        timeCase("last", synthetic(true));
    }

    private static void timeCase(String name, Probe probe) {
        for (int i = 0; i < 3; i++) {
            assertEquals(probe.expected, CloseWatch.findState(probe.table, probe.local, probe.remote));
        }
        long[] samples = new long[5];
        long slowest = 0;
        for (int i = 0; i < samples.length; i++) {
            long started = System.nanoTime();
            String state = CloseWatch.findState(probe.table, probe.local, probe.remote);
            samples[i] = System.nanoTime() - started;
            assertEquals(probe.expected, state);
            if (samples[i] > slowest) {
                slowest = samples[i];
            }
        }
        assertTrue(slowest < BOUND_NS,
                name + " slowest " + slowest + " ns exceeds bound " + BOUND_NS + " ns");

        long referenceStarted = System.nanoTime();
        String reference = findState(probe.table, probe.local, probe.remote);
        long referenceNs = System.nanoTime() - referenceStarted;
        assertEquals(probe.expected, reference);
        assertEquals(probe.expected, columnExact(probe.table, probe.local, probe.remote));
        assertTrue(BOUND_NS * 20 <= referenceNs,
                name + " bound " + BOUND_NS + " ns is not 20 times below reference " + referenceNs + " ns");
        assertTrue(slowest * 20 < referenceNs,
                name + " slowest " + slowest + " ns is not 20 times below reference " + referenceNs + " ns");

        CountingChars counted = new CountingChars(probe.table);
        assertEquals(probe.expected, CloseWatch.findState(counted, probe.local, probe.remote));
        long reads = counted.reads;
        long length = probe.table.length();
        assertTrue(reads >= length, name + " examined " + reads + " of " + length);
        assertTrue(reads <= 4L * length, name + " examined " + reads + " characters, table length " + length);

        System.out.println("scan-linear case=" + name + " rows=" + ROWS + " chars=" + length + " samples-ns="
                + samples[0] + "," + samples[1] + "," + samples[2] + "," + samples[3] + "," + samples[4]
                + " slowest-ns=" + slowest + " slowest-ms=" + (slowest / 1_000_000.0) + " reference-ns=" + referenceNs
                + " reference-ms=" + (referenceNs / 1_000_000.0) + " bound-ms=" + (BOUND_NS / 1_000_000)
                + " reads=" + reads + " read-factor=" + (reads / (double) length));
    }

    // Column check: every data row up to 5,000, else 500 keys spread over the table (two linear
    // scans per key are quadratic). Reference: first 1,500 data rows only; every row up to 800, else 48.
    private static int compareLive(String name, String table) {
        final int columnAllMax = 5_000;
        final int columnSample = 500;
        final int referenceAllMax = 800;
        final int referenceLimit = 1_500;
        final int referenceSample = 48;
        List<String[]> keys = dataKeys(table);
        int rows = keys.size();
        int columnKeys = rows <= columnAllMax ? rows : columnSample;
        int[] columnAt = spread(rows, columnKeys);
        assertEquals(columnKeys, columnAt.length, "column sample");
        checkColumns(name, table, keys, columnAt);
        int window = Math.min(referenceLimit, rows);
        int referenceKeys = rows <= referenceAllMax ? window : Math.min(referenceSample, window);
        int[] referenceAt = spread(window, referenceKeys);
        assertEquals(referenceKeys, referenceAt.length, "reference sample");
        for (int index : referenceAt) {
            assertTrue(index < referenceLimit, "reference row " + index);
        }
        int diffs = checkReference(name, table, keys, referenceAt);
        String missingLocal = "FFFFFFFF:FFFF";
        String missingRemote = "EEEEEEEE:EEEE";
        if ("tcp6".equals(name)) {
            missingLocal = "0000000000000000FFFF0000FFFFFFFF:FFFF";
            missingRemote = "0000000000000000FFFF0000EEEEEEEE:EEEE";
        }
        assertNull(columnExact(table, missingLocal, missingRemote));
        assertNull(CloseWatch.findState(table, missingLocal, missingRemote));
        if (lines(table) <= 5_000) {
            assertNull(findState(table, missingLocal, missingRemote));
        }
        System.out.println("live-check table=" + name + " lines=" + lines(table) + " data-rows=" + rows
                + " column-keys=" + columnAt.length + " reference-keys=" + referenceAt.length
                + " reference-window=" + window + " cross-column-diffs=" + diffs);
        return diffs;
    }

    private static void agree(String table, String local, String remote, String expected) {
        assertEquals(expected, columnExact(table, local, remote));
        assertEquals(expected, findState(table, local, remote));
        assertEquals(expected, CloseWatch.findState(table, local, remote));
    }

    private static Probe synthetic(boolean keyOnLast) {
        StringBuilder builder = new StringBuilder((ROWS + 1) * 160);
        builder.append(pad(HEADER.substring(0, HEADER.length() - 1)));
        String local = LOCAL;
        String remote = REMOTE;
        for (int i = 0; i < ROWS; i++) {
            boolean last = keyOnLast && i == ROWS - 1;
            String rowLocal = last ? local : String.format("A%07X:%04X", i, i & 0xffff);
            String rowRemote = last ? remote : String.format("B%07X:%04X", i, (i * 3) & 0xffff);
            String state = last ? "0B" : "01";
            builder.append(row(i, rowLocal, rowRemote, state, 1_000 + i));
        }
        return new Probe(builder.toString(), local, remote, keyOnLast ? "0B" : null);
    }

    private static String row(int sl, String local, String remote, String state, int inode) {
        String body = String.format(
                "%4d: %s %s %s 00000000:00000000 00:00000000 00000000  1000        0 %d 1 0000000000000000 20 4 30 10 -1",
                sl, local, remote, state, inode);
        return pad(body);
    }

    /** Kernel {@code seq_setwidth} pads a short line out to 150 characters. */
    private static String pad(String body) {
        if (body.length() < 150) {
            body = body + " ".repeat(150 - body.length());
        }
        return body + "\n";
    }

    private static String columnExact(String table, String local, String remote) {
        int start = 0;
        int length = table.length();
        while (start < length) {
            int end = table.indexOf('\n', start);
            if (end < 0) {
                end = length;
            }
            List<String> fields = fields(table, start, end);
            if (fields.size() >= 4 && fields.get(1).equals(local) && fields.get(2).equals(remote)) {
                return fields.get(3);
            }
            if (end == length) {
                break;
            }
            start = end + 1;
        }
        return null;
    }

    private static List<String[]> dataKeys(String table) {
        List<String[]> keys = new ArrayList<>();
        int start = 0;
        int length = table.length();
        int line = 0;
        while (start < length) {
            int end = table.indexOf('\n', start);
            if (end < 0) {
                end = length;
            }
            List<String> fields = fields(table, start, end);
            if (line > 0 && fields.size() >= 4) {
                keys.add(new String[] {fields.get(1), fields.get(2), Integer.toString(line)});
            }
            line++;
            if (end == length) {
                break;
            }
            start = end + 1;
        }
        return keys;
    }

    private static List<String> fields(String table, int start, int end) {
        List<String> fields = new ArrayList<>();
        int index = start;
        while (index < end) {
            while (index < end && table.charAt(index) <= ' ') {
                index++;
            }
            if (index >= end) {
                break;
            }
            int from = index;
            while (index < end && table.charAt(index) > ' ') {
                index++;
            }
            fields.add(table.substring(from, index));
        }
        return fields;
    }

    private static int referenceHitLine(String table, String local, String remote) {
        int start = 0;
        int length = table.length();
        int line = 0;
        while (start < length) {
            int end = table.indexOf('\n', start);
            if (end < 0) {
                end = length;
            }
            if (stateOf(table, start, end, local, remote) != null) {
                return line;
            }
            line++;
            if (end == length) {
                break;
            }
            start = end + 1;
        }
        return -1;
    }

    private static String lineAt(String table, int target) {
        int start = 0;
        int length = table.length();
        int line = 0;
        while (start < length) {
            int end = table.indexOf('\n', start);
            if (end < 0) {
                end = length;
            }
            if (line == target) {
                return table.substring(start, end);
            }
            line++;
            if (end == length) {
                break;
            }
            start = end + 1;
        }
        return "";
    }

    private static String matchKind(String line, String local, String remote) {
        int localAt = line.indexOf(local);
        if (localAt < 0) {
            return "no-local";
        }
        int remoteAt = line.indexOf(remote, localAt + local.length());
        if (remoteAt < 0) {
            return "no-remote";
        }
        boolean localWhole = wholeField(line, 1, localAt, local.length());
        boolean remoteWhole = wholeField(line, 2, remoteAt, remote.length());
        if (localWhole && remoteWhole) {
            return "exact-columns";
        }
        if (!localWhole && !remoteWhole) {
            return "both-tokens-off-column";
        }
        if (!localWhole) {
            return "local-off-column";
        }
        return "remote-off-column";
    }

    private static boolean wholeField(String line, int field, int at, int tokenLength) {
        int index = 0;
        int seen = 0;
        int length = line.length();
        while (index < length) {
            while (index < length && line.charAt(index) <= ' ') {
                index++;
            }
            if (index >= length) {
                return false;
            }
            int from = index;
            while (index < length && line.charAt(index) > ' ') {
                index++;
            }
            if (seen == field) {
                return from == at && index - from == tokenLength;
            }
            seen++;
        }
        return false;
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

    private record Probe(String table, String local, String remote, String expected) {}

    /** Counts {@code charAt} calls so the scan can be bounded by table length. */
    private static final class CountingChars implements CharSequence {
        private final String raw;
        private long reads;

        private CountingChars(String raw) {
            this.raw = raw;
        }

        @Override
        public int length() {
            return raw.length();
        }

        @Override
        public char charAt(int index) {
            reads++;
            return raw.charAt(index);
        }

        @Override
        public CharSequence subSequence(int start, int end) {
            return raw.subSequence(start, end);
        }

        @Override
        public String toString() {
            return raw;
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

    /** Prints the case time and fails only past 180 s, so a loaded host does not trip the guard. */
    private static void finishLive(long startedNs, String tcp, String tcp6, int tcpDiffs, int tcp6Diffs) {
        long elapsedNs = System.nanoTime() - startedNs;
        double elapsedMs = elapsedNs / 1_000_000.0;
        System.out.println("live-proc tcp-lines=" + lines(tcp) + " tcp6-lines=" + lines(tcp6) + " tcp-diffs=" + tcpDiffs
                + " tcp6-diffs=" + tcp6Diffs + " elapsed-ms=" + elapsedMs);
        assertTrue(elapsedNs < 180_000_000_000L, "liveProcTables took " + elapsedMs + " ms, guard 180000 ms");
    }

    /** Evenly spaced indexes in {@code [0, window)}, at most {@code count}. */
    private static int[] spread(int window, int count) {
        int n = Math.min(Math.max(count, 0), Math.max(window, 0));
        int[] indexes = new int[n];
        for (int s = 0; s < n; s++) {
            indexes[s] = (int) ((long) s * window / n);
        }
        return indexes;
    }

    private static void checkColumns(String name, String table, List<String[]> keys, int[] indexes) {
        for (int index : indexes) {
            String[] key = keys.get(index);
            String exact = columnExact(table, key[0], key[1]);
            assertEquals(exact, CloseWatch.findState(table, key[0], key[1]),
                    "STOP: column-exact scan mismatch on a live " + name + " row");
        }
    }

    private static int checkReference(String name, String table, List<String[]> keys, int[] indexes) {
        int diffs = 0;
        for (int index : indexes) {
            String[] key = keys.get(index);
            String exact = columnExact(table, key[0], key[1]);
            assertEquals(exact, CloseWatch.findState(table, key[0], key[1]),
                    "STOP: column-exact scan mismatch on a live " + name + " row");
            String reference = findState(table, key[0], key[1]);
            if (!java.util.Objects.equals(exact, reference)) {
                int hit = referenceHitLine(table, key[0], key[1]);
                String kind = hit < 0 ? "none" : matchKind(lineAt(table, hit), key[0], key[1]);
                assertTrue(CROSS_COLUMN_KINDS.contains(kind),
                        "STOP: unbounded scan differs on a kernel " + name + " row without a cross-column match"
                                + " (kind " + kind + ")");
                diffs++;
                System.out.println("live-diff table=" + name + " key-row=" + key[2] + " ref-hit-row=" + hit
                        + " ref-state=" + reference + " exact-state=" + exact + " kind=" + kind);
            }
        }
        return diffs;
    }
}
