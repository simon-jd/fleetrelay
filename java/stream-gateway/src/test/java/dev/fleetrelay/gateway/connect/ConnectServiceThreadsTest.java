package dev.fleetrelay.gateway.connect;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.gateway.GatewayThreads;
import dev.fleetrelay.gateway.ThreadModel;
import dev.fleetrelay.relay.Registry;
import fleetrelay.v1.Relay;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import io.grpc.stub.ServerCallStreamObserver;
import io.grpc.stub.StreamObserver;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/**
 * G2 and G3 per mode (design §3.2): the session thread's type, name and daemon status; the platform mode's
 * RESOURCE_EXHAUSTED refusal beyond the permit budget, before any session work; permits released after the stream
 * ends; the heartbeat ticker's first fire and drop-on-full in both modes.
 */
@Timeout(60)
class ConnectServiceThreadsTest {

    private final List<GatewayThreads> created = new ArrayList<>();

    @BeforeEach
    @AfterEach
    void resetHooks() {
        ConnectHooks.reset();
        created.forEach(GatewayThreads::destroy);
        created.clear();
    }

    @Test
    void defaultModeRunsEachStreamOnAVirtualConnectThread() throws Exception {
        GatewayThreads threads = threads(ThreadModel.VIRTUAL, null);
        Registry registry = new Registry();
        FakeCall call = new FakeCall();
        StreamObserver<Relay.ConnectRequest> inbound = service(threads, registry).connect(call);
        inbound.onError(Status.CANCELLED.asRuntimeException());
        assertThat(call.closed.await(5, TimeUnit.SECONDS)).isTrue();
        assertThat(call.closingThread.isVirtual()).isTrue();
        assertThat(call.closingThread.isDaemon()).isTrue();
        assertThat(call.closingThread.getName()).matches("connect-\\d+");
        assertThat(call.status.getCode()).isEqualTo(Status.Code.CANCELLED);
    }

    @Test
    void platformModeRunsEachStreamOnAPlatformDaemonAndReleasesThePermit() throws Exception {
        GatewayThreads threads = threads(ThreadModel.PLATFORM, GatewayThreads.LAB_BUDGET);
        FakeCall call = new FakeCall();
        StreamObserver<Relay.ConnectRequest> inbound = service(threads, new Registry()).connect(call);
        assertThat(threads.availableSessionPermits()).isEqualTo(29);
        inbound.onError(Status.CANCELLED.asRuntimeException());
        assertThat(call.closed.await(5, TimeUnit.SECONDS)).isTrue();
        assertThat(call.closingThread.isVirtual()).isFalse();
        assertThat(call.closingThread.isDaemon()).isTrue();
        assertThat(call.closingThread.getName()).matches("connect-\\d+");
        call.closingThread.join(5_000);
        assertThat(threads.availableSessionPermits()).isEqualTo(30);
    }

    @Test
    void platformModeRefusesTheStreamBeyondTheBudgetBeforeAnySessionWork() throws Exception {
        GatewayThreads threads = threads(ThreadModel.PLATFORM, GatewayThreads.Budget.forPids(107));
        CountDownLatch release = new CountDownLatch(1);
        List<Thread> holders = new ArrayList<>();
        try {
            for (int i = 0; i < 9; i++) {
                GatewayThreads.SessionThread holder = threads.sessionThread("holder-" + i, () -> {
                    try {
                        release.await();
                    } catch (InterruptedException e) {
                        Thread.currentThread().interrupt();
                    }
                });
                holder.start();
                holders.add(holder.thread());
            }
            Registry registry = new Registry();
            FakeCall call = new FakeCall();
            AtomicInteger cleanups = new AtomicInteger();
            ConnectHooks.beforeExitCleanup = cleanups::incrementAndGet;
            // environment, redis and control are null: any session work would fail loudly.
            StreamObserver<Relay.ConnectRequest> inbound = service(threads, registry).connect(call);
            assertThat(call.closed.getCount()).as("refused synchronously").isZero();
            assertThat(call.errors).hasValue(1);
            assertThat(call.status.getCode()).isEqualTo(Status.Code.RESOURCE_EXHAUSTED);
            assertThat(call.status.getDescription()).isEqualTo("stream thread limit reached");
            assertThat(call.closingThread).isSameAs(Thread.currentThread());
            assertThat(call.onNexts).hasValue(0);
            inbound.onNext(Relay.ConnectRequest.getDefaultInstance());
            inbound.onError(Status.CANCELLED.asRuntimeException());
            inbound.onCompleted();
            assertThat(call.errors).hasValue(1);
            assertThat(cleanups).hasValue(0);
            assertThat(registry.lookup("any")).isNull();
            assertThat(threads.availableSessionPermits()).isZero();
        } finally {
            release.countDown();
            for (Thread holder : holders) {
                holder.join(5_000);
            }
        }
        assertThat(threads.availableSessionPermits()).isEqualTo(9);
    }

