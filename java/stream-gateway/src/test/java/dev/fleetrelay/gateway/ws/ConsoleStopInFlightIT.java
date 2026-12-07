package dev.fleetrelay.gateway.ws;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import dev.fleetrelay.gateway.GatewayApplication;
import dev.fleetrelay.gateway.GatewayShutdown;
import dev.fleetrelay.gateway.GatewayThreads;
import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.RawWs;
import dev.fleetrelay.runtime.Ctx;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.context.ConfigurableApplicationContext;
import org.springframework.context.event.ContextClosedEvent;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ContextConfiguration;

/**
 * Stopping the web server does not interrupt an in-flight request thread (design §5.3, I4): a console
 * {@code command.request} whose control-api POST is blocked keeps its Tomcat request thread uninterrupted while
 * {@link GatewayShutdown} stops Tomcat, completes once released, and Tomcat logs no executor-shutdown warning. Tomcat's
 * executor is external in both modes, so its {@code stop()} neither interrupts, waits nor logs; the platform subclass
 * runs the same case on the platform request pool.
 */
@SpringBootTest(classes = GatewayApplication.class, webEnvironment = SpringBootTest.WebEnvironment.DEFINED_PORT)
@ContextConfiguration(initializers = ConsoleStopInFlightIT.Init.class)
@DirtiesContext(classMode = DirtiesContext.ClassMode.AFTER_CLASS)
@Timeout(120)
class ConsoleStopInFlightIT {

    public static class Init extends GatewayLab {
        public Init() {
            super("ConsoleStopInFlightIT");
        }
    }

    @Autowired
    ConfigurableApplicationContext context;

    @Autowired
    GatewayShutdown shutdown;

    private final ListAppender<ILoggingEvent> logs = new ListAppender<>();

    @BeforeEach
    void ready() {
        GatewayLab.awaitReady();
        WsLab.install();
        logs.start();
        ((Logger) LoggerFactory.getLogger(Logger.ROOT_LOGGER_NAME)).addAppender(logs);
    }

    @AfterEach
    void hooks() {
        ConsoleHooks.reset();
        ((Logger) LoggerFactory.getLogger(Logger.ROOT_LOGGER_NAME)).detachAppender(logs);
    }

    /** POST /v1/commands blocks until released; records its thread, any interrupt, and that it returned. */
    static final class BlockingControl implements ConsoleControl {
        final CountDownLatch entered = new CountDownLatch(1);
        final CountDownLatch release = new CountDownLatch(1);
        final AtomicReference<Thread> thread = new AtomicReference<>();
        final AtomicBoolean interrupted = new AtomicBoolean();
        final CountDownLatch returned = new CountDownLatch(1);

        @Override
        @SuppressWarnings("unchecked")
        public <T> T post(Ctx ctx, String path, byte[] body, String actorId, String actorRole, Class<T> type) {
            thread.set(Thread.currentThread());
            entered.countDown();
            try {
                while (!release.await(10, TimeUnit.MILLISECONDS)) {
                    if (Thread.currentThread().isInterrupted()) {
                        interrupted.set(true);
                    }
                }
            } catch (InterruptedException e) {
                interrupted.set(true);
            }
            if (Thread.currentThread().isInterrupted()) {
                interrupted.set(true);
            }
            returned.countDown();
            return (T) WatchLoopTest.parse(WatchLoopTest.command("cmd-stop", "vac-1", "PENDING_TRANSPORT",
                    WsLab.FAR));
        }

        @Override
        public <T> T get(Ctx ctx, String path, String bearerToken, Class<T> type) {
            throw new dev.fleetrelay.gateway.connect.ControlClient.ControlCallException("no GET in this case");
        }
    }

    @Test
    void stoppingTheWebServerDoesNotInterruptAnInFlightRequest() throws Exception {
        BlockingControl control = new BlockingControl();
        ConsoleHooks.control = control;
        RawWs ws = RawWs.open(WsLab.port());
        try {
            ws.sendText(WsLab.auth("dev-operator-token"));
            WsLab.next(ws, 5000);
            ws.sendText(WsLab.command("vac-1"));
            assertTrue(control.entered.await(5, TimeUnit.SECONDS), "the POST is in flight");
            Thread request = control.thread.get();
            assertNotNull(request);
            if (GatewayThreads.mode().isVirtual()) {
                assertTrue(request.isVirtual(), "default mode: a virtual request thread, " + request);
            } else {
                assertFalse(request.isVirtual(), "platform mode: a platform request thread, " + request);
            }

            long t0 = System.nanoTime();
            shutdown.onClose(new ContextClosedEvent(context));
            long stopMs = (System.nanoTime() - t0) / 1_000_000;

            assertFalse(control.interrupted.get(), "the request thread was not interrupted by the stop");
            assertFalse(request.isInterrupted(), "no interrupt pending on the request thread");
            assertEquals(1, control.returned.getCount(), "still blocked: the stop did not end it");
            control.release.countDown();
            assertTrue(control.returned.await(5, TimeUnit.SECONDS), "completes once released");
            assertFalse(control.interrupted.get(), "not interrupted after the release either");
            assertTrue(stopMs <= 6000, "the stop stayed within its 5 s bound: " + stopMs + " ms");
        } finally {
            control.release.countDown();
            ws.close();
        }
        List<String> warnings = logs.list.stream()
                .map(ILoggingEvent::getFormattedMessage)
                .filter(m -> m != null && (m.contains("has not fully shutdown") || m.contains("executorShutdown")))
                .toList();
        assertEquals(List.of(), warnings, "no Tomcat executor-shutdown warning");
    }
}
