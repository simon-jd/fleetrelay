package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.config.ListenAddress;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.store.OutboxStats;
import java.net.http.HttpResponse;
import java.time.Duration;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/** {@code TestOutboxMetricsIncludeDelayedRowsAndFailClosed} and {@code TestOutboxItemTimeoutDoesNotCancelNextRow}. */
@Timeout(60)
class OutboxMetricsIntegrationIT {

    @Test
    void metricsIncludeDelayedRowsAndFailClosed() throws Exception {
        try (Lab lab = Lab.open()) {
            lab.exec("""
                    INSERT INTO outbox(aggregate_id,kind,payload,business_key,created_at,next_publish_at)
                    VALUES('ready','lease.changed','{}','ready',now()-interval '2 minutes',now()),
                    ('waiting','lease.changed','{}','waiting',now()-interval '1 minute',now()+interval '1 hour')
                    """);
            OutboxStats stats = lab.store.outboxStats();
            assertThat(stats.pending()).isEqualTo(2);
            assertThat(stats.retryWaiting()).isEqualTo(1);
            assertThat(stats.oldestSeconds()).isGreaterThanOrEqualTo(120);
            DispatcherHttp.Server server = DispatcherHttp.start(ListenAddress.parse("127.0.0.1:0"),
                    DispatchStore.of(lab.store), lab.ops);
            try {
                HttpResponse<String> scrape = Support.get("http://127.0.0.1:" + server.port() + "/metrics",
                        Duration.ofSeconds(3));
                assertThat(scrape.statusCode()).isEqualTo(200);
                assertThat(scrape.headers().firstValue("content-type").orElse(""))
                        .startsWith("text/plain; version=0.0.4");
                assertWhole(scrape.body(), 2, 1);
                lab.exec("UPDATE outbox SET published_at=now()");
                scrape = Support.get("http://127.0.0.1:" + server.port() + "/metrics", Duration.ofSeconds(3));
                assertThat(scrape.statusCode()).isEqualTo(200);
                assertThat(scrape.body()).isEqualTo(MetricsText.exposition(new OutboxStats(0, 0, 0.0)));
                lab.store.close();
                scrape = Support.get("http://127.0.0.1:" + server.port() + "/metrics", Duration.ofSeconds(3));
                assertThat(scrape.statusCode()).isEqualTo(503);
                assertThat(scrape.body()).isEqualTo("outbox metrics unavailable\n");
                assertThat(scrape.body()).doesNotContain("fleetrelay_outbox_pending");
                assertThat(scrape.headers().firstValue("x-content-type-options").orElse("")).isEqualTo("nosniff");
            } finally {
                server.shutdown();
            }
        }
    }

    @Test
    void itemTimeoutDoesNotCancelNextRow() {
        try (Lab lab = Lab.open()) {
            lab.exec("""
                    INSERT INTO outbox(aggregate_id,kind,payload,business_key,created_at,next_publish_at)
                    VALUES('slow','lease.changed','{}','slow',now()-interval '1 minute',now()-interval '1 minute'),
                    ('healthy','lease.changed','{}','healthy',now(),now())
                    """);
            FaultRedis slow = new FaultRedis(lab.ops);
            slow.fail = false;
            slow.slowFirst = true;
            Ctx ctx = Ctx.background().withTimeout(Duration.ofSeconds(8));
            try {
                Outbox.processOutboxBatch(ctx, DispatchStore.of(lab.store), slow);
            } finally {
                ctx.cancel();
            }
            Boolean deferred = lab.jdbc.sql("""
                    SELECT EXISTS(SELECT 1 FROM outbox WHERE business_key='slow'
                    AND published_at IS NULL AND publication_failures=1)
                    """).query(Boolean.class).single();
            Boolean handled = lab.jdbc.sql("""
                    SELECT EXISTS(SELECT 1 FROM outbox WHERE business_key='healthy'
                    AND published_at IS NOT NULL AND publication_failures=0)
                    """).query(Boolean.class).single();
            assertThat(deferred).isTrue();
            assertThat(handled).isTrue();
            assertThat(slow.calls).hasValue(2);
        }
    }

    static void assertWhole(String body, long pending, long waiting) {
        assertThat(body).matches(Support.metricsAgePattern(pending, waiting));
    }
}
