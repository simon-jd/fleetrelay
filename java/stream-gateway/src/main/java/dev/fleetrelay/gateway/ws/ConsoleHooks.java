package dev.fleetrelay.gateway.ws;

import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.Consumer;
import java.util.function.UnaryOperator;

/** Test seams. Null in production. {@link #LIVE} holds the open console sessions by id. */
public final class ConsoleHooks {

    /** Wraps each session's sink (W4 recording sink). */
    public static volatile UnaryOperator<SessionSink> sinkWrapper;
    /** Runs on the container thread at the end of {@code afterConnectionEstablished}; may throw (fault tests). */
    public static volatile Consumer<ConsoleSession> afterEstablished;
    /** Replaces the control-api client of new sessions. */
    public static volatile ConsoleControl control;
    /** H1 negative control: upgrade without hiding the extension and subprotocol offers. */
    static volatile boolean unwrappedUpgrade;
    /** Runs before each lease or command push (not watcher pushes); W3(d) times the overflow against a send. */
    static volatile Consumer<ConsoleSession> beforeStrictPush;
    /** Runs on the writer before each queue poll (W3(d) holds the writer while it fills the queue). */
    static volatile Consumer<ConsoleSession> beforeWriterPoll;
    /** Receives each watcher that stopped because its push failed. */
    static volatile Consumer<ConsoleSession.WatchDrop> onWatcherDrop;

    static final Map<String, ConsoleSession> LIVE = new ConcurrentHashMap<>();

    private ConsoleHooks() {}

    public static void reset() {
        sinkWrapper = null;
        afterEstablished = null;
        control = null;
        unwrappedUpgrade = false;
        beforeStrictPush = null;
        onWatcherDrop = null;
        beforeWriterPoll = null;
    }

    public static Map<String, ConsoleSession> live() {
        return Map.copyOf(LIVE);
    }
}
