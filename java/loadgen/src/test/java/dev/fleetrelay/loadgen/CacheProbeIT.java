package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.testsupport.ManagedProcess;
import dev.fleetrelay.testsupport.PostgresFixture;
import dev.fleetrelay.testsupport.RedisFixture;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Deque;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/**
 * The packaged services and a real PostgreSQL. The known number of reads is the control for the counters: without a
 * cache every read is one scan of the commands primary key, in the window it was sent in.
 */
class CacheProbeIT {

    private static final JsonMapper MAPPER = JsonMapper.builder().build();
    private static final List<String> MARKS = List.of("idle", "start", "warmed", "end");

    @Test
    @Timeout(value = 6, unit = TimeUnit.MINUTES)
    void readsAreCountedByTheDatabaseAndConsolesFollowTheirCommands() throws Exception {
        Deque<ManagedProcess> processes = new ArrayDeque<>();
        try (RedisFixture redis = RedisFixture.open(); PostgresFixture db = PostgresFixture.open()) {
            Set<Integer> used = new HashSet<>(LoadgenGatewayIT.RESERVED);
            String api = LoadgenGatewayIT.address(used);
            String console = LoadgenGatewayIT.address(used);
            String grpc = LoadgenGatewayIT.address(used);
            String metrics = LoadgenGatewayIT.address(used);
            Map<String, String> common = new LinkedHashMap<>(Map.of("DATABASE_URL", db.dsn, "REDIS_ADDR", redis.address,
                    "INTERNAL_SHARED_TOKEN", "dev-internal-only", "DEV_OPERATOR_TOKEN", "dev-operator-token"));
            processes.push(LoadgenGatewayIT.startJava("control-api", LoadgenGatewayIT.env(common, "HTTP_ADDR", api)));
            LoadgenGatewayIT.awaitReady("control-api", "http://" + api + "/readyz", processes);
            Map<String, String> gateway = LoadgenGatewayIT.env(common, "HTTP_ADDR", console);
            gateway.put("GRPC_ADDR", grpc);
            gateway.put("GATEWAY_ID", "cache-probe-it");
            gateway.put("CONTROL_API_URL", "http://" + api);
            processes.push(LoadgenGatewayIT.startJava("stream-gateway", gateway));
            LoadgenGatewayIT.awaitReady("stream-gateway", "http://" + console + "/readyz", processes);
            processes.push(LoadgenGatewayIT.startJava("dispatcher",
                    LoadgenGatewayIT.env(common, "METRICS_ADDR", metrics)));
            LoadgenGatewayIT.awaitReady("dispatcher", "http://" + metrics + "/readyz", processes);

            List<String> flags = List.of("--gateways", grpc, "--control-api", "http://" + api, "--database-url", db.dsn,
                    "--operator-token", "dev-operator-token", "--devices", "50", "--ids", "300", "--rate", "100",
                    "--warmup", "4", "--steady", "5");

            Path alone = probe(flags, List.of());
            JsonNode summary = MAPPER.readTree(Files.readString(alone.resolve("summary.json")));
            assertWindow(summary, "warmup", 400);
            assertWindow(summary, "steady", 500);
            List<JsonNode> counters = counters(alone);
            assertThat(scans(counters, "idle", "start")).as("the services alone").isZero();
            assertThat(scans(counters, "start", "warmed")).as("warm-up").isEqualTo(400);
            assertThat(scans(counters, "warmed", "end")).as("steady window").isEqualTo(500);
            assertThat(created(counters, "idle", "end")).as("commands created while reading").isZero();
            assertThat(HistogramLogs.read(alone.resolve("read.hlog")).stream().mapToLong(h -> h.getTotalCount()).sum())
                    .isEqualTo(900);
            assertThat(HistogramLogs.read(alone.resolve("lag.hlog"))).hasSize(9);
            String files = Files.readString(alone.resolve("summary.json")) + Files.readString(alone.resolve("pg-counters.json"));
            assertThat(files).doesNotContain("dev-operator-token").doesNotContain(db.dsn);

            // 2 sockets at 1 command per second each; a device that waits 600 ms keeps the gateway polling.
            Path observed = probe(flags, List.of("--observers", "2", "--observer-rate", "1", "--consoles", console,
                    "--adapter-delay-ms", "600"));
            summary = MAPPER.readTree(Files.readString(observed.resolve("summary.json")));
            assertWindow(summary, "steady", 500);
            JsonNode consoles = summary.get("windows").get("steady").get("observers");
            assertThat(consoles.toString())
                    .isEqualTo("{\"requested\":10,\"accepted\":10,\"finished\":{\"SUCCEEDED\":10},\"errors\":{}}");
            counters = counters(observed);
            assertThat(created(counters, "warmed", "end")).isEqualTo(10);
            assertThat(scans(counters, "warmed", "end")).as("reads, gateway polls and status changes")
                    .isGreaterThan(500 + 10 * 2);
            assertThat(HistogramLogs.read(observed.resolve("observer.hlog")).stream()
                    .mapToLong(h -> h.getTotalCount()).sum()).isEqualTo(18);
        } finally {
            while (!processes.isEmpty()) {
                ManagedProcess process = processes.pop();
                try {
                    process.stop(Duration.ofSeconds(6));
                } catch (RuntimeException e) {
                    process.close();
                }
            }
        }
    }

    private static Path probe(List<String> flags, List<String> more) throws Exception {
        String run = "it" + UUID.randomUUID().toString().substring(0, 8);
        Path output = Path.of("target", "cache-probe-it", run);
        List<String> all = new ArrayList<>(flags);
        all.addAll(List.of("--run", run, "--output", output.toString()));
        all.addAll(more);
        int code = CacheProbe.execute(CacheProbe.Options.parse(all.toArray(String[]::new)),
                new StartChecks.Limits(65_536, 32_768, 60_999), List.of());
        assertThat(code).as(Files.readString(output.resolve("summary.json"))).isZero();
        return output;
    }

    private static void assertWindow(JsonNode summary, String window, int reads) {
        assertThat(summary.get("windows").get(window).get("reads").toString())
                .isEqualTo("{\"attempted\":" + reads + ",\"succeeded\":" + reads + ",\"errors\":{}}");
    }

    private static List<JsonNode> counters(Path output) throws Exception {
        List<JsonNode> samples = new ArrayList<>();
        MAPPER.readTree(Files.readString(output.resolve("pg-counters.json"))).forEach(samples::add);
        assertThat(samples).extracting(sample -> sample.get("mark").asString()).isEqualTo(MARKS);
        return samples;
    }

    private static long scans(List<JsonNode> samples, String from, String to) {
        return value(samples, to, "/indexes/commands_pkey") - value(samples, from, "/indexes/commands_pkey");
    }

    private static long created(List<JsonNode> samples, String from, String to) {
        return value(samples, to, "/tables/commands/n_tup_ins") - value(samples, from, "/tables/commands/n_tup_ins");
    }

    private static long value(List<JsonNode> samples, String mark, String path) {
        return samples.get(MARKS.indexOf(mark)).get("counters").at(path).asLong();
    }
}
