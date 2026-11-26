package dev.fleetrelay.testsupport;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/** Decision, migration ordering, pgcrypto strip and postgres URL shape. No Docker. */
class FixtureRulesTest {

    @Test
    void imageTagMatchesGo() {
        assertThat(PostgresFixture.POSTGRES_IMAGE).isEqualTo("postgres:17.6-alpine");
        assertThat(RedisFixture.imageTag()).isEqualTo("redis:8.2-alpine");
    }

    @Test
    void redisContainerNameIsNotTheP21Label() {
        String name = RedisFixture.containerName();
        assertThat(name).startsWith("frj-tredis-" + ProcessHandle.current().pid() + "-");
        assertThat(name).doesNotStartWith("frj-p2-1");
    }

    @Test
    void redisImageIsTheComposeRedisService() {
        String compose = """
                services:
                  postgres:
                    image: postgres:17.6-alpine
                  redis:
                    image: redis:8.2-alpine
                    ports: ["127.0.0.1:1:6379"]
                  other:
                    image: redis:latest
                """;
        assertThat(RedisFixture.imageFromCompose(compose)).isEqualTo("redis:8.2-alpine");
    }

    @Test
    void redisDecisionMatchesThePostgresRule() {
        FixtureDecision skip = FixtureDecision.decide(null, false, false, RedisFixture.FAIL_MESSAGE,
                RedisFixture.SKIP_MESSAGE);
        assertThat(skip.action).isEqualTo(FixtureDecision.Action.SKIP);
        assertThat(skip.message).isEqualTo(RedisFixture.SKIP_MESSAGE);
        FixtureDecision fail = FixtureDecision.decide(" ", false, true, RedisFixture.FAIL_MESSAGE,
                RedisFixture.SKIP_MESSAGE);
        assertThat(fail.action).isEqualTo(FixtureDecision.Action.FAIL);
        assertThat(fail.message).isEqualTo(RedisFixture.FAIL_MESSAGE);
        FixtureDecision external = FixtureDecision.decide("127.0.0.1:6379", true, true, RedisFixture.FAIL_MESSAGE,
                RedisFixture.SKIP_MESSAGE);
        assertThat(external.action).isEqualTo(FixtureDecision.Action.EXTERNAL);
        assertThat(external.databaseUrl).isEqualTo("127.0.0.1:6379");
        FixtureDecision container = FixtureDecision.decide(null, true, true, RedisFixture.FAIL_MESSAGE,
                RedisFixture.SKIP_MESSAGE);
        assertThat(container.action).isEqualTo(FixtureDecision.Action.CONTAINER);
    }

    @Test
    void externalUrlWinsOverDockerAndRequire() {
        FixtureDecision d = FixtureDecision.decide("postgres://localhost/db", false, true);
        assertThat(d.action).isEqualTo(FixtureDecision.Action.EXTERNAL);
        assertThat(d.databaseUrl).isEqualTo("postgres://localhost/db");
    }

    @Test
    void dockerWithoutUrlUsesContainerEvenWhenRequired() {
        FixtureDecision d = FixtureDecision.decide("  ", true, true);
        assertThat(d.action).isEqualTo(FixtureDecision.Action.CONTAINER);
    }

    @Test
    void missingDatabaseSkipsUnlessRequired() {
        FixtureDecision skip = FixtureDecision.decide(null, false, false);
        assertThat(skip.action).isEqualTo(FixtureDecision.Action.SKIP);
        assertThat(skip.message).isEqualTo(PostgresFixture.SKIP_MESSAGE);
        FixtureDecision fail = FixtureDecision.decide("", false, true);
        assertThat(fail.action).isEqualTo(FixtureDecision.Action.FAIL);
        assertThat(fail.message).isEqualTo(PostgresFixture.FAIL_MESSAGE);
    }

    @Test
    void pgcryptoStripRemovesOnlyTheFirstOccurrence() {
        String sql = "CREATE EXTENSION IF NOT EXISTS pgcrypto;\nCREATE TABLE t(id int);\n"
                + "CREATE EXTENSION IF NOT EXISTS pgcrypto;\n";
        assertThat(PostgresFixture.stripPgcrypto(sql)).isEqualTo(
                "\nCREATE TABLE t(id int);\nCREATE EXTENSION IF NOT EXISTS pgcrypto;\n");
    }

