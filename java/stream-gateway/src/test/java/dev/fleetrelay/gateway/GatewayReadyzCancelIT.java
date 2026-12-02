package dev.fleetrelay.gateway;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.gateway.support.FreezingTcpProxy;
import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.ThreadFrames;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ContextConfiguration;

/**
 * Twenty {@code /readyz} clients give up after 2 s while control-api is frozen. Within 3 s of the last close, the
 * proxy holds no open downstream socket and no thread, virtual or platform, is still inside that readiness call
 * (cmd/stream-gateway/main.go:482-493).
 */
@SpringBootTest(classes = GatewayApplication.class, webEnvironment = SpringBootTest.WebEnvironment.DEFINED_PORT)
@ContextConfiguration(initializers = GatewayReadyzCancelIT.Init.class)
@DirtiesContext(classMode = DirtiesContext.ClassMode.AFTER_CLASS)
@Timeout(180)
class GatewayReadyzCancelIT {

    public static class Init extends GatewayLab {
        public Init() {
            super("GatewayReadyzCancelIT");
        }

        @Override
        protected void customize(Handle handle) throws IOException {
            handle.httpProxy = new FreezingTcpProxy("127.0.0.1", handle.stub.port());
            handle.httpProxy.start();
        }
    }

    @BeforeEach
    void ready() {
        GatewayLab.current.stub.reset();
        GatewayLab.current.stub.readyzStatus = 200;
        GatewayLab.current.stub.readyzBody = "null {}";
        GatewayLab.current.httpProxy.disarm();
        GatewayLab.awaitReady();
    }

    @Test
    void abandonedReadyzDropsTheDownstreamCall() throws Exception {
        FreezingTcpProxy proxy = GatewayLab.current.httpProxy;
        GatewayLab.waitUntil(Duration.ofSeconds(2), () -> requestThreads() == 0, "idle before the burst");
        proxy.arm("GET", "/readyz");
        List<Socket> clients = new ArrayList<>();
        byte[] request = "GET /readyz HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
                .getBytes(StandardCharsets.US_ASCII);
        try {
            for (int i = 0; i < 20; i++) {
                Socket socket = new Socket();
                socket.connect(new InetSocketAddress("127.0.0.1", GatewayLab.current.httpPort), 2000);
                socket.setTcpNoDelay(true);
                socket.getOutputStream().write(request);
                socket.getOutputStream().flush();
                clients.add(socket);
            }
            GatewayLab.waitUntil(Duration.ofSeconds(5), () -> proxy.heldCount() == 20, "20 readyz calls held");
            // The count sees the held calls, so a zero after the close is not a blind spot of the thread dump.
            assertTrue(requestThreads() >= 20, "held readyz calls visible in the thread dump");
            Thread.sleep(Duration.ofSeconds(2));
            for (Socket socket : clients) {
                socket.close();
            }
            long deadline = System.nanoTime() + Duration.ofSeconds(3).toNanos();
            while (System.nanoTime() < deadline) {
                if (proxy.openHeld() == 0 && requestThreads() == 0) {
                    assertEquals(20, proxy.heldCount());
                    return;
                }
                Thread.sleep(20);
            }
            assertEquals(0, proxy.openHeld(), "downstream connections still open");
            assertEquals(0, requestThreads(), "readyz threads still running");
        } finally {
            for (Socket socket : clients) {
                try {
                    socket.close();
                } catch (IOException ignored) {
                    // Already closed.
                }
            }
            proxy.disarm();
        }
    }

    /** Threads still inside the readiness handler, its close watch, or the control-api call. */
    private static int requestThreads() {
        return ThreadFrames.count("dev.fleetrelay.gateway.GatewayProbeServlet.", "dev.fleetrelay.runtime.CloseWatch",
                "dev.fleetrelay.gateway.connect.ControlClient.");
    }
}
