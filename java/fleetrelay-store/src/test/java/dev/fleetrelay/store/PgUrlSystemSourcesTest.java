package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.catchThrowableOfType;

import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermissions;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.stream.Stream;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

/**
 * {@link PgUrl.Sources#system(Path, Map)} reads the home files the way the injected-source cases of
 * {@code PgUrlDifferentialTest} describe: a temporary home directory and an empty environment, one file kind at a
 * time. Classes and messages match the injected cases, and no message carries a path.
 */
class PgUrlSystemSourcesTest {

    private Path home;

    @BeforeEach
    void home() throws Exception {
        home = Files.createTempDirectory("pgurl-system-home");
        Files.createDirectories(home.resolve(".postgresql"));
    }

    @AfterEach
    void remove() throws Exception {
        try (Stream<Path> files = Files.walk(home)) {
            for (Path p : files.sorted(Comparator.reverseOrder()).toList()) {
                p.toFile().setReadable(true);
                Files.deleteIfExists(p);
            }
        }
    }

    private PgUrl.Sources system() {
        return PgUrl.Sources.system(home, Map.of());
    }

    private static byte[] ca() throws Exception {
        try (InputStream in = PgUrlSystemSourcesTest.class.getResourceAsStream("/pgurl-test-ca.crt")) {
            assertThat(in).isNotNull();
            return in.readAllBytes();
        }
    }

    @Test
    void rootCrtTurnsRequireIntoVerifyCaWithThatFile() throws Exception {
        Path root = home.resolve(".postgresql").resolve("root.crt");
        Files.write(root, ca());
        Properties require = PgUrl.build("postgres://db.example/fleet?sslmode=require", system()).url.properties();
        assertThat(require.getProperty("sslmode")).isEqualTo("verify-ca");
        assertThat(require.getProperty("sslrootcert")).isEqualTo(root.toString());
        Properties prefer = PgUrl.build("postgres://db.example/fleet", system()).url.properties();
        assertThat(prefer.getProperty("sslrootcert")).isEqualTo(root.toString());
    }

    @Test
    void theDriverDefaultPairFailsClosedOutsideDisable() throws Exception {
        Files.write(home.resolve(".postgresql").resolve("postgresql.crt"), ca());
        Files.writeString(home.resolve(".postgresql").resolve("postgresql.pk8"), "not read\n");
        PgUrl.Sources injected = PgUrl.Sources.test(Map.of(), List.of()).withDriverClientPair();
        for (String dsn : new String[] {"postgres://db.example/fleet", "postgres://db.example/fleet?sslmode=require"}) {
            PgUrl.ParseFailure got = catchThrowableOfType(() -> PgUrl.build(dsn, system()), PgUrl.ParseFailure.class);
            PgUrl.ParseFailure want = catchThrowableOfType(() -> PgUrl.build(dsn, injected), PgUrl.ParseFailure.class);
            assertThat(got).as(dsn).isNotNull();
            assertThat(got.errorClass()).as(dsn).isEqualTo(want.errorClass()).isEqualTo("tls");
            assertThat(got).as(dsn).hasMessage(want.getMessage()).hasMessageNotContaining("/");
        }
        assertThat(PgUrl.build("postgres://db.example/fleet?sslmode=disable", system()).url.properties()
                .getProperty("sslcert")).isNull();
    }

    @Test
    void theHomeClientPairFailsClosedOutsideDisable() throws Exception {
        Path cert = home.resolve(".postgresql").resolve("postgresql.crt");
        Path key = home.resolve(".postgresql").resolve("postgresql.key");
        Files.write(cert, ca());
        Files.writeString(key, "not read\n");
        PgUrl.Sources injected = new PgUrl.Sources(Map.of(), List.of(), "dbuser", null, cert.toString(),
                key.toString(), null);
        String dsn = "postgres://db.example/fleet";
        PgUrl.ParseFailure got = catchThrowableOfType(() -> PgUrl.build(dsn, system()), PgUrl.ParseFailure.class);
        PgUrl.ParseFailure want = catchThrowableOfType(() -> PgUrl.build(dsn, injected), PgUrl.ParseFailure.class);
        assertThat(got).isNotNull();
        assertThat(got.errorClass()).isEqualTo(want.errorClass());
        assertThat(got).hasMessage(want.getMessage()).hasMessageContaining("sslcert")
                .hasMessageNotContaining(home.toString());
        Properties disabled = PgUrl.build(dsn + "?sslmode=disable", system()).url.properties();
        assertThat(disabled.getProperty("sslcert")).isNull();
        assertThat(disabled.getProperty("sslkey")).isNull();
    }

    @Test
    void aPgpassWithoutAPasswordFailsClosedWithoutBeingRead() throws Exception {
        Path pgpass = home.resolve(".pgpass");
        Files.writeString(pgpass, "*:*:*:*:secret\n");
        Files.setPosixFilePermissions(pgpass, PosixFilePermissions.fromString("---------"));
        PgUrl.ParseFailure got = catchThrowableOfType(() -> PgUrl.build("postgres://db.example/fleet", system()),
                PgUrl.ParseFailure.class);
        assertThat(got).isNotNull();
        assertThat(got.errorClass()).isEqualTo("passfile");
        assertThat(got).hasMessage("passfile").hasMessageNotContaining(pgpass.toString());
        assertThat(PgUrl.build("postgres://db.example/fleet?password=pw", system()).url.properties()
                .getProperty("password")).isEqualTo("pw");
    }

    @Test
    void anEmptyHomeWithVerifyFullFailsAsSslrootcert() {
        PgUrl.ParseFailure got = catchThrowableOfType(
                () -> PgUrl.build("postgres://db.example/fleet?sslmode=verify-full", system()),
                PgUrl.ParseFailure.class);
        assertThat(got).isNotNull();
        assertThat(got.errorClass()).isEqualTo("sslrootcert");
        assertThat(PgUrl.build("postgres://db.example/fleet?sslmode=require", system()).url.properties()
                .getProperty("sslrootcert")).isNull();
    }

    @Test
    void noHomeReadsNoHomeFiles() {
        PgUrl.Sources none = PgUrl.Sources.system(null, Map.of("PGSSLMODE", "require"));
        Properties p = PgUrl.build("postgres://db.example/fleet", none).url.properties();
        assertThat(p.getProperty("sslrootcert")).isNull();
        assertThat(p.getProperty("sslmode")).isEqualTo("require");
    }
}
