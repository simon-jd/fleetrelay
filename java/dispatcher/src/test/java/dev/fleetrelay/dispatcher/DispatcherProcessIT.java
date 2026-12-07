package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.FreezingTcpProxy;
import dev.fleetrelay.testsupport.ManagedProcess;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.URI;
import java.net.http.HttpResponse;
import java.nio.file.Files;
import java.time.Duration;
import java.util.HashMap;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/** Process exit codes and the HTTP contract, through {@link ManagedProcess} only. */
@Timeout(180)
class DispatcherProcessIT {

    @Test
    void unreachablePostgresExits1() throws Exception {
        Map<String, String> env = base();
        env.put("DATABASE_URL", "postgres://127.0.0.1:1/none?connect_timeout=1&sslmode=disable");
        env.put("REDIS_ADDR", "127.0.0.1:1");
        ManagedProcess process = ManagedProcess.start(Support.launcher(), Support.forwardThreads(env));
        try {
            int code = Support.awaitExit(process, Duration.ofSeconds(15));
            assertThat(code).isEqualTo(1);
            assertThat(Support.tail(process)).contains("postgres unavailable");
        } finally {
            process.close();
        }
    }

    @Test
    void missingDatabaseUrlExits2() throws Exception {
        Map<String, String> env = base();
        env.put("DATABASE_URL", "");
        ManagedProcess process = ManagedProcess.start(Support.launcher(), Support.forwardThreads(env));
        try {
            int code = Support.awaitExit(process, Duration.ofSeconds(10));
            assertThat(code).isEqualTo(2);
        } finally {
            process.close();
        }
    }

