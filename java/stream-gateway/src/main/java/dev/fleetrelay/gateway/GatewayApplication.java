package dev.fleetrelay.gateway;

import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.runtime.GoDns;
import dev.fleetrelay.runtime.GoSignal;
import java.net.BindException;
import java.time.Duration;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.context.ConfigurableApplicationContext;
import org.springframework.core.env.ConfigurableEnvironment;

/**
 * Process entry. The Spring shutdown hook stays off so SIGTERM is not exit 143. Exit codes are decided here:
 * gRPC bind failure is 2, every other startup failure is 1, and a signal or liveness loss is 0.
 */
@SpringBootApplication
public class GatewayApplication {

    public static void main(String[] args) {
        // Go resolves a name on every dial; drop the JDK's 10 s negative lookup cache before any lookup.
        GoDns.noNegativeCache();
        GoSignal.Handle handle = GoSignal.notifyContext(Ctx.background());
        GatewaySignals.publish(handle.ctx());
        SpringApplication application = new SpringApplication(GatewayApplication.class);
        application.setRegisterShutdownHook(false);
        application.addInitializers(context -> GatewayEnvironmentPostProcessor.bind(
                (ConfigurableEnvironment) context.getEnvironment()));
        ConfigurableApplicationContext context;
        try {
            context = application.run(args);
        } catch (Throwable failure) {
            handle.stop();
            System.exit(startupExit(failure));
            return;
        }
        boolean interrupted = false;
        for (;;) {
            try {
                if (handle.ctx().awaitDone(Duration.ofHours(1))) {
                    break;
                }
            } catch (InterruptedException interruptedWait) {
                Thread.interrupted();
                interrupted = true;
            }
        }
        if (interrupted) {
            Thread.currentThread().interrupt();
        }
        context.close();
        handle.stop();
        System.exit(0);
    }

    /**
     * Exit 2 only when the cause chain has {@code Failed to start the grpc server} and a bind failure. The walk
     * includes {@code failure} itself.
     */
    static int startupExit(Throwable failure) {
        boolean grpcStart = false;
        boolean bind = false;
        for (Throwable current = failure; current != null; current = current.getCause()) {
            if (current instanceof IllegalStateException
                    && "Failed to start the grpc server".equals(current.getMessage())) {
                grpcStart = true;
            }
            if (current instanceof BindException) {
                bind = true;
            }
            String message = current.getMessage();
            if (message != null
                    && (message.contains("Address already in use") || message.contains("Failed to bind"))) {
                bind = true;
            }
            if (current.getCause() == current) {
                break;
            }
        }
        return grpcStart && bind ? 2 : 1;
    }
}
