package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.Store;
import dev.fleetrelay.core.memory.MemoryStore;
import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import java.net.Socket;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;

/**
 * F06: Go cancels {@code r.Context()} when the client goes away. Java does not: the store call runs on an
 * uninterrupted virtual thread after the client has reset the connection, returns normally, and the server keeps
 * serving.
 */
class ControlHttpDisconnectTest {

    @Test
    void storeCallIsNotCancelledWhenTheClientResets() throws Exception {
        MemoryStore memory = new MemoryStore();
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch closed = new CountDownLatch(1);
        CountDownLatch returned = new CountDownLatch(1);
        AtomicReference<Thread> thread = new AtomicReference<>();
        List<Boolean> samples = new ArrayList<>();
        AtomicBoolean delegateCalled = new AtomicBoolean();
        Store gated = ControlHttpContractTest.intercept(memory, "getCommand", args -> {
            thread.set(Thread.currentThread());
            entered.countDown();
            try {
                closed.await(10, TimeUnit.SECONDS);
                for (int i = 0; i < 6; i++) {
                    samples.add(Thread.currentThread().isInterrupted());
                    Thread.sleep(50);
                }
            } catch (InterruptedException e) {
                samples.add(true);
                Thread.currentThread().interrupt();
            }
            delegateCalled.set(true);
            try {
                return memory.getCommand((String) args[0]);
            } finally {
                returned.countDown();
            }
        });
        try (ControlApiApplication.Running app = RawHttp.start(gated, null)) {
            Logger root = (Logger) LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
            ListAppender<ILoggingEvent> captured = new ListAppender<>();
            captured.start();
            root.addAppender(captured);
            try (Socket socket = new Socket("127.0.0.1", app.port())) {
                socket.getOutputStream().write(RawHttp.request("GET",
                        "/v1/commands/00000000-0000-0000-0000-000000000000", (byte[]) null,
                        "Authorization: Bearer dev-viewer-token"));
                socket.getOutputStream().flush();
                assertThat(entered.await(10, TimeUnit.SECONDS)).isTrue();
                socket.setSoLinger(true, 0);
            }
            closed.countDown();
            assertThat(returned.await(10, TimeUnit.SECONDS)).isTrue();
            assertThat(samples).hasSize(6).containsOnly(false);
            assertThat(thread.get().isVirtual()).isTrue();
            assertThat(delegateCalled.get()).as("delegate ran (not-found is its normal result)").isTrue();
            assertThat(RawHttp.get(app.port(), "/healthz").status()).isEqualTo(200);
            Thread.sleep(200);
            root.detachAppender(captured);
            assertThat(captured.list).as("no WARN or above from the abort")
                    .noneMatch(e -> e.getLevel().isGreaterOrEqual(Level.WARN));
        }
    }
}
