import java.util.ArrayList;
import java.util.List;

/** Heap and metaspace fixture for java/perf/jvmrec.py heap_summary (P5-15 item 5b); generate_heap.py runs it. */
public final class HeapFixture {
    public static void main(String[] args) throws Exception {
        List<byte[]> retained = new ArrayList<>();
        long sink = 0;
        for (int round = 0; round < 6; round++) {
            // Short-lived garbage, then a retained step: the heap used after GC grows by about 2 MiB a round.
            for (int i = 0; i < 4_000; i++) {
                byte[] junk = new byte[4096];
                sink += junk.length;
            }
            for (int i = 0; i < 8; i++) {
                retained.add(new byte[256 * 1024]);
            }
            // Metaspace: one more class per round, defined from a lambda.
            Runnable r = () -> { };
            sink += r.getClass().getName().length();
            System.gc();
            Thread.sleep(100);
        }
        System.out.println(sink + retained.size());
    }
}
