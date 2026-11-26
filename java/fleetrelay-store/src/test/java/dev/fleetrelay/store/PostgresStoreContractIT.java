package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;

import dev.fleetrelay.core.Store;
import dev.fleetrelay.core.model.Delivery;
import dev.fleetrelay.core.model.OutboxItem;
import java.time.Duration;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.temporal.ChronoUnit;
import org.junit.jupiter.api.Test;

/** Failsafe: one fresh schema per test, then the same behaviour as the memory subclass. */
class PostgresStoreContractIT extends StoreContractTest {

    private PostgresTestSupport pg;

    @Override
    Store open() {
        pg = PostgresTestSupport.create();
        return pg.store;
    }

    @Override
    void closeStore() {
        if (pg != null) {
            pg.close();
            pg = null;
        }
    }

    @Test
    void nullAttemptDeliveryIsRetiredNotDeferred() {
        Instant now = Instant.now().truncatedTo(ChronoUnit.MICROS);
        PostgresTestSupport.Fixture fx = PostgresTestSupport.command(pg.store, now);
        pg.store.createAttempt(fx.command().id(), fx.session().gatewayId(), fx.session().generation(), now,
                now.plus(Duration.ofMinutes(30)));
        OutboxItem delivery = pg.store.claimOutbox(20).stream()
                .filter(item -> "command.delivery".equals(item.kind()))
                .findFirst()
                .orElseThrow();
        String payload = delivery.payload();
        int brace = -1;
        for (int from = 0; from < payload.length(); ) {
            int i = payload.indexOf("\"attempt\":", from);
            if (i < 0) {
                break;
            }
            int j = i + "\"attempt\":".length();
            while (j < payload.length() && payload.charAt(j) == ' ') {
                j++;
            }
            if (j < payload.length() && payload.charAt(j) == '{') {
                brace = j;
                break;
            }
            from = i + 1;
        }
        assertThat(brace).isPositive();
        String spliced = payload.substring(0, brace) + "null" + payload.substring(endOfObject(payload, brace));
        pg.pool.sql("UPDATE outbox SET payload=?::jsonb WHERE outbox_id=?::uuid")
                .params(spliced, delivery.id())
                .update();
        assertThatCode(() -> pg.store.markOutboxPublished(delivery.id(), now)).doesNotThrowAnyException();
        OffsetDateTime published = pg.pool.sql("SELECT published_at FROM outbox WHERE outbox_id=?::uuid")
                .param(delivery.id()).query(OffsetDateTime.class).single();
        Integer failures = pg.pool.sql("SELECT publication_failures FROM outbox WHERE outbox_id=?::uuid")
                .param(delivery.id()).query(Integer.class).single();
        assertThat(published).isNotNull();
        assertThat(failures).isZero();
        assertThat(pg.store.claimOutbox(20)).extracting(OutboxItem::id).doesNotContain(delivery.id());
        assertThat(pg.store.deliveryCurrent(new Delivery(fx.command(), null), now)).isFalse();
    }

    /** Index just after the object that opens at {@code openBrace}. Strings and escapes are skipped. */
    private static int endOfObject(String json, int openBrace) {
        int depth = 0;
        boolean inString = false;
        boolean escape = false;
        for (int i = openBrace; i < json.length(); i++) {
            char c = json.charAt(i);
            if (inString) {
                if (escape) {
                    escape = false;
                } else if (c == '\\') {
                    escape = true;
                } else if (c == '"') {
                    inString = false;
                }
                continue;
            }
            if (c == '"') {
                inString = true;
            } else if (c == '{') {
                depth++;
            } else if (c == '}') {
                depth--;
                if (depth == 0) {
                    return i + 1;
                }
            }
        }
        throw new AssertionError("unclosed attempt object");
    }
}
