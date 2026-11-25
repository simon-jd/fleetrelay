package dev.fleetrelay.spike.client;

import com.google.protobuf.Struct;
import com.google.protobuf.Value;
import fleetrelay.v1.DeviceRelayServiceGrpc;
import fleetrelay.v1.Relay;
import io.grpc.ManagedChannel;
import io.grpc.ManagedChannelBuilder;
import io.grpc.stub.StreamObserver;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Queue;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import org.HdrHistogram.Histogram;
import org.HdrHistogram.Recorder;

/**
 * Host-side driver for the spike: opens N concurrent Connect bidi streams and sends a frame on each every
 * interval; the server answers every frame, so request/response pairs are matched in order per stream.
 *
 * <p>Run from the fat jar:
 * {@code java -Dloader.main=dev.fleetrelay.spike.client.LoadClient -cp spike.jar
 * org.springframework.boot.loader.launch.PropertiesLauncher --target 127.0.0.1:PORT --streams 200}
 */
public final class LoadClient {

    public static void main(String[] argv) throws Exception {
        Map<String, String> a = parse(argv);
        String target = a.getOrDefault("target", "127.0.0.1:9090");
        int streams = Integer.parseInt(a.getOrDefault("streams", "200"));
        int channels = Integer.parseInt(a.getOrDefault("channels", String.valueOf(streams)));
        long intervalMs = Long.parseLong(a.getOrDefault("interval-ms", "100"));
        long durationS = Long.parseLong(a.getOrDefault("duration-s", "180"));
        long reportS = Long.parseLong(a.getOrDefault("report-s", "15"));
        System.out.printf("params target=%s streams=%d channels=%d interval_ms=%d duration_s=%d (offered %.0f frames/s)%n",
                target, streams, channels, intervalMs, durationS, streams * 1000.0 / intervalMs);

        List<ManagedChannel> chans = new ArrayList<>();
        for (int i = 0; i < channels; i++) {
            chans.add(ManagedChannelBuilder.forTarget(target).usePlaintext().build());
        }
        Recorder interval = new Recorder(3);
        Histogram total = new Histogram(3);
        AtomicLong sent = new AtomicLong();
        AtomicLong received = new AtomicLong();
        AtomicLong errors = new AtomicLong();
        AtomicInteger active = new AtomicInteger();
        ScheduledExecutorService sched = Executors.newScheduledThreadPool(4);

        List<StreamObserver<Relay.ConnectRequest>> senders = new ArrayList<>();
        for (int s = 0; s < streams; s++) {
            Queue<Long> inflight = new ConcurrentLinkedQueue<>();
            var stub = DeviceRelayServiceGrpc.newStub(chans.get(s % channels));
            StreamObserver<Relay.ConnectRequest> req = stub.connect(new StreamObserver<>() {
                @Override
                public void onNext(Relay.ConnectResponse r) {
                    Long t0 = inflight.poll();
                    if (t0 != null) {
                        interval.recordValue(Math.max(1, (System.nanoTime() - t0) / 1000));
                    }
                    received.incrementAndGet();
                }

                @Override
                public void onError(Throwable t) {
                    errors.incrementAndGet();
                    active.decrementAndGet();
                    System.out.println("stream error: " + t);
                }

                @Override
                public void onCompleted() {
                    active.decrementAndGet();
                }
            });
            active.incrementAndGet();
            senders.add(req);
            String device = "spike-device-" + s;
            inflight.add(System.nanoTime());
            synchronized (req) {
                req.onNext(Relay.ConnectRequest.newBuilder()
                        .setHello(Relay.DeviceHello.newBuilder().setDeviceId(device).setAdapter("spike"))
                        .build());
            }
            sent.incrementAndGet();
            AtomicLong n = new AtomicLong();
            long jitter = (long) (Math.random() * intervalMs);
            sched.scheduleAtFixedRate(() -> {
                long i = n.incrementAndGet();
                Relay.ConnectRequest frame;
                if (i % 10 == 0) {
                    frame = Relay.ConnectRequest.newBuilder().setCommandAck(Relay.CommandAck.newBuilder()
                            .setCommandId("cmd-" + i).setDeviceId(device).setLeaseEpoch(1)
                            .setResult(Relay.AckResult.ACK_RESULT_SUCCEEDED)).build();
                } else if (i % 5 == 0) {
                    frame = Relay.ConnectRequest.newBuilder().setTelemetry(Relay.Telemetry.newBuilder()
                            .setTopic("temp").setFields(Struct.newBuilder()
                                    .putFields("celsius", Value.newBuilder().setNumberValue(21.5).build()))).build();
                } else {
                    frame = Relay.ConnectRequest.newBuilder()
                            .setHeartbeat(Relay.Heartbeat.newBuilder().setSessionGeneration(1)).build();
                }
                try {
                    inflight.add(System.nanoTime());
                    synchronized (req) {
                        req.onNext(frame);
                    }
                    sent.incrementAndGet();
                } catch (RuntimeException e) {
                    errors.incrementAndGet();
                }
            }, jitter, intervalMs, TimeUnit.MILLISECONDS);
        }

        long start = System.nanoTime();
        long end = start + TimeUnit.SECONDS.toNanos(durationS);
        while (System.nanoTime() < end) {
            Thread.sleep(Math.min(TimeUnit.SECONDS.toMillis(reportS), TimeUnit.NANOSECONDS.toMillis(end - System.nanoTime()) + 1));
            Histogram h = interval.getIntervalHistogram();
            total.add(h);
            System.out.printf("t=%3ds active=%d sent=%d received=%d errors=%d interval_rtt_us p50=%d p99=%d p999=%d max=%d%n",
                    TimeUnit.NANOSECONDS.toSeconds(System.nanoTime() - start), active.get(), sent.get(), received.get(),
                    errors.get(), h.getValueAtPercentile(50), h.getValueAtPercentile(99),
                    h.getValueAtPercentile(99.9), h.getMaxValue());
        }
        sched.shutdownNow();
        for (StreamObserver<Relay.ConnectRequest> r : senders) {
            try {
                synchronized (r) {
                    r.onCompleted();
                }
            } catch (RuntimeException ignored) {
                // stream already failed
            }
        }
        Thread.sleep(1000);
        total.add(interval.getIntervalHistogram());
        for (ManagedChannel c : chans) {
            c.shutdownNow();
        }
        System.out.printf("summary streams=%d sent=%d received=%d errors=%d rtt_us p50=%d p90=%d p99=%d p999=%d max=%d count=%d%n",
                streams, sent.get(), received.get(), errors.get(), total.getValueAtPercentile(50),
                total.getValueAtPercentile(90), total.getValueAtPercentile(99), total.getValueAtPercentile(99.9),
                total.getMaxValue(), total.getTotalCount());
        System.exit(errors.get() == 0 ? 0 : 1);
    }

    private static Map<String, String> parse(String[] argv) {
        Map<String, String> m = new HashMap<>();
        for (int i = 0; i + 1 < argv.length; i += 2) {
            m.put(argv[i].replaceFirst("^--", ""), argv[i + 1]);
        }
        return m;
    }
}
