package dev.fleetrelay.wsprobe;

import java.io.IOException;
import java.net.URI;
import java.time.Duration;
import java.util.concurrent.TimeoutException;

/** One WebSocket dial. {@link WsProbe} sends text and reads one message at a time. */
interface ProbeIo extends AutoCloseable {

    void connect(URI uri, String origin, Duration remaining) throws IOException, InterruptedException, TimeoutException;

    void sendText(String text, Duration remaining) throws IOException, InterruptedException, TimeoutException;

    String receiveText(Duration remaining) throws IOException, InterruptedException, TimeoutException;

    @Override
    void close();
}
