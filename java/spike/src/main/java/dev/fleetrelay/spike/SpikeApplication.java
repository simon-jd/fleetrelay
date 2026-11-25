package dev.fleetrelay.spike;

import io.grpc.ServerBuilder;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.context.annotation.Bean;
import org.springframework.grpc.server.ServerBuilderCustomizer;

/**
 * Phase-0 spike: one gRPC bidi stream service plus Spring MVC /readyz in a single Boot 4 process.
 *
 * <p>gRPC integration under test: Spring gRPC 1.0.3 server starter (Netty transport, auto-registers
 * {@link io.grpc.BindableService} beans). Each call's handlers run on a virtual-thread-per-task executor.
 */
@SpringBootApplication
public class SpikeApplication {

    public static void main(String[] args) {
        SpringApplication.run(SpikeApplication.class, args);
    }

    @Bean(destroyMethod = "close")
    ExecutorService grpcVirtualThreadExecutor() {
        return Executors.newThreadPerTaskExecutor(Thread.ofVirtual().name("grpc-vt-", 0).factory());
    }

    @Bean
    <T extends ServerBuilder<T>> ServerBuilderCustomizer<T> grpcExecutorCustomizer(ExecutorService grpcVirtualThreadExecutor) {
        return builder -> builder.executor(grpcVirtualThreadExecutor);
    }
}
