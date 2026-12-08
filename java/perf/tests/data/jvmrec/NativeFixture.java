import java.lang.reflect.Field;
import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.List;

/**
 * Fixture program for java/perf/tests/data/jvmrec/generate_native.py: holds direct memory allocated two ways, so the
 * native-memory events show where each lands. Step 1 allocates 16 MiB through ByteBuffer.allocateDirect (counted by
 * the JDK's direct-buffer pool); step 2 allocates 24 MiB through sun.misc.Unsafe.allocateMemory (what a library that
 * manages its own direct memory does; not counted by the pool). Usage: java NativeFixture SECONDS.
 */
public final class NativeFixture {
    public static void main(String[] args) throws Exception {
        long seconds = Long.parseLong(args[0]);
        List<ByteBuffer> buffers = new ArrayList<>();
        Thread.sleep(1200);
        for (int i = 0; i < 4; i++) {
            ByteBuffer buffer = ByteBuffer.allocateDirect(4 << 20);
            for (int p = 0; p < buffer.capacity(); p += 4096) {
                buffer.put(p, (byte) 1);
            }
            buffers.add(buffer);
        }
        Thread.sleep(1200);
        Field field = Class.forName("sun.misc.Unsafe").getDeclaredField("theUnsafe");
        field.setAccessible(true);
        sun.misc.Unsafe unsafe = (sun.misc.Unsafe) field.get(null);
        long size = 24L << 20;
        long address = unsafe.allocateMemory(size);
        unsafe.setMemory(address, size, (byte) 1);
        Thread.sleep(Math.max(0, seconds * 1000 - 2400));
        System.out.println("direct buffers " + buffers.size() + ", unsafe bytes " + size);
        unsafe.freeMemory(address);
    }
}
