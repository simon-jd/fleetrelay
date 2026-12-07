package dev.fleetrelay.gateway;

import java.util.concurrent.ThreadPoolExecutor;
import org.apache.coyote.ProtocolHandler;
import org.springframework.boot.tomcat.TomcatProtocolHandlerCustomizer;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Condition;
import org.springframework.context.annotation.ConditionContext;
import org.springframework.context.annotation.Conditional;
import org.springframework.context.annotation.Configuration;
import org.springframework.core.type.AnnotatedTypeMetadata;

/**
 * Platform mode only ({@code fleetrelay.threads=platform}): Tomcat's request executor is a fixed pool of
 * {@value GatewayThreads#TOMCAT_THREADS} prestarted daemon threads named {@code http-pt-N}, set on the protocol handler
 * as an external executor, exactly where Boot's virtual-thread customizer sets its executor in the default mode (that
 * customizer is off in platform mode because the gateway's property map sets {@code spring.threads.virtual.enabled}
 * to false). Because the executor is external, Tomcat's {@code stop()} neither interrupts nor awaits it, as with the
 * virtual executor. In the default mode nothing here is registered.
 */
@Configuration(proxyBeanMethods = false)
@Conditional(GatewayTomcatThreads.PlatformMode.class)
public class GatewayTomcatThreads {

    /**
     * Holds the pool. Its type is not an {@code Executor}, so the gRPC executor stays the only {@code Executor} bean.
     * The destroy method calls the pool's {@code shutdown()}: no interrupt, no wait.
     */
    @Bean(destroyMethod = "shutdown")
    Pool gatewayTomcatPool(GatewayThreads gatewayThreads) {
        return new Pool(gatewayThreads.newTomcatPool());
    }

    @Bean
    TomcatProtocolHandlerCustomizer<ProtocolHandler> gatewayTomcatExecutor(Pool gatewayTomcatPool) {
        return handler -> handler.setExecutor(gatewayTomcatPool.executor());
    }

    /** The platform-mode Tomcat pool. */
    public static final class Pool {
        private final ThreadPoolExecutor executor;

        Pool(ThreadPoolExecutor executor) {
            this.executor = executor;
        }

        public ThreadPoolExecutor executor() {
            return executor;
        }

        public void shutdown() {
            executor.shutdown();
        }
    }

    /** Matches only when the JVM's thread model is platform. */
    static final class PlatformMode implements Condition {
        @Override
        public boolean matches(ConditionContext context, AnnotatedTypeMetadata metadata) {
            return !GatewayThreads.mode().isVirtual();
        }
    }
}
