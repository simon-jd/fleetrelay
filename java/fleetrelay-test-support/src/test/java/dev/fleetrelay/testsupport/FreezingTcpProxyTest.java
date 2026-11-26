package dev.fleetrelay.testsupport;

import static org.assertj.core.api.Assertions.assertThat;

import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.time.Duration;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/** A frozen proxy does not close the sockets, and cut closes both sides. */
class FreezingTcpProxyTest {

    @Test
    @Timeout(20)
    void readThroughAFrozenProxyStaysBlockedUntilThawAndCutClosesBothSides() throws Exception {
        try (ServerSocket upstream = new ServerSocket()) {
            upstream.setReuseAddress(true);
            upstream.bind(new InetSocketAddress("127.0.0.1", 0));
            try (FreezingTcpProxy proxy = FreezingTcpProxy.open((InetSocketAddress) upstream.getLocalSocketAddress());
                    ExecutorService workers = Executors.newCachedThreadPool()) {
                Future<Socket> accepted = workers.submit(upstream::accept);
                try (Socket client = new Socket()) {
                    client.setTcpNoDelay(true);
                    client.connect(proxy.listenAddress(), 2000);
                    try (Socket up = accepted.get(2, TimeUnit.SECONDS)) {
                        up.setTcpNoDelay(true);
                        proxy.awaitClient(Duration.ofSeconds(2));
                        OutputStream toClient = up.getOutputStream();
                        InputStream fromProxy = client.getInputStream();
                        toClient.write("AAAAA".getBytes());
                        toClient.flush();
                        assertThat(fromProxy.readNBytes(5)).isEqualTo("AAAAA".getBytes());

                        proxy.freeze();
                        toClient.write("BBBBB".getBytes());
                        toClient.flush();
                        Future<byte[]> blocked = workers.submit(() -> fromProxy.readNBytes(5));
                        Thread.sleep(400);
                        assertThat(blocked.isDone()).as("a read through a frozen proxy must stay blocked").isFalse();
                        assertThat(client.isClosed()).isFalse();
                        assertThat(up.isClosed()).isFalse();

                        proxy.thaw();
                        assertThat(blocked.get(2, TimeUnit.SECONDS)).isEqualTo("BBBBB".getBytes());

                        Future<Integer> clientEof = workers.submit(() -> fromProxy.read());
                        Future<Integer> upstreamEof = workers.submit(() -> up.getInputStream().read());
                        proxy.cut();
                        assertThat(clientEof.get(2, TimeUnit.SECONDS)).isEqualTo(-1);
                        assertThat(upstreamEof.get(2, TimeUnit.SECONDS)).isEqualTo(-1);
                    }
                } finally {
                    workers.shutdownNow();
                }
            }
        }
    }
}
