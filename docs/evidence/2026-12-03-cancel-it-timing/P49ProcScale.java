import java.nio.file.Files;
import java.nio.file.Path;

/** Time the CloseWatch line scan on prefixes of the current /proc/net/tcp snapshot. */
public final class P49ProcScale {

    public static void main(String[] args) throws Exception {
        String tcp = Files.readString(Path.of("/proc/net/tcp"));
        String[] lines = tcp.split("\n", -1);
        int[] sizes = {200, 500, 1000, 2000, 4000, 8000, 16000};
        for (int size : sizes) {
            if (size >= lines.length) {
                System.out.println("prefix-lines=" + size + " skipped have=" + lines.length);
                continue;
            }
            StringBuilder b = new StringBuilder(size * 80);
            for (int i = 0; i < size; i++) {
                b.append(lines[i]).append('\n');
            }
            String table = b.toString();
            long start = System.nanoTime();
            boolean done = scan(table, "0100007F:DEAD", start + 3_000_000_000L);
            long ms = (System.nanoTime() - start) / 1_000_000L;
            System.out.println("prefix-lines=" + size + " scan-ms=" + ms + " finished=" + done);
        }
    }

    private static boolean scan(String table, String token, long deadline) {
        int start = 0;
        int length = table.length();
        int lines = 0;
        while (start < length) {
            if ((lines++ & 31) == 0 && System.nanoTime() > deadline) {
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
