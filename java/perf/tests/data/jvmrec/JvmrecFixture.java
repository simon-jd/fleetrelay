// Source of the JVM-record fixtures in this directory (see generate.py). Not part of any build: run with the
// source launcher. It allocates for the given milliseconds, starts a few platform threads, pins one virtual thread
// (a class initializer that sleeps: a virtual thread cannot unmount while it runs one) and holds a 4 MiB direct buffer
// (NMT counts it under Other), then calls System.gc() once (a full pause) and exits.
import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.List;

public class JvmrecFixture {
    static final class SlowInit {
        static {
            try {
                Thread.sleep(40);
            } catch (InterruptedException e) {
                throw new IllegalStateException(e);
            }
        }

        static void touch() {
        }
    }

    static volatile Object sink;

    public static void main(String[] args) throws Exception {
        long end = System.nanoTime() + Long.parseLong(args.length > 0 ? args[0] : "1000") * 1_000_000L;
        Thread pinner = Thread.ofVirtual().name("pinner").start(SlowInit::touch);
        ByteBuffer direct = ByteBuffer.allocateDirect(4 << 20);
        List<byte[]> keep = new ArrayList<>();
        int i = 0;
        while (System.nanoTime() < end) {
            sink = new byte[4096 + (i % 64) * 128];
            if (i % 100 == 0) {
                keep.add(new byte[32 * 1024]);
                if (keep.size() > 1500) {
                    keep.subList(0, 500).clear();
                }
            }
            if (i % 100_000 == 0) {
                Thread worker = new Thread(() -> { }, "worker-" + i);
                worker.start();
                worker.join();
            }
            i++;
        }
        pinner.join();
        System.gc();
        System.out.println("allocated " + i + " direct " + direct.capacity());
    }
}
