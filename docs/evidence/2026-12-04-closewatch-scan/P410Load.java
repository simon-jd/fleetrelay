/** Busy platform threads. The launcher puts p410-load on the java command line. */
public final class P410Load {

    public static void main(String[] args) throws InterruptedException {
        int n = 16;
        if (args.length > 0) {
            n = Integer.parseInt(args[0]);
        }
        if (n < 16) {
            throw new IllegalArgumentException("need at least 16 threads");
        }
        Thread[] threads = new Thread[n];
        for (int i = 0; i < n; i++) {
            threads[i] = Thread.ofPlatform().name("p410-load-" + i).start(() -> {
                long x = 0x9E3779B97F4A7C15L;
                while (!Thread.currentThread().isInterrupted()) {
                    x ^= x << 13;
                    x ^= x >>> 7;
                    x ^= x << 17;
                }
            });
        }
        System.out.println("p410-load threads=" + n);
        System.out.flush();
        for (Thread thread : threads) {
            thread.join();
        }
    }
}
