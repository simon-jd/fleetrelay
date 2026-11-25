package dev.fleetrelay.spike;

import java.lang.management.BufferPoolMXBean;
import java.lang.management.ManagementFactory;
import java.lang.management.MemoryPoolMXBean;
import java.lang.management.MemoryUsage;
import java.util.LinkedHashMap;
import java.util.Map;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

/** /readyz for the compose healthcheck plus a JSON snapshot of JVM memory/threads for the evidence script. */
@RestController
class ProbeController {

    private final EchoRelayService relay;

    ProbeController(EchoRelayService relay) {
        this.relay = relay;
    }

    @GetMapping("/readyz")
    ResponseEntity<String> readyz() {
        return ResponseEntity.ok("ok\n");
    }

    @GetMapping("/spike/stats")
    Map<String, Object> stats() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("active_streams", relay.activeStreams.get());
        m.put("streams_opened", relay.streamsOpened.get());
        m.put("frames_in", relay.framesIn.get());
        m.put("frames_out", relay.framesOut.get());
        m.put("frames_handled_on_virtual_thread", relay.handlerOnVirtualThread.get());
        m.put("http_handler_virtual", Thread.currentThread().isVirtual());
        m.put("platform_threads_live", ManagementFactory.getThreadMXBean().getThreadCount());
        m.put("platform_threads_peak", ManagementFactory.getThreadMXBean().getPeakThreadCount());
        var mem = ManagementFactory.getMemoryMXBean();
        m.put("heap_used_mib", mib(mem.getHeapMemoryUsage().getUsed()));
        m.put("heap_committed_mib", mib(mem.getHeapMemoryUsage().getCommitted()));
        m.put("heap_max_mib", mib(mem.getHeapMemoryUsage().getMax()));
        m.put("nonheap_committed_mib", mib(mem.getNonHeapMemoryUsage().getCommitted()));
        for (MemoryPoolMXBean p : ManagementFactory.getMemoryPoolMXBeans()) {
            MemoryUsage u = p.getUsage();
            if (u != null) {
                m.put("pool." + p.getName().replace(' ', '_') + "_committed_mib", mib(u.getCommitted()));
            }
        }
        for (BufferPoolMXBean b : ManagementFactory.getPlatformMXBeans(BufferPoolMXBean.class)) {
            m.put("buffer." + b.getName().replace(' ', '_') + "_mib", mib(b.getMemoryUsed()));
        }
        // Netty allocates direct memory itself (not visible in BufferPoolMXBean); this is its own counter.
        m.put("netty_used_direct_mib", mib(io.netty.util.internal.PlatformDependent.usedDirectMemory()));
        m.put("netty_max_direct_mib", mib(io.netty.util.internal.PlatformDependent.maxDirectMemory()));
        m.put("gc",ManagementFactory.getGarbageCollectorMXBeans().stream()
                .map(g -> g.getName() + ":" + g.getCollectionCount() + "/" + g.getCollectionTime() + "ms").toList());
        m.put("input_args", ManagementFactory.getRuntimeMXBean().getInputArguments());
        m.put("uptime_ms", ManagementFactory.getRuntimeMXBean().getUptime());
        return m;
    }

    private static double mib(long bytes) {
        return Math.round(bytes / 1048576.0 * 10) / 10.0;
    }
}
