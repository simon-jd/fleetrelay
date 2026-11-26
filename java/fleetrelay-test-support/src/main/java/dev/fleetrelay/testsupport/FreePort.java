package dev.fleetrelay.testsupport;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.ServerSocket;

/** An ephemeral {@code 127.0.0.1} port. The socket is closed before the port is returned, so a later bind can race. */
public final class FreePort {

    private FreePort() {
    }

    public static int ephemeral() throws IOException {
        try (ServerSocket socket = new ServerSocket()) {
            socket.setReuseAddress(true);
            socket.bind(new InetSocketAddress("127.0.0.1", 0));
            return socket.getLocalPort();
        }
    }

    /** {@code 127.0.0.1:<port>}, the form the Go services take for {@code HTTP_ADDR} and {@code REDIS_ADDR}. */
    public static String hostPort() throws IOException {
        return "127.0.0.1:" + ephemeral();
    }
}
