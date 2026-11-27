package dev.fleetrelay.wsprobe;

import java.io.IOException;

/** The peer sent a WebSocket close frame. The message is the line Go panics with, without the stack. */
final class PeerClose extends IOException {

    PeerClose(String line) {
        super(line);
    }
}
