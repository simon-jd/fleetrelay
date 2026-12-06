import java.nio.file.Files;
import java.nio.file.Path;

/** Times the column-exact scan and the unbounded scan. Prints row counts and milliseconds only. */
public final class ScanBench {

    private static final int ROWS = 20_000;
    private static final String LOCAL = "0100007F:1F90";
    private static final String REMOTE = "0100007F:C3A4";
    private static final String HEADER =
            "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode";

    public static void main(String[] args) throws Exception {
        String missing = synthetic(false);
        String last = synthetic(true);
        check("synthetic-missing", missing, LOCAL, REMOTE, null);
        check("synthetic-last", last, LOCAL, REMOTE, "0B");
        timePair("synthetic-missing", missing, LOCAL, REMOTE);
        timePair("synthetic-last", last, LOCAL, REMOTE);

        String tcp = Files.readString(Path.of("/proc/net/tcp"));
        String tcp6 = Files.readString(Path.of("/proc/net/tcp6"));
        System.out.println("live-lines tcp=" + lines(tcp) + " tcp6=" + lines(tcp6));
        String miss6Local = "0000000000000000FFFF0000FFFFFFFF:FFFF";
        String miss6Remote = "0000000000000000FFFF0000EEEEEEEE:EEEE";
        check("live-tcp", tcp, "FFFFFFFF:FFFF", "EEEEEEEE:EEEE", null);
        check("live-tcp6", tcp6, miss6Local, miss6Remote, null);
        timePair("live-tcp", tcp, "FFFFFFFF:FFFF", "EEEEEEEE:EEEE");
        timePair("live-tcp6", tcp6, miss6Local, miss6Remote);
    }

    private static void check(String name, String table, String local, String remote, String expected) {
        String neu = findStateNew(table, local, remote);
        String old = findStateOld(table, local, remote);
        if ((expected == null) != (neu == null) || (expected != null && !expected.equals(neu)) || !same(neu, old)) {
            throw new IllegalStateException(name + " new=" + neu + " old=" + old + " expected=" + expected);
        }
        System.out.println("check " + name + " rows-or-lines=" + lines(table) + " chars=" + table.length() + " ok");
    }

    private static void timePair(String name, String table, String local, String remote) {
        time(name + "-new", table, local, remote, true);
        time(name + "-old", table, local, remote, false);
    }

    private static void time(String name, String table, String local, String remote, boolean neu) {
        long[] samples = new long[5];
        long slowest = 0;
        for (int i = 0; i < 3; i++) {
            if (neu) {
                findStateNew(table, local, remote);
            } else {
                findStateOld(table, local, remote);
            }
        }
        for (int i = 0; i < samples.length; i++) {
            long started = System.nanoTime();
            if (neu) {
                findStateNew(table, local, remote);
            } else {
                findStateOld(table, local, remote);
            }
            samples[i] = System.nanoTime() - started;
            if (samples[i] > slowest) {
                slowest = samples[i];
            }
        }
        System.out.println("sample " + name + " chars=" + table.length() + " ms=" + ms(samples[0]) + "," + ms(samples[1])
                + "," + ms(samples[2]) + "," + ms(samples[3]) + "," + ms(samples[4]) + " slowest-ms=" + ms(slowest));
    }

    private static String ms(long nanos) {
        return String.format("%.3f", nanos / 1_000_000.0);
    }

    private static boolean same(String left, String right) {
        return left == null ? right == null : left.equals(right);
    }

    private static String synthetic(boolean keyOnLast) {
        StringBuilder builder = new StringBuilder((ROWS + 1) * 160);
        builder.append(pad(HEADER));
        for (int i = 0; i < ROWS; i++) {
            boolean last = keyOnLast && i == ROWS - 1;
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

    static String findStateNew(CharSequence table, String local, String remote) {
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

    private static String findStateOld(String table, String local, String remote) {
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