    @Test
    void upMigrationsAreSortedAndIgnoreOtherFiles(@TempDir Path dir) throws IOException {
        Files.writeString(dir.resolve("000002_b.up.sql"), "b");
        Files.writeString(dir.resolve("000001_a.up.sql"), "a");
        Files.writeString(dir.resolve("000003_c.down.sql"), "c");
        Files.writeString(dir.resolve("notes.txt"), "n");
        assertThat(PostgresFixture.upMigrations(dir)).extracting(p -> p.getFileName().toString())
                .containsExactly("000001_a.up.sql", "000002_b.up.sql");
    }

    @Test
    void realMigrationsStayOrderedAndStripTheExtension() throws IOException {
        Path dir = Path.of("../../migrations").toAbsolutePath().normalize();
        if (!Files.isDirectory(dir)) {
            dir = PostgresFixture.migrationsDir();
        }
        List<Path> files = PostgresFixture.upMigrations(dir);
        assertThat(files).isNotEmpty().isSorted();
        assertThat(files.get(0).getFileName().toString()).isEqualTo("000001_initial.up.sql");
        String raw = PostgresFixture.read(files.get(0));
        assertThat(raw).startsWith("CREATE EXTENSION IF NOT EXISTS pgcrypto;");
        assertThat(PostgresFixture.stripPgcrypto(raw)).doesNotContain("pgcrypto");
    }

    @Test
    void migrationsDirHonoursThePropertyAndOtherwiseWalksUp(@TempDir Path root) throws IOException {
        Path prop = root.resolve("from-property");
        Files.createDirectories(prop);
        assertThat(PostgresFixture.resolveMigrationsDir(prop.toString(), root)).isEqualTo(prop.toAbsolutePath().normalize());
        Path nested = root.resolve("a/b");
        Files.createDirectories(nested);
        Files.createDirectories(root.resolve("migrations"));
        Files.writeString(root.resolve("migrations/000001_initial.up.sql"), "-- up");
        assertThat(PostgresFixture.resolveMigrationsDir(null, nested)).isEqualTo(root.resolve("migrations"));
        assertThat(PostgresFixture.resolveMigrationsDir("  ", nested)).isEqualTo(root.resolve("migrations"));
    }

    @Test
    void searchPathOverridesAndKeepsTheRestOfTheUrl() {
        String dsn = PostgresFixture.withSearchPath(
                "postgres://fleet:p%40ss@db.example:6543/fleetrelay?sslmode=disable&search_path=public", "test_abc");
        assertThat(dsn).isEqualTo(
                "postgres://fleet:p%40ss@db.example:6543/fleetrelay?search_path=test_abc&sslmode=disable");
        PgEndpoint again = PgEndpoint.parse(dsn);
        assertThat(again.jdbcUrl).isEqualTo("jdbc:postgresql://db.example:6543/fleetrelay");
        assertThat(again.user).isEqualTo("fleet");
        assertThat(again.password).isEqualTo("p@ss");
        assertThat(again.dsn("s2")).contains("search_path=s2").doesNotContain("search_path=test_abc");
    }

    @Test
    void endpointDefaultsPortAndBracketsIpv6() {
        PgEndpoint local = PgEndpoint.parse("postgresql://localhost/fleet");
        assertThat(local.jdbcUrl).isEqualTo("jdbc:postgresql://localhost:5432/fleet");
        assertThat(local.user).isNull();
        PgEndpoint v6 = PgEndpoint.parse("postgres://[::1]:5432/fleet?sslmode=disable&connect_timeout=2");
        assertThat(v6.jdbcUrl).isEqualTo("jdbc:postgresql://[::1]:5432/fleet");
        assertThat(v6.property("sslmode")).isEqualTo("disable");
        assertThat(v6.property("connectTimeout")).isEqualTo("2");
        String withSchema = v6.dsn("test_abc");
        assertThat(withSchema).contains("[::1]:5432").contains("sslmode=disable").contains("connect_timeout=2")
                .contains("search_path=test_abc");
    }

    @Test
    void endpointRejectsANonPostgresUrl() {
        assertThatThrownBy(() -> PgEndpoint.parse("mysql://h/d")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> PgEndpoint.parse("postgres://localhost")).isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void userInfoEncoderLeavesUnreservedCharacters() {
        assertThat(PgEndpoint.encodeUserInfo("fleet")).isEqualTo("fleet");
        assertThat(PgEndpoint.encodeUserInfo("p@ss")).isEqualTo("p%40ss");
    }

    @Test
    void quoteIdentEscapesQuotes() {
        assertThat(PostgresFixture.quoteIdent("test_ab")).isEqualTo("\"test_ab\"");
        assertThat(PostgresFixture.quoteIdent("a\"b")).isEqualTo("\"a\"\"b\"");
    }
}
