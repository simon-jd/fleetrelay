import java.nio.file.Files;
import java.nio.file.Path;

/**
 * Times one CloseWatch-style pass over the kernel TCP tables: two full reads and a per-line token scan.
 * A missing token forces every line to walk the rest of the table, matching a 4-tuple that is not on that line.
 */
public final class P49ProcTime {

    public static void main(String[] args) throws Exception {
        int passes = args.length > 0 ? Integer.parseInt(args[0]) : 3;
        long total = 0;
        int tcpLines = 0;
        int tcp6Lines = 0;
        int finished = 0;
        boolean capped = false;
        for (int i = 0; i < passes; i++) {
            long start = System.nanoTime();
            String tcp = Files.readString(Path.of("/proc/net/tcp"));
            String tcp6 = Files.readString(Path.of("/proc/net/tcp6"));
            tcpLines = countLines(tcp);
            tcp6Lines = countLines(tcp6);
            long deadline = start + 2_000_000_000L;
            capped = !scan(tcp, "0100007F:DEAD", deadline) || !scan(tcp6, "0000000000000000FFFF00000100007F:DEAD", deadline);
            total += System.nanoTime() - start;
            finished++;
            if (capped) {
                break;
            }
        }
        long ms = total / finished / 1_000_000L;
        System.out.println("proc-scan-ms=" + ms + " tcp-lines=" + tcpLines + " tcp6-lines=" + tcp6Lines
                + " passes=" + finished + " capped=" + capped);
    }

    private static int countLines(String table) {
        int n = 0;
        for (int i = 0; i < table.length(); i++) {
            if (table.charAt(i) == '\n') {
                n++;
            }
        }
        return n;
    }

    /** False when {@code deadline} (nanoTime) passes before the scan finishes. */
    private static boolean scan(String table, String token, long deadline) {
        int start = 0;
        int length = table.length();
        int lines = 0;
        while (start < length) {
            if ((lines++ & 63) == 0 && System.nanoTime() > deadline) {
                return false;
            }
            int end = table.indexOf('\n', start);
            if (end < 0) {
                end = length;
            }
            int at = table.indexOf(token, start);
            if (at >= 0 && at + token.length() <= end) {
                return true;
            }
            start = end + 1;
        }
        return true;
    }
}
