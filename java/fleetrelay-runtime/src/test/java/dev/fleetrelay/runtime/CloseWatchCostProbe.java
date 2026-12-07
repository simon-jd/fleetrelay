package dev.fleetrelay.runtime;

import jakarta.servlet.http.HttpServletRequest;
import java.lang.management.ManagementFactory;
import java.lang.reflect.Proxy;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * Diagnostic probe, not a test: holds {@code watches} CloseWatch instances on real loopback connections that stay
 * ESTABLISHED and prints the JVM's CPU time over a measured window. It uses only the public API, so the same probe
 * runs against any CloseWatch version. Run it with {@code -XX:ActiveProcessorCount=1}; count table reads from outside
 * (for example by tracing {@code openat} of {@code /proc/net/tcp*} between the printed window bounds).
 *
 * <p>Usage: {@code CloseWatchCostProbe [watches=20] [warmupSeconds=2] [seconds=10]}
 */
public final class CloseWatchCostProbe {

    private CloseWatchCostProbe() {}

    public static void main(String[] args) throws Exception {
        int watches = args.length > 0 ? Integer.parseInt(args[0]) : 20;
        long warmup = args.length > 1 ? Long.parseLong(args[1]) : 2;
        long seconds = args.length > 2 ? Long.parseLong(args[2]) : 10;
        com.sun.management.OperatingSystemMXBean os =
                (com.sun.management.OperatingSystemMXBean) ManagementFactory.getOperatingSystemMXBean();
        InetAddress loopback = InetAddress.getByName("127.0.0.1");
        List<Socket> sockets = new ArrayList<>();
        List<CloseWatch> started = new ArrayList<>();
        List<Ctx> contexts = new ArrayList<>();
        try (ServerSocket server = new ServerSocket(0, 2 * watches, loopback)) {
            for (int i = 0; i < watches; i++) {
                Socket client = new Socket(loopback, server.getLocalPort());
                Socket accepted = server.accept();
                sockets.add(client);
                sockets.add(accepted);
                Ctx ctx = Ctx.background().withCancel();
                contexts.add(ctx);
                started.add(CloseWatch.start(request(accepted), ctx));
            }
            Thread.sleep(warmup * 1000);
            long cpu0 = os.getProcessCpuTime();
            long wall0 = System.nanoTime();
            double epoch0 = System.currentTimeMillis() / 1000.0;
            Thread.sleep(seconds * 1000);
            long cpu1 = os.getProcessCpuTime();
            long wall1 = System.nanoTime();
            double epoch1 = System.currentTimeMillis() / 1000.0;
            int cancelled = 0;
            for (Ctx ctx : contexts) {
                if (ctx.isDone()) {
                    cancelled++;
                }
            }
            double wall = (wall1 - wall0) / 1e9;
            double cpu = (cpu1 - cpu0) / 1e9;
            System.out.printf(Locale.ROOT,
                    "watches=%d processors=%d window_epoch=%.3f..%.3f wall_s=%.3f cpu_s=%.3f cpu_per_wall=%.4f"
                            + " cancelled=%d%n",
                    watches, Runtime.getRuntime().availableProcessors(), epoch0, epoch1, wall, cpu, cpu / wall,
                    cancelled);
        } finally {
            for (CloseWatch watch : started) {
                watch.stop();
            }
            for (Socket socket : sockets) {
                socket.close();
            }
        }
    }

    private static HttpServletRequest request(Socket accepted) {
        return (HttpServletRequest) Proxy.newProxyInstance(CloseWatchCostProbe.class.getClassLoader(),
                new Class<?>[] {HttpServletRequest.class}, (proxy, method, args) -> switch (method.getName()) {
                    case "getLocalAddr" -> accepted.getLocalAddress().getHostAddress();
                    case "getRemoteAddr" -> accepted.getInetAddress().getHostAddress();
                    case "getLocalPort" -> accepted.getLocalPort();
                    case "getRemotePort" -> accepted.getPort();
                    default -> throw new UnsupportedOperationException(method.getName());
                });
    }
}
