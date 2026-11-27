package dev.fleetrelay.wsprobe;

import java.time.Instant;
import java.time.ZoneOffset;
import java.util.Locale;

/** Outbound JSON, byte-for-byte with {@code encoding/json} on the wsprobe envelopes. */
final class Messages {

    private Messages() {}

    static String authenticate() {
        return envelope(1, "authenticate", "", "{\"token\":\"dev-operator-token\"}");
    }

    static String subscribe() {
        return envelope(2, "subscribe", "", "{\"topics\":[\"fleet\",\"commands\",\"leases\"]}");
    }

    static String leaseAcquire() {
        return envelope(3, "lease.acquire", "vacuum-floor-3", "{\"ttl_seconds\":30}");
    }

    /**
     * {@code command.request}. Payload object keys are sorted the way {@code encoding/json} sorts
     * {@code map[string]any}. {@code expiresAt} is already RFC3339Nano UTC.
     */
    static String commandRequest(String leaseId, String idempotencyKey, String expiresAt) {
        String payload = "{\"command_type\":\"PAUSE_TASK\",\"delivery_policy\":\"REQUIRE_ONLINE\",\"expires_at\":"
                + quote(expiresAt)
                + ",\"idempotency_key\":"
                + quote(idempotencyKey)
                + ",\"lease_id\":"
                + quote(leaseId)
                + ",\"payload\":{\"source\":\"ws-e2e\"}}";
        return envelope(4, "command.request", "vacuum-floor-3", payload);
    }

    static String envelope(int id, String type, String device, String payloadJson) {
        StringBuilder sb = new StringBuilder();
        sb.append("{\"schema_version\":1,\"message_id\":").append(quote("e2e-" + id));
        sb.append(",\"type\":").append(quote(type));
        if (!device.isEmpty()) {
            sb.append(",\"device_id\":").append(quote(device));
        }
        sb.append(",\"payload\":").append(payloadJson).append('}');
        return sb.toString();
    }

    /** {@code time.UnixNano} for a UTC instant that fits in an int64. */
    static long unixNano(Instant instant) {
        return Math.addExact(Math.multiplyExact(instant.getEpochSecond(), 1_000_000_000L), instant.getNano());
    }

    /**
     * {@code time.RFC3339Nano} in UTC. A zero fraction is omitted. Trailing zeros in the fraction are omitted,
     * and the decimal point goes with them.
     */
    static String rfc3339NanoUtc(Instant instant) {
        var zdt = instant.atOffset(ZoneOffset.UTC);
        String base = String.format(Locale.ROOT, "%04d-%02d-%02dT%02d:%02d:%02d",
                zdt.getYear(), zdt.getMonthValue(), zdt.getDayOfMonth(),
                zdt.getHour(), zdt.getMinute(), zdt.getSecond());
        int nano = instant.getNano();
        if (nano == 0) {
            return base + "Z";
        }
        String frac = String.format(Locale.ROOT, "%09d", nano);
        int end = frac.length();
        while (end > 0 && frac.charAt(end - 1) == '0') {
            end--;
        }
        return base + "." + frac.substring(0, end) + "Z";
    }

    /** {@code encoding/json} string encoding with HTML escaping on. */
    static String quote(String value) {
        StringBuilder sb = new StringBuilder(value.length() + 2);
        sb.append('"');
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            switch (c) {
                case '"' -> sb.append("\\\"");
                case '\\' -> sb.append("\\\\");
                case '\b' -> sb.append("\\b");
                case '\f' -> sb.append("\\f");
                case '\n' -> sb.append("\\n");
                case '\r' -> sb.append("\\r");
                case '\t' -> sb.append("\\t");
                case '<' -> sb.append("\\u003c");
                case '>' -> sb.append("\\u003e");
                case '&' -> sb.append("\\u0026");
                case '\u2028' -> sb.append("\\u2028");
                case '\u2029' -> sb.append("\\u2029");
                default -> {
                    if (c < 0x20) {
                        sb.append(String.format(Locale.ROOT, "\\u%04x", (int) c));
                    } else {
                        sb.append(c);
                    }
                }
            }
        }
        sb.append('"');
        return sb.toString();
    }
}
