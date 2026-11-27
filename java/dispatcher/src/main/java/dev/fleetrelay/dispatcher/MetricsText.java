package dev.fleetrelay.dispatcher;

import dev.fleetrelay.store.OutboxStats;
import java.math.BigDecimal;
import java.math.RoundingMode;

/** Prometheus text from {@code outboxMetrics}. Hand-written so the exposition stays byte-identical to Go. */
public final class MetricsText {

    public static final String CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8";

    private MetricsText() {}

    public static String exposition(OutboxStats stats) {
        return "# HELP fleetrelay_up Dispatcher metrics endpoint is responding.\n"
                + "# TYPE fleetrelay_up gauge\n"
                + "fleetrelay_up 1\n"
                + "# HELP fleetrelay_outbox_pending Committed outbox rows not yet handled, including delayed retries.\n"
                + "# TYPE fleetrelay_outbox_pending gauge\n"
                + "fleetrelay_outbox_pending " + stats.pending() + "\n"
                + "# HELP fleetrelay_outbox_retry_waiting Unhandled outbox rows waiting for their next publication time.\n"
                + "# TYPE fleetrelay_outbox_retry_waiting gauge\n"
                + "fleetrelay_outbox_retry_waiting " + stats.retryWaiting() + "\n"
                + "# HELP outbox_oldest_unpublished_seconds Age of the oldest unhandled outbox row, including delayed retries.\n"
                + "# TYPE outbox_oldest_unpublished_seconds gauge\n"
                + "outbox_oldest_unpublished_seconds " + formatSeconds(stats.oldestSeconds()) + "\n";
    }

    /**
     * Go {@code %.6f} of the exact float64. {@code BigDecimal.valueOf(double)} is not that rounding:
     * {@code 1.0000005} is {@code 1.000001} here and {@code 1.000000} from {@code valueOf}.
     */
    static String formatSeconds(double value) {
        if (Double.isNaN(value)) {
            return "NaN";
        }
        if (Double.isInfinite(value)) {
            return value > 0 ? "+Inf" : "-Inf";
        }
        String text = new BigDecimal(value).setScale(6, RoundingMode.HALF_EVEN).toPlainString();
        if (text.charAt(0) != '-' && Double.doubleToRawLongBits(value) < 0) {
            text = "-" + text;
        }
        return text;
    }
}
