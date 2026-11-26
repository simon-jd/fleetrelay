package dev.fleetrelay.testsupport;

import static org.assertj.core.api.Assertions.assertThat;

import java.net.InetSocketAddress;
import java.net.ServerSocket;
import org.junit.jupiter.api.Test;

class FreePortTest {

    @Test
    void ephemeralPortCanBeBoundAgain() throws Exception {
        int port = FreePort.ephemeral();
        assertThat(port).isBetween(1, 65535);
        assertThat(FreePort.hostPort()).startsWith("127.0.0.1:");
        try (ServerSocket socket = new ServerSocket()) {
            socket.setReuseAddress(true);
            socket.bind(new InetSocketAddress("127.0.0.1", port));
            assertThat(socket.getLocalPort()).isEqualTo(port);
        }
    }
}
