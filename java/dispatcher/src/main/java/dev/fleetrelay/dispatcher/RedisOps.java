package dev.fleetrelay.dispatcher;

import java.util.Map;

/**
 * The Redis commands the dispatcher issues. Tests wrap a real client so a failure can sit on either side of XADD.
 */
public interface RedisOps extends AutoCloseable {

    /** {@code GET}. {@code null} is a missing key ({@code redis: nil}). */
    String get(String key);

    /**
     * {@code XADD stream [MAXLEN ~ maxLen] * field value...}. {@code maxLen <= 0} means no trim. Field order is the
     * map's iteration order.
     */
    String xadd(String stream, long maxLen, Map<String, String> fields);

    void ping();

    @Override
    void close();

    String NIL = "redis: nil";
}
