package dev.fleetrelay.gateway;

import dev.fleetrelay.relay.Registry;
import io.grpc.ServerBuilder;
import java.util.concurrent.ExecutorService;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.grpc.server.ServerBuilderCustomizer;

@Configuration
public class GatewayGrpcConfig {

    /**
     * The gateway's thread model ({@code fleetrelay.threads}); in platform mode it owns the platform-only pools and
     * shuts them down at bean destruction, after the gRPC server has terminated.
     */
    @Bean(destroyMethod = "destroy")
    GatewayThreads gatewayThreads() {
        return GatewayThreads.forJvm();
    }

    /** Default: one virtual thread per task ({@code grpc-vt-N}). Platform: C fixed threads ({@code grpc-pt-N}). */
    @Bean(destroyMethod = "close")
    ExecutorService grpcVirtualThreadExecutor(GatewayThreads gatewayThreads) {
        return gatewayThreads.newGrpcExecutor();
    }

    @Bean
    <T extends ServerBuilder<T>> ServerBuilderCustomizer<T> grpcExecutorCustomizer(ExecutorService grpcVirtualThreadExecutor) {
        return builder -> builder.executor(grpcVirtualThreadExecutor);
    }

    @Bean
    Registry registry() {
        return new Registry();
    }
}
