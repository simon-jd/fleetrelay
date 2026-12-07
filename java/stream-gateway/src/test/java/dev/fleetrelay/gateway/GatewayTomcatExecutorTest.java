package dev.fleetrelay.gateway;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.gateway.support.GatewayLab;
import java.lang.reflect.Method;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executor;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import org.apache.coyote.ProtocolHandler;
import org.apache.coyote.http11.Http11NioProtocol;
import org.apache.tomcat.util.threads.VirtualThreadExecutor;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.tomcat.TomcatProtocolHandlerCustomizer;
import org.springframework.boot.tomcat.TomcatWebServer;
import org.springframework.boot.web.server.servlet.context.ServletWebServerApplicationContext;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Conditional;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ContextConfiguration;

/**
 * G4 (design §3.3): Tomcat's request executor per mode. The unit cases run in any mode; the context case checks the
 * running gateway against the JVM's mode, so this class asserts the default context and
 * {@code GatewayTomcatExecutorPlatformIT} (the same class in the platform execution) asserts the platform context:
 * it starts, the protocol handler's executor is the platform pool, and the gRPC executor is the {@code grpc-pt} pool.
 */
@SpringBootTest(classes = GatewayApplication.class, webEnvironment = SpringBootTest.WebEnvironment.DEFINED_PORT)
@ContextConfiguration(initializers = GatewayTomcatExecutorTest.Init.class)
@DirtiesContext(classMode = DirtiesContext.ClassMode.AFTER_CLASS)
@Timeout(60)
class GatewayTomcatExecutorTest {

    public static class Init extends GatewayLab {
        public Init() {
            super("GatewayTomcatExecutorTest");
        }
    }

    @Autowired
    ServletWebServerApplicationContext context;

    @Test
    void platformCustomizerSetsTheHolderPoolAsAnExternalExecutor() throws Exception {
        GatewayThreads threads = new GatewayThreads(ThreadModel.PLATFORM, GatewayThreads.LAB_BUDGET);
        GatewayTomcatThreads config = new GatewayTomcatThreads();
        GatewayTomcatThreads.Pool pool = config.gatewayTomcatPool(threads);
        try {
            TomcatProtocolHandlerCustomizer<ProtocolHandler> customizer = config.gatewayTomcatExecutor(pool);
            Http11NioProtocol protocol = new Http11NioProtocol();
            customizer.customize(protocol);
            assertThat(protocol.getExecutor()).isSameAs(pool.executor());
            ThreadPoolExecutor executor = pool.executor();
            assertThat(executor.getCorePoolSize()).isEqualTo(24);
            assertThat(executor.getMaximumPoolSize()).isEqualTo(24);
            assertThat(executor.getPoolSize()).isEqualTo(24);
            AtomicReference<Thread> seen = new AtomicReference<>();
            executor.submit(() -> seen.set(Thread.currentThread())).get(5, TimeUnit.SECONDS);
            assertThat(seen.get().isVirtual()).isFalse();
            assertThat(seen.get().isDaemon()).isTrue();
            assertThat(seen.get().getName()).matches("http-pt-\\d+");
        } finally {
            pool.shutdown();
            threads.destroy();
        }
        assertThat(pool.executor().isShutdown()).isTrue();
    }

    @Test
    void holdersDestroyMethodInterruptsNoRunningRequest() throws Exception {
        GatewayThreads threads = new GatewayThreads(ThreadModel.PLATFORM, GatewayThreads.LAB_BUDGET);
        GatewayTomcatThreads.Pool pool = new GatewayTomcatThreads().gatewayTomcatPool(threads);
        ThreadPoolExecutor executor = pool.executor();
        CountDownLatch running = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        AtomicBoolean interrupted = new AtomicBoolean();
        AtomicBoolean completed = new AtomicBoolean();
        try {
            executor.execute(() -> {
                running.countDown();
                try {
                    release.await(10, TimeUnit.SECONDS);
                    completed.set(true);
                } catch (InterruptedException e) {
                    interrupted.set(true);
                }
            });
            assertThat(running.await(5, TimeUnit.SECONDS)).as("request running on the pool").isTrue();
            pool.shutdown();
            assertThat(executor.isShutdown()).as("destroy method shut the pool down").isTrue();
            Thread.sleep(100);
            assertThat(interrupted).as("running request interrupted by the destroy method").isFalse();
            assertThat(executor.isTerminated()).as("destroy method does not end a running request").isFalse();
            release.countDown();
            assertThat(executor.awaitTermination(5, TimeUnit.SECONDS)).isTrue();
            assertThat(completed).as("running request completed normally").isTrue();
            assertThat(interrupted).isFalse();
        } finally {
            release.countDown();
            executor.shutdownNow();
            threads.destroy();
        }
    }

    @Test
    void holderIsNotAnExecutorAndItsDestroyMethodIsShutdown() throws Exception {
        assertThat(Executor.class.isAssignableFrom(GatewayTomcatThreads.Pool.class)).isFalse();
        Method bean = GatewayTomcatThreads.class.getDeclaredMethod("gatewayTomcatPool", GatewayThreads.class);
        assertThat(bean.getAnnotation(Bean.class).destroyMethod()).isEqualTo("shutdown");
        assertThat(GatewayTomcatThreads.class.getAnnotation(Conditional.class).value())
                .containsExactly(GatewayTomcatThreads.PlatformMode.class);
        assertThat(new GatewayTomcatThreads.PlatformMode().matches(null, null))
                .isEqualTo(!GatewayThreads.mode().isVirtual());
    }

    @Test
    void runningGatewayUsesTheJvmModesExecutors() {
        ProtocolHandler handler = ((TomcatWebServer) context.getWebServer()).getTomcat().getConnector()
                .getProtocolHandler();
        ExecutorService grpc = context.getBean("grpcVirtualThreadExecutor", ExecutorService.class);
        // The holder is not an ExecutorService, so G1's by-type injection keeps exactly one candidate.
        assertThat(context.getBeansOfType(ExecutorService.class)).containsOnlyKeys("grpcVirtualThreadExecutor");
        if (GatewayThreads.mode().isVirtual()) {
            // Boot's own virtual executor, as before the switch; nothing of the platform mode is registered.
            assertThat(handler.getExecutor()).isInstanceOf(VirtualThreadExecutor.class);
            assertThat(context.getBeansOfType(GatewayTomcatThreads.Pool.class)).isEmpty();
            assertThat(context.getBeansOfType(GatewayTomcatThreads.class)).isEmpty();
            assertThat(context.getBeanProvider(TomcatProtocolHandlerCustomizer.class).stream()
                    .filter(c -> c.getClass().getName().startsWith("dev.fleetrelay"))).isEmpty();
            assertThat(grpc).isNotInstanceOf(ThreadPoolExecutor.class);
            assertThat(context.getBean(GatewayThreads.class).model()).isEqualTo(ThreadModel.VIRTUAL);
            assertThat(context.getEnvironment().getProperty("spring.threads.virtual.enabled")).isEqualTo("true");
        } else {
            GatewayTomcatThreads.Pool pool = context.getBean(GatewayTomcatThreads.Pool.class);
            assertThat(handler.getExecutor()).isSameAs(pool.executor());
            assertThat(grpc).isInstanceOf(ThreadPoolExecutor.class);
            assertThat(((ThreadPoolExecutor) grpc).getPoolSize()).isEqualTo(16);
            assertThat(context.getBean(GatewayThreads.class).budget()).isEqualTo(GatewayThreads.LAB_BUDGET);
            assertThat(context.getEnvironment().getProperty("spring.threads.virtual.enabled")).isEqualTo("false");
        }
    }
}