    @Test
    void heartbeatFirstFiresOnePeriodAfterStartAndDropsOnFullInBothModes() throws Exception {
        for (ThreadModel mode : ThreadModel.values()) {
            GatewayThreads threads = threads(mode, GatewayThreads.LAB_BUDGET);
            PulseProbe probe = PulseProbe.start(threads, Duration.ofMillis(300));
            try {
                Thread.sleep(150);
                assertThat(probe.poll()).as(mode + " before one period").isFalse();
                awaitPoll(probe, 2_000);
                // Several more periods pass with the slot full: one take, then empty.
                Thread.sleep(700);
                assertThat(probe.take()).as(mode.name()).isTrue();
                assertThat(probe.take()).as(mode + " drop on full").isFalse();
                probe.stop();
                Thread.sleep(500);
                assertThat(probe.poll()).as(mode + " stopped").isFalse();
            } finally {
                probe.stop();
            }
        }
    }

    @Test
    void platformHeartbeatUsesTheSharedSchedulerAndTheFiveSecondPeriod() throws Exception {
        GatewayThreads threads = threads(ThreadModel.PLATFORM, GatewayThreads.LAB_BUDGET);
        PulseProbe probe = PulseProbe.start(threads, Duration.ofSeconds(5));
        long start = System.nanoTime();
        try {
            assertThat(((java.util.concurrent.ScheduledThreadPoolExecutor) threads.heartbeat()).getQueue()).hasSize(1);
            Thread.sleep(4_500);
            assertThat(probe.poll()).isFalse();
            awaitPoll(probe, 2_000);
            assertThat(TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - start)).isGreaterThanOrEqualTo(5_000);
        } finally {
            probe.stop();
        }
        assertThat(((java.util.concurrent.ScheduledThreadPoolExecutor) threads.heartbeat()).getQueue()).isEmpty();
    }

    private GatewayThreads threads(ThreadModel mode, GatewayThreads.Budget budget) {
        GatewayThreads threads = new GatewayThreads(mode, budget);
        created.add(threads);
        return threads;
    }

    private static ConnectService service(GatewayThreads threads, Registry registry) {
        return new ConnectService(null, null, registry, null, threads);
    }

    private static void awaitPoll(PulseProbe probe, long millis) throws InterruptedException {
        long deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(millis);
        while (!probe.poll() && System.nanoTime() < deadline) {
            Thread.sleep(5);
        }
        assertThat(probe.poll()).isTrue();
    }

    /** A server call that records how and on which thread it was closed. */
    private static final class FakeCall extends ServerCallStreamObserver<Relay.ConnectResponse> {
        final CountDownLatch closed = new CountDownLatch(1);
        final AtomicInteger errors = new AtomicInteger();
        final AtomicInteger onNexts = new AtomicInteger();
        volatile Status status;
        volatile Thread closingThread;

        @Override
        public boolean isCancelled() {
            return false;
        }

        @Override
        public void setOnCancelHandler(Runnable onCancelHandler) {
        }

        @Override
        public void setCompression(String compression) {
        }

        @Override
        public boolean isReady() {
            return true;
        }

        @Override
        public void setOnReadyHandler(Runnable onReadyHandler) {
        }

        @Override
        public void disableAutoInboundFlowControl() {
        }

        @Override
        public void request(int count) {
        }

        @Override
        public void setMessageCompression(boolean enable) {
        }

        @Override
        public void onNext(Relay.ConnectResponse value) {
            onNexts.incrementAndGet();
        }

        @Override
        public void onError(Throwable t) {
            errors.incrementAndGet();
            status = t instanceof StatusRuntimeException sre ? sre.getStatus() : Status.fromThrowable(t);
            closingThread = Thread.currentThread();
            closed.countDown();
        }

        @Override
        public void onCompleted() {
            closingThread = Thread.currentThread();
            closed.countDown();
        }
    }
}