    @Test
    void sigtermExits0() throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start()) {
            int port = FreePort.ephemeral();
            ManagedProcess process = ManagedProcess.start(Support.launcher(), Support.forwardThreads(env(db.dsn, redis.address, port)));
            try {
                process.awaitHttp200(url(port, "/healthz"), Duration.ofSeconds(20));
                int code = process.stop(Duration.ofSeconds(8));
                assertThat(code).isZero();
            } finally {
                process.close();
            }
        }
    }

    @Test
    void leadershipLossExits0() throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start()) {
            int port = FreePort.ephemeral();
            ManagedProcess process = ManagedProcess.start(Support.launcher(), Support.forwardThreads(env(db.dsn, redis.address, port)));
            try {
                process.awaitHttp200(url(port, "/healthz"), Duration.ofSeconds(20));
                int pid = db.jdbc.sql("""
                        SELECT pid FROM pg_locks
                        WHERE locktype='advisory' AND granted AND objsubid=1
                          AND classid = (hashtext('fleetrelay-dispatcher-v1')::bigint >> 32)::int
                          AND objid = hashtext('fleetrelay-dispatcher-v1')
                        """).query(Integer.class).single();
                db.jdbc.sql("SELECT pg_terminate_backend(?)").param(pid).query(Boolean.class).single();
                process.awaitLogLine("dispatcher leadership lost; stopping", Duration.ofSeconds(8));
                int code = Support.awaitExit(process, Duration.ofSeconds(8));
                assertThat(code).isZero();
            } finally {
                if (process.alive()) {
                    process.stop(Duration.ofSeconds(3));
                }
                process.close();
            }
        }
    }

    @Test
    void healthReadyAndMetricsMatchTheContract() throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start()) {
            int port = FreePort.ephemeral();
            ManagedProcess process = ManagedProcess.start(Support.launcher(), Support.forwardThreads(env(db.dsn, redis.address, port)));
            try {
                process.awaitHttp200(url(port, "/healthz"), Duration.ofSeconds(20));
                HttpResponse<String> health = Support.get(url(port, "/healthz").toString(), Duration.ofSeconds(5));
                assertThat(health.statusCode()).isEqualTo(200);
                assertThat(health.body()).isEqualTo("{\"status\":\"ok\"}");
                assertThat(header(health, "content-type")).isEqualTo("text/plain; charset=utf-8");
                HttpResponse<String> ready = Support.get(url(port, "/readyz").toString(), Duration.ofSeconds(5));
                assertThat(ready.statusCode()).isEqualTo(200);
                assertThat(ready.body()).isEqualTo("{\"status\":\"ok\"}");
                assertThat(header(ready, "content-type")).isEqualTo("text/plain; charset=utf-8");
                String golden = Files.readString(Support.repoRoot().resolve("java/scripts/goldens/metrics-dispatcher.txt"));
                HttpResponse<String> empty = Support.get(url(port, "/metrics").toString(), Duration.ofSeconds(5));
                assertThat(empty.statusCode()).isEqualTo(200);
                assertThat(header(empty, "content-type")).isEqualTo(MetricsText.CONTENT_TYPE);
                assertThat(empty.body()).isEqualTo(golden);
                db.jdbc.sql("""
                        INSERT INTO outbox(aggregate_id,kind,payload,business_key,created_at,next_publish_at)
                        VALUES('ready','lease.changed','{}','ready',now()-interval '2 minutes',now()),
                        ('waiting','lease.changed','{}','waiting',now()-interval '1 minute',now()+interval '1 hour')
                        """).update();
                HttpResponse<String> filled = Support.get(url(port, "/metrics").toString(), Duration.ofSeconds(5));
                assertThat(filled.statusCode()).isEqualTo(200);
                assertThat(header(filled, "content-type")).isEqualTo(MetricsText.CONTENT_TYPE);
                assertWhole(filled.body(), 2, 1);
                redis.container.stop();
                HttpResponse<String> down = Support.get(url(port, "/readyz").toString(), Duration.ofSeconds(5));
                assertThat(down.statusCode()).isEqualTo(503);
                assertThat(down.body()).isEqualTo("unavailable\n");
                assertThat(header(down, "content-type")).isEqualTo("text/plain; charset=utf-8");
                assertThat(header(down, "x-content-type-options")).isEqualTo("nosniff");
            } finally {
                if (process.alive()) {
                    process.stop(Duration.ofSeconds(5));
                }
                process.close();
            }
        }
    }

    @Test
    void frozenScrapeFailsInsideTwoSeconds() throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start();
                FreezingTcpProxy proxy = FreezingTcpProxy.open(upstream(db.dsn))) {
            int port = FreePort.ephemeral();
            String via = Support.retarget(db.dsn, "127.0.0.1", proxy.listenAddress().getPort());
            ManagedProcess process = ManagedProcess.start(Support.launcher(), Support.forwardThreads(env(via, redis.address, port)));
            try {
                process.awaitHttp200(url(port, "/readyz"), Duration.ofSeconds(20));
                proxy.freeze();
                long started = System.nanoTime();
                HttpResponse<String> scrape = Support.get(url(port, "/metrics").toString(), Duration.ofSeconds(5));
                Duration elapsed = Duration.ofNanos(System.nanoTime() - started);
                assertThat(scrape.statusCode()).isEqualTo(503);
                assertThat(scrape.body()).isEqualTo("outbox metrics unavailable\n");
                assertThat(header(scrape, "content-type")).isEqualTo("text/plain; charset=utf-8");
                assertThat(header(scrape, "x-content-type-options")).isEqualTo("nosniff");
                assertThat(scrape.body()).doesNotContain("fleetrelay_outbox_pending");
                assertThat(elapsed).isBetween(Duration.ofMillis(900), Duration.ofMillis(2000));
            } finally {
                proxy.thaw();
                if (process.alive()) {
                    process.stop(Duration.ofSeconds(5));
                }
                process.close();
            }
        }
    }

    /**
     * An unknown {@code fleetrelay.threads} value refuses to start with the configuration-error status 2, before any
     * PostgreSQL connection, lock or listener (P5-3): the port stays free. That it never reaches PostgreSQL rests on
     * {@code DispatcherApplication} reading the thread model before {@code DATABASE_URL}; the lock query below runs
     * after the exit, when a session lock would already be gone, so it only checks that nothing is left behind.
     */
    @Test
    void unknownThreadModelRefusesToStart() throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start()) {
            int port = FreePort.ephemeral();
            Map<String, String> env = env(db.dsn, redis.address, port);
            env.put("FLEETRELAY_JAVA_OPTS", "-Dfleetrelay.threads=bogus");
            ManagedProcess process = ManagedProcess.start(Support.launcher(), env);
            try {
                int code = Support.awaitExit(process, Duration.ofSeconds(20));
                assertThat(code).as(Support.tail(process)).isEqualTo(2);
                try (ServerSocket free = new ServerSocket()) {
                    free.bind(new InetSocketAddress("127.0.0.1", port));
                }
                long locks = db.jdbc.sql("""
                        SELECT count(*) FROM pg_locks
                        WHERE locktype='advisory' AND objsubid=1
                          AND classid = (hashtext('fleetrelay-dispatcher-v1')::bigint >> 32)::int
                          AND objid = hashtext('fleetrelay-dispatcher-v1')
                        """).query(Long.class).single();
                assertThat(locks).isZero();
            } finally {
                process.close();
            }
        }
    }

    /** Keyword/value {@code DATABASE_URL} with {@code PGPASSWORD} reaches {@code /readyz}. */
    @Test
    void keywordValueDsnWithPgPassword() throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start()) {
            URI uri = URI.create(db.dsn);
            String[] userInfo = uri.getUserInfo().split(":", 2);
            String dbName = uri.getPath().substring(1);
            String keyword = "host=" + uri.getHost() + " port=" + uri.getPort() + " user=" + userInfo[0] + " dbname="
                    + dbName + " sslmode=disable";
            int port = FreePort.ephemeral();
            Map<String, String> env = new HashMap<>();
            // An empty PG* value is unset for pgconn and PgUrl; this keeps the build machine's PG* out of the child.
            for (String name : new String[] {"PGHOST", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSFILE", "PGAPPNAME", "PGCONNECT_TIMEOUT", "PGSSLMODE",
                "PGSSLKEY", "PGSSLCERT", "PGSSLSNI", "PGSSLROOTCERT", "PGSSLPASSWORD", "PGSSLNEGOTIATION",
                "PGTARGETSESSIONATTRS", "PGSERVICE", "PGSERVICEFILE", "PGTZ", "PGOPTIONS"}) {
                env.put(name, "");
            }
            env.put("DATABASE_URL", keyword);
            env.put("PGPASSWORD", userInfo[1]);
            env.put("REDIS_ADDR", redis.address);
            env.put("METRICS_ADDR", "127.0.0.1:" + port);
            ManagedProcess process = ManagedProcess.start(Support.launcher(), Support.forwardThreads(env));
            try {
                process.awaitHttp200(url(port, "/readyz"), Duration.ofSeconds(20));
            } finally {
                process.close();
            }
        }
    }

    private static void assertWhole(String body, long pending, long waiting) {
        assertThat(body).matches(Support.metricsAgePattern(pending, waiting));
    }

    private static String header(HttpResponse<String> response, String name) {
        return response.headers().firstValue(name).orElse("");
    }

    private static URI url(int port, String path) {
        return URI.create("http://127.0.0.1:" + port + path);
    }

    private static InetSocketAddress upstream(String dsn) {
        URI uri = URI.create(dsn);
        return new InetSocketAddress(uri.getHost(), uri.getPort());
    }

    private static Map<String, String> base() throws Exception {
        Map<String, String> env = new HashMap<>();
        env.put("METRICS_ADDR", "127.0.0.1:" + FreePort.ephemeral());
        return env;
    }

    private static Map<String, String> env(String dsn, String redis, int port) {
        Map<String, String> env = new HashMap<>();
        env.put("DATABASE_URL", dsn);
        env.put("REDIS_ADDR", redis);
        env.put("METRICS_ADDR", "127.0.0.1:" + port);
        return env;
    }

}
