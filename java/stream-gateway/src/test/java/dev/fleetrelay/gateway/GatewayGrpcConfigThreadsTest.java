package dev.fleetrelay.gateway;

import static org.assertj.core.api.Assertions.assertThat;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Future;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/** G1: the gRPC server executor in each mode (design §3.2). */
@Timeout(60)
class GatewayGrpcConfigThreadsTest {

    @Test
    void defaultModeIsTheVirtualThreadPerTaskExecutor() throws Exception {
        GatewayGrpcConfig config = new GatewayGrpcConfig();
        try (ExecutorService executor = config.grpcVirtualThreadExecutor(new GatewayThreads(ThreadModel.VIRTUAL, null))) {
            assertThat(executor).isNotInstanceOf(ThreadPoolExecutor.class);
            Thread first = threadOf(executor);
            Thread second = threadOf(executor);
            assertThat(first.isVirtual()).isTrue();
            assertThat(first.getName()).startsWith("grpc-vt-");
            assertThat(second).isNotSameAs(first);
        }
    }

    @Test
    void platformModeIsAFixedPrestartedPoolOfC() throws Exception {
        GatewayThreads threads = new GatewayThreads(ThreadModel.PLATFORM, GatewayThreads.LAB_BUDGET);
        ExecutorService executor = new GatewayGrpcConfig().grpcVirtualThreadExecutor(threads);
        try {
            ThreadPoolExecutor pool = (ThreadPoolExecutor) executor;
            assertThat(pool.getCorePoolSize()).isEqualTo(16);
            assertThat(pool.getMaximumPoolSize()).isEqualTo(16);
            assertThat(pool.getPoolSize()).isEqualTo(16);
            Thread thread = threadOf(executor);
            assertThat(thread.isVirtual()).isFalse();
            assertThat(thread.isDaemon()).isTrue();
            assertThat(thread.getName()).matches("grpc-pt-\\d+");
        } finally {
            executor.close();
            threads.destroy();
        }
    }

    @Test
    void aboveCCallsACallbackWaitsForAThreadAndNothingIsRejected() throws Exception {
        GatewayThreads threads = new GatewayThreads(ThreadModel.PLATFORM, GatewayThreads.LAB_BUDGET);
        ExecutorService executor = threads.newGrpcExecutor();
        CountDownLatch release = new CountDownLatch(1);
        CountDownLatch allBlocked = new CountDownLatch(16);
        try {
            List<Future<?>> blocked = new ArrayList<>();
            for (int i = 0; i < 16; i++) {
                blocked.add(executor.submit(() -> {
                    allBlocked.countDown();
                    release.await();
                    return null;
                }));
            }
            assertThat(allBlocked.await(5, TimeUnit.SECONDS)).isTrue();
            CountDownLatch extraRan = new CountDownLatch(1);
            executor.execute(extraRan::countDown);
            assertThat(extraRan.await(300, TimeUnit.MILLISECONDS)).as("queued behind C blocked callbacks").isFalse();
            assertThat(((ThreadPoolExecutor) executor).getQueue()).hasSize(1);
            release.countDown();
            assertThat(extraRan.await(5, TimeUnit.SECONDS)).isTrue();
            for (Future<?> f : blocked) {
                f.get(5, TimeUnit.SECONDS);
            }
        } finally {
            release.countDown();
            executor.close();
            threads.destroy();
        }
    }

    @Test
    void closeLetsRunningAndQueuedTasksFinishWithoutInterrupt() throws Exception {
        GatewayThreads threads = new GatewayThreads(ThreadModel.PLATFORM, GatewayThreads.LAB_BUDGET);
        ExecutorService executor = threads.newGrpcExecutor();
        CountDownLatch started = new CountDownLatch(1);
        AtomicReference<Boolean> interrupted = new AtomicReference<>();
        executor.execute(() -> {
            started.countDown();
            try {
                Thread.sleep(200);
                interrupted.set(false);
            } catch (InterruptedException e) {
                interrupted.set(true);
            }
        });
        assertThat(started.await(5, TimeUnit.SECONDS)).isTrue();
        executor.close();
        assertThat(executor.isTerminated()).isTrue();
        assertThat(interrupted.get()).isFalse();
        threads.destroy();
    }

    private static Thread threadOf(ExecutorService executor) throws Exception {
        AtomicReference<Thread> seen = new AtomicReference<>();
        executor.submit(() -> seen.set(Thread.currentThread())).get(5, TimeUnit.SECONDS);
        return seen.get();
    }
}
