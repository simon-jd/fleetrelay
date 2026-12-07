package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.GoBinaries;
import dev.fleetrelay.testsupport.ManagedProcess;
import dev.fleetrelay.testsupport.PostgresFixture;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.PosixFilePermissions;
import java.time.Duration;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Stream;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

/**
 * The jar and the Go binary as processes (contract A5): listen-address forms, startup failures and exit codes
 * (inventory §12), the REDIS_ADDR and token env vars, SIGTERM (AM2), D-10/D-11/D-12 on the jar, and the AM11
 * header-flood guard with its negative control. Every process runs with TZ=UTC (AM4).
 */
class ControlApiProcessIT {

    static final Path EVIDENCE = Path.of("target", "process-it-evidence.txt");
    private static Path javaLauncher;
    private static Path goBinary;

    @BeforeAll
    static void binaries() throws IOException {
        // FLEETRELAY_P2_3_JAR: another build of the jar, for saved negative controls only
        String override = System.getenv("FLEETRELAY_P2_3_JAR");
        Path jar = (override == null || override.isBlank() ? Path.of("target", "control-api.jar") : Path.of(override))
                .toAbsolutePath();
        assertThat(jar).exists();
        Path dir = Path.of("target", "it-bin");
        Files.createDirectories(dir);
        javaLauncher = dir.resolve("control-api").toAbsolutePath();
        String java = Path.of(System.getProperty("java.home"), "bin", "java").toString();
        Files.writeString(javaLauncher, "#!/bin/sh\nexec \"" + java + "\" " + TestThreads.childJvmOptions()
                + "${FLEETRELAY_JAVA_OPTS-} -jar \"" + jar
                + "\"\n");
        Files.setPosixFilePermissions(javaLauncher, PosixFilePermissions.fromString("rwxr-xr-x"));
        goBinary = GoBinaries.resolve().resolve("control-api");
        Files.writeString(EVIDENCE, "");
    }

    static void evidence(String line) throws IOException {
        Files.writeString(EVIDENCE, line + "\n", StandardOpenOption.APPEND);
    }

    static Map<String, String> env(String httpAddr) {
        Map<String, String> env = new HashMap<>();
        env.put("TZ", "UTC");
        env.put("HTTP_ADDR", httpAddr);
        env.put("DATABASE_URL", "");
        env.put("REDIS_ADDR", "");
        env.put("INTERNAL_SHARED_TOKEN", "");
        env.put("DEV_OPERATOR_TOKEN", "");
        env.put("DEV_VIEWER_TOKEN", "");
        env.put("FLEETRELAY_JAVA_OPTS", "");
        return env;
    }

    static List<Path> both() {
        return List.of(goBinary, javaLauncher);
    }

    static String side(Path binary) {
        return binary.equals(goBinary) ? "go" : "java";
    }

    /** The TCP port this process listens on, from its socket inodes and /proc/net/tcp{,6}. */
    static int listeningPort(long pid) throws Exception {
        long deadline = System.nanoTime() + Duration.ofSeconds(60).toNanos();
        while (System.nanoTime() < deadline) {
            Set<String> inodes = new HashSet<>();
            try (Stream<Path> fds = Files.list(Path.of("/proc", Long.toString(pid), "fd"))) {
                for (Path fd : fds.toList()) {
                    try {
                        String target = Files.readSymbolicLink(fd).toString();
                        if (target.startsWith("socket:[")) {
                            inodes.add(target.substring(8, target.length() - 1));
                        }
                    } catch (IOException ignored) {
                        // fd closed meanwhile
                    }
                }
            }
            for (String table : new String[] {"tcp", "tcp6"}) {
                List<String> lines = Files.readAllLines(Path.of("/proc", Long.toString(pid), "net", table));
                for (String line : lines.subList(1, lines.size())) {
                    String[] f = line.trim().split("\\s+");
                    if (f.length > 9 && f[3].equals("0A") && inodes.contains(f[9])) {
                        return Integer.parseInt(f[1].substring(f[1].indexOf(':') + 1), 16);
                    }
                }
            }
            Thread.sleep(50);
        }
        throw new IllegalStateException("no listening socket for pid " + pid);
    }

    static int awaitExit(ManagedProcess process) throws InterruptedException {
        long deadline = System.nanoTime() + Duration.ofSeconds(60).toNanos();
        while (process.alive() && System.nanoTime() < deadline) {
            Thread.sleep(50);
        }
        assertThat(process.alive()).as("process exited").isFalse();
        process.close();
        return process.exitCode();
    }

    static String log(ManagedProcess process) throws IOException {
        return Files.readString(process.logFile());
    }

    static RawHttp.Response get(String host, int port, String path) throws IOException {
        try (Socket socket = new Socket(InetAddress.getByName(host), port)) {
            socket.getOutputStream().write(RawHttp.request("GET", path, (byte[]) null));
            socket.getOutputStream().flush();
            socket.setSoTimeout(10_000);
            RawHttp.Conn conn = new RawHttp.Conn(socket);
            return conn.read("GET");
        }
    }

    @Test
    void listenAddressForms() throws Exception {
        String[][] forms = {{"127.0.0.1:0", "127.0.0.1"}, {":0", "127.0.0.1"}, {"[::1]:0", "::1"}};
        for (Path binary : both()) {
            for (String[] form : forms) {
                try (ManagedProcess p = ManagedProcess.start(binary, env(form[0]))) {
                    int port = listeningPort(p.pid());
                    RawHttp.Response r = get(form[1], port, "/healthz");
                    assertThat(r.status()).as(side(binary) + " " + form[0]).isEqualTo(200);
                    assertThat(log(p)).contains("\"msg\":\"control-api listening\",\"addr\":\"" + form[0] + "\"");
                    assertThat(log(p)).contains("\"msg\":\"using in-memory store; state is not durable\"");
                }
            }
        }
    }

    @Test
    void listenFailuresExitOneWithServerStopped() throws Exception {
        try (ServerSocket taken = new ServerSocket(0, 1, InetAddress.getLoopbackAddress())) {
            String bound = "127.0.0.1:" + taken.getLocalPort();
            for (Path binary : both()) {
                for (String addr : new String[] {"127.0.0.1", bound}) {
                    try (ManagedProcess p = ManagedProcess.start(binary, env(addr))) {
                        assertThat(awaitExit(p)).as(side(binary) + " " + addr).isEqualTo(1);
                        assertThat(log(p)).contains("\"msg\":\"server stopped\"");
                        evidence(side(binary) + " HTTP_ADDR=" + addr + " exit=" + p.exitCode());
                    }
                }
            }
        }
    }

    @Test
    void unreachablePostgresExitsOne() throws Exception {
        for (Path binary : both()) {
            Map<String, String> env = env("127.0.0.1:0");
            env.put("DATABASE_URL", "postgres://fleetrelay:x@127.0.0.1:1/x?sslmode=disable");
            try (ManagedProcess p = ManagedProcess.start(binary, env)) {
                assertThat(awaitExit(p)).as(side(binary)).isEqualTo(1);
                assertThat(log(p)).contains("\"msg\":\"postgres unavailable\"").doesNotContain("server stopped");
                evidence(side(binary) + " DATABASE_URL=127.0.0.1:1 exit=" + p.exitCode());
            }
        }
    }

    @Test
    void durableModeRedisRules() throws Exception {
        try (PostgresFixture db = PostgresFixture.open()) {
            for (Path binary : both()) {
                Map<String, String> env = env("127.0.0.1:0");
                env.put("DATABASE_URL", db.dsn);
                try (ManagedProcess p = ManagedProcess.start(binary, env)) {
                    assertThat(awaitExit(p)).as(side(binary)).isEqualTo(1);
                    assertThat(log(p)).contains(
                            "\"msg\":\"REDIS_ADDR is required with durable mode to enforce REQUIRE_ONLINE\"");
                }
                env.put("REDIS_ADDR", "127.0.0.1:" + FreePort.ephemeral());
                try (ManagedProcess up = ManagedProcess.start(binary, env)) {
                    int port = listeningPort(up.pid());
                    assertThat(get("127.0.0.1", port, "/healthz").status()).as(side(binary)).isEqualTo(200);
                    RawHttp.Response ready = get("127.0.0.1", port, "/readyz");
                    assertThat(ready.status()).as(side(binary)).isEqualTo(503);
                    assertThat(ready.text()).isEqualTo("{\"status\":\"unavailable\"}\n");
                }
            }
        }
    }

    @Test
    void memoryModeWithRedisUsesRedisForReadiness() throws Exception {
        for (Path binary : both()) {
            Map<String, String> env = env("127.0.0.1:0");
            env.put("REDIS_ADDR", "127.0.0.1:" + FreePort.ephemeral());
            try (ManagedProcess p = ManagedProcess.start(binary, env)) {
                int port = listeningPort(p.pid());
                assertThat(log(p)).contains("using in-memory store; state is not durable");
                assertThat(get("127.0.0.1", port, "/healthz").status()).isEqualTo(200);
                assertThat(get("127.0.0.1", port, "/readyz").status()).as(side(binary)).isEqualTo(503);
            }
        }
    }

    @Test
    void tokenEnvironmentVariables() throws Exception {
        for (Path binary : both()) {
            Map<String, String> env = env("127.0.0.1:0");
            env.put("INTERNAL_SHARED_TOKEN", "it-internal");
            env.put("DEV_VIEWER_TOKEN", "it-viewer");
            try (ManagedProcess p = ManagedProcess.start(binary, env)) {
                int port = listeningPort(p.pid());
                String s = side(binary);
                assertThat(RawHttp.get(port, "/v1/devices", "Authorization: Bearer it-viewer").status()).as(s)
                        .isEqualTo(200);
                assertThat(RawHttp.get(port, "/v1/devices", "Authorization: Bearer dev-viewer-token").status()).as(s)
                        .isEqualTo(403);
                assertThat(RawHttp.post(port, "/v1/sessions", "{}", "X-FleetRelay-Internal-Token: it-internal")
                        .status()).as(s).isEqualTo(400);
                assertThat(RawHttp.post(port, "/v1/sessions", "{}", "X-FleetRelay-Internal-Token: dev-internal-only")
                        .status()).as(s).isEqualTo(403);
                assertThat(RawHttp.post(port, "/v1/leases/acquire", "{", "Authorization: Bearer dev-operator-token")
                        .status()).as(s + " empty DEV_OPERATOR_TOKEN keeps the default").isEqualTo(400);
            }
        }
    }

    @Test
    void sigtermEndsBothWith143() throws Exception {
        for (Path binary : both()) {
            try (ManagedProcess p = ManagedProcess.start(binary, env("127.0.0.1:0"))) {
                int port = listeningPort(p.pid());
                assertThat(get("127.0.0.1", port, "/healthz").status()).isEqualTo(200);
                int code = p.stop(Duration.ofSeconds(10));
                assertThat(code).as(side(binary)).isEqualTo(143);
                assertThat(log(p)).doesNotContain("server stopped");
                evidence(side(binary) + " SIGTERM exit=" + code);
            }
        }
    }

    @Test
    void tomcatDifferencesOnTheJar() throws Exception {
        try (ManagedProcess p = ManagedProcess.start(javaLauncher, env("127.0.0.1:0"))) {
            int port = listeningPort(p.pid());
            RawHttp.Response chunk = RawHttp.exchange(port, ("POST /nope HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: "
                    + "chunked\r\n\r\nzz\r\nabc\r\n0\r\n\r\n").getBytes(StandardCharsets.US_ASCII));
            assertThat(chunk.statusLine()).isEqualTo("HTTP/1.1 400 ");
            assertThat(chunk.text()).isEqualTo(ConnectionRuleTest.TOMCAT_400);
            assertThat(chunk.close()).isTrue();
            RawHttp.Response http10 = RawHttp.exchange(port,
                    "GET /healthz HTTP/1.0\r\nHost: x\r\n\r\n".getBytes(StandardCharsets.US_ASCII));
            assertThat(http10.statusLine()).isEqualTo("HTTP/1.1 200 ");
            assertThat(http10.header("Connection")).isEqualTo("close");
            assertThat(RawHttp.get(port, "/healthz", "X-Pad: " + "a".repeat(63 * 1024)).status()).isEqualTo(200);
            RawHttp.Response over = RawHttp.get(port, "/healthz", "X-Pad: " + "a".repeat(65 * 1024));
            assertThat(over.statusLine()).isEqualTo("HTTP/1.1 400 ");
            assertThat(over.close()).isTrue();
        }
    }

    /** V4/R0-10: REDIS_ADDR forms go-redis only fails on dial keep the process up; /readyz is 503 on both. */
    @Test
    void redisAddressFormsFailOnlyOnUse() throws Exception {
        for (Path binary : both()) {
            for (String addr : new String[] {"redis://127.0.0.1:1", "127.0.0.1:99999", "127.0.0.1"}) {
                Map<String, String> env = env("127.0.0.1:0");
                env.put("REDIS_ADDR", addr);
                try (ManagedProcess p = ManagedProcess.start(binary, env)) {
                    int port = listeningPort(p.pid());
                    assertThat(get("127.0.0.1", port, "/healthz").status()).as(side(binary) + " " + addr)
                            .isEqualTo(200);
                    assertThat(get("127.0.0.1", port, "/readyz").status()).as(side(binary) + " " + addr)
                            .isEqualTo(503);
                }
            }
        }
    }

    /**
     * P5-3: an unknown {@code fleetrelay.threads} refuses to start before any listener binds or any store or Redis
     * call (here a durable configuration whose PostgreSQL and Redis do not exist): exit 1, the JVM's own
     * uncaught-exception text on stderr, nothing on stdout (no slog line, not even {@code control-api listening}), and
     * the configured port stays free. The platform subclass runs it too; the test's own option comes last and wins.
     */
    @Test
    void unknownThreadModelRefusesToStart() throws Exception {
        int port = FreePort.ephemeral();
        Map<String, String> env = env("127.0.0.1:" + port);
        env.put("DATABASE_URL", "postgres://u:p@127.0.0.1:" + FreePort.ephemeral() + "/db?sslmode=disable");
        env.put("REDIS_ADDR", "127.0.0.1:" + FreePort.ephemeral());
        env.put("FLEETRELAY_JAVA_OPTS", "-Dfleetrelay.threads=bogus");
        long started = System.nanoTime();
        try (Split p = Split.start(javaLauncher, env)) {
            assertThat(p.awaitExit()).isEqualTo(1);
            long millis = Duration.ofNanos(System.nanoTime() - started).toMillis();
            evidence("unknownThreadModelRefusesToStart\texit=1\tms=" + millis);
            assertThat(Files.readString(p.stdout())).isEmpty();
            assertThat(Files.readString(p.stderr()))
                    .contains("java.lang.IllegalStateException: fleetrelay.threads must be virtual or platform, "
                            + "got \"bogus\"");
        }
        try (ServerSocket free = new ServerSocket(port, 1, InetAddress.getByName("127.0.0.1"))) {
            assertThat(free.getLocalPort()).isEqualTo(port);
        }
    }

    /** A process with stdout and stderr in separate files (ManagedProcess merges them). */
    record Split(Process process, Path stdout, Path stderr) implements AutoCloseable {
        static Split start(Path binary, Map<String, String> env) throws IOException {
            Path dir = Path.of("target", "split-process");
            Files.createDirectories(dir);
            String id = java.util.UUID.randomUUID().toString();
            Path out = dir.resolve(id + ".stdout");
            Path err = dir.resolve(id + ".stderr");
            ProcessBuilder builder = new ProcessBuilder("setsid", binary.toString());
            builder.environment().putAll(env);
            builder.redirectOutput(out.toFile());
            builder.redirectError(err.toFile());
            return new Split(builder.start(), out, err);
        }

        int awaitExit() throws InterruptedException {
            assertThat(process.waitFor(60, java.util.concurrent.TimeUnit.SECONDS)).isTrue();
            return process.exitValue();
        }

        @Override
        public void close() throws InterruptedException {
            if (process.isAlive()) {
                process.destroy();
                if (!process.waitFor(10, java.util.concurrent.TimeUnit.SECONDS)) {
                    process.destroyForcibly();
                    process.waitFor(5, java.util.concurrent.TimeUnit.SECONDS);
                }
            }
        }

        /** Every stdout line is one slog JSON object (inventory §12); library output went to stderr. */
        List<String> stdoutLines() throws IOException {
            List<String> lines = Files.readAllLines(stdout);
            for (String line : lines) {
                assertThat(line).as("stdout line").startsWith("{\"time\":").endsWith("}");
                assertThat(dev.fleetrelay.core.json.GoJson.read(line, Map.class)).containsKeys("time", "level", "msg");
            }
            return lines;
        }
    }

    /** V5: stdout carries only slog JSON lines on startup failures, durable start, outages and SIGTERM. */
    @Test
    void stdoutIsOnlySlogJson() throws Exception {
        try (ServerSocket taken = new ServerSocket(0, 1, InetAddress.getLoopbackAddress());
                PostgresFixture db = PostgresFixture.open()) {
            for (Path binary : both()) {
                String s = side(binary);
                try (Split p = Split.start(binary, env("127.0.0.1:" + taken.getLocalPort()))) {
                    assertThat(p.awaitExit()).as(s).isEqualTo(1);
                    assertThat(p.stdoutLines()).as(s).hasSize(3).last().asString().contains("server stopped");
                }
                Map<String, String> unreachable = env("127.0.0.1:0");
                unreachable.put("DATABASE_URL", "postgres://fleetrelay:x@127.0.0.1:1/x?sslmode=disable");
                try (Split p = Split.start(binary, unreachable)) {
                    assertThat(p.awaitExit()).as(s).isEqualTo(1);
                    assertThat(p.stdoutLines()).as(s).hasSize(1).first().asString().contains("postgres unavailable");
                }
                Map<String, String> durable = env("127.0.0.1:0");
                durable.put("DATABASE_URL", db.dsn);
                durable.put("REDIS_ADDR", "127.0.0.1:" + FreePort.ephemeral());
                try (Split p = Split.start(binary, durable)) {
                    int port = listeningPort(p.process().pid());
                    assertThat(get("127.0.0.1", port, "/readyz").status()).isEqualTo(503);
                    assertThat(get("127.0.0.1", port, "/readyz").status()).isEqualTo(503);
                    assertThat(RawHttp.get(port, "/v1/devices", "Authorization: Bearer dev-viewer-token").status())
                            .isEqualTo(200);
                    p.process().destroy();
                    assertThat(p.awaitExit()).as(s).isEqualTo(143);
                    assertThat(p.stdoutLines()).as(s).hasSize(1).first().asString().contains("control-api listening");
                }
            }
        }
    }

    /**
     * A keyword/value {@code DATABASE_URL} plus {@code PGPASSWORD} opens the fixture database. {@code /readyz} is 200
     * with Redis up.
     */
    @Test
    void keywordValueDsnWithPgPassword() throws Exception {
        try (PostgresFixture db = PostgresFixture.open();
                dev.fleetrelay.testsupport.RedisFixture redis = dev.fleetrelay.testsupport.RedisFixture.open()) {
            java.net.URI uri = java.net.URI.create(db.dsn);
            String[] userInfo = uri.getUserInfo().split(":", 2);
            String dbName = uri.getPath().substring(1);
            String keyword = "host=" + uri.getHost() + " port=" + uri.getPort() + " user=" + userInfo[0] + " dbname="
                    + dbName + " sslmode=disable";
            Map<String, String> env = env("127.0.0.1:0");
            // An empty PG* value is unset for pgconn and PgUrl; this keeps the build machine's PG* out of the child.
            for (String name : new String[] {"PGHOST", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSFILE", "PGAPPNAME", "PGCONNECT_TIMEOUT", "PGSSLMODE",
                "PGSSLKEY", "PGSSLCERT", "PGSSLSNI", "PGSSLROOTCERT", "PGSSLPASSWORD", "PGSSLNEGOTIATION",
                "PGTARGETSESSIONATTRS", "PGSERVICE", "PGSERVICEFILE", "PGTZ", "PGOPTIONS"}) {
                env.put(name, "");
            }
            env.put("DATABASE_URL", keyword);
            env.put("PGPASSWORD", userInfo[1]);
            env.put("REDIS_ADDR", redis.address);
            try (ManagedProcess p = ManagedProcess.start(javaLauncher, env)) {
                int port = listeningPort(p.pid());
                assertThat(get("127.0.0.1", port, "/readyz").status()).isEqualTo(200);
            }
        }
    }

    /** Opens {@code n} connections that each send a partial header block and stall. */
    static List<Socket> stall(int port, int n) throws IOException {
        List<Socket> sockets = new ArrayList<>();
        byte[] partial = "GET /healthz HTTP/1.1\r\nHost: x\r\nX-Partial: a".getBytes(StandardCharsets.US_ASCII);
        for (int i = 0; i < n; i++) {
            try {
                Socket s = new Socket("127.0.0.1", port);
                OutputStream out = s.getOutputStream();
                out.write(partial);
                out.flush();
                sockets.add(s);
            } catch (IOException e) {
                break; // the server is gone (negative control)
            }
        }
        return sockets;
    }

    static void closeAll(List<Socket> sockets) {
        for (Socket s : sockets) {
            try {
                s.close();
            } catch (IOException ignored) {
                // already closed
            }
        }
    }

    /** AM11: 300 stalled partial-header connections at the 64 KiB limit and the image heap leave the service up. */
    @Test
    void headerFlood() throws Exception {
        Map<String, String> env = env("127.0.0.1:0");
        env.put("FLEETRELAY_JAVA_OPTS", "-Xmx128m -XX:+ExitOnOutOfMemoryError");
        try (ManagedProcess p = ManagedProcess.start(javaLauncher, env)) {
            int port = listeningPort(p.pid());
            List<Socket> sockets = stall(port, 300);
            try {
                Thread.sleep(3000);
                assertThat(sockets).hasSize(300);
                assertThat(p.alive()).isTrue();
                assertThat(RawHttp.get(port, "/healthz").status()).isEqualTo(200);
                evidence("headerFlood 64KB: 300 stalled connections, alive=" + p.alive() + ", /healthz 200");
            } finally {
                closeAll(sockets);
            }
        }
    }

    /**
     * AM11/AM12 negative control: the same flood with Go's 1 MiB + 4 KiB limit (system property outranks
     * application.properties) kills the JVM. A 70 KiB header first shows the override took effect.
     */
    @Test
    void headerFloodNegativeControl() throws Exception {
        Map<String, String> env = env("127.0.0.1:0");
        env.put("FLEETRELAY_JAVA_OPTS",
                "-Xmx128m -XX:+ExitOnOutOfMemoryError -Dserver.max-http-request-header-size=1052672B");
        ManagedProcess p = ManagedProcess.start(javaLauncher, env);
        List<Socket> sockets = new ArrayList<>();
        try {
            int port = listeningPort(p.pid());
            RawHttp.Response wide = RawHttp.get(port, "/healthz", "X-Pad: " + "a".repeat(70 * 1024));
            assertThat(wide.status()).as("override in effect").isEqualTo(200);
            sockets = stall(port, 300);
            int code = awaitExit(p);
            String text = log(p);
            evidence("headerFloodNegativeControl 1MiB: 70KiB header status=" + wide.status() + ", opened="
                    + sockets.size() + ", exit=" + code + ", log tail="
                    + text.substring(Math.max(0, text.length() - 300)).replace('\n', ' '));
            assertThat(code).isEqualTo(3);
            assertThat(text).contains("OutOfMemoryError");
        } finally {
            closeAll(sockets);
            p.close();
        }
    }

    /** A launcher that exports the given shell assignments (printf escapes allowed) and runs {@code binary}. */
    static Path withShellEnv(Path binary, String name, String assignments) throws IOException {
        Path launcher = Path.of("target", "it-bin", name + "-" + side(binary)).toAbsolutePath();
        Files.writeString(launcher, "#!/bin/sh\n" + assignments + "\nexec \"" + binary + "\"\n");
        Files.setPosixFilePermissions(launcher, PosixFilePermissions.fromString("rwxr-xr-x"));
        return launcher;
    }

    /**
     * V10: tokens are compared as the raw environment bytes on both binaries. A Latin-1 INTERNAL_SHARED_TOKEN
     * (t 0xF6 k) matches the same raw header bytes; its UTF-8 or U+FFFD forms do not.
     */
    @Test
    void nonUtf8TokenBytesFromTheEnvironment() throws Exception {
        for (Path binary : both()) {
            Path launcher = withShellEnv(binary, "latin1-token",
                    "INTERNAL_SHARED_TOKEN=$(printf 't\\366k'); export INTERNAL_SHARED_TOKEN");
            Map<String, String> env = env("127.0.0.1:0");
            env.remove("INTERNAL_SHARED_TOKEN");
            try (ManagedProcess p = ManagedProcess.start(launcher, env)) {
                int port = listeningPort(p.pid());
                String s = side(binary);
                assertThat(RawHttp.exchange(port, RawHttp.request("POST", "/v1/sessions", "{",
                        "X-FleetRelay-Internal-Token: t\u00f6k")).status()).as(s + " raw bytes").isEqualTo(400);
                assertThat(RawHttp.exchange(port, RawHttp.request("POST", "/v1/sessions", "{",
                        "X-FleetRelay-Internal-Token: t\u00c3\u00b6k")).status()).as(s + " UTF-8").isEqualTo(403);
                assertThat(RawHttp.exchange(port, RawHttp.request("POST", "/v1/sessions", "{",
                        "X-FleetRelay-Internal-Token: t\u00ef\u00bf\u00bdk")).status()).as(s + " U+FFFD").isEqualTo(403);
                evidence(s + " latin-1 INTERNAL_SHARED_TOKEN: raw 400, utf-8 403, U+FFFD 403");
            }
        }
    }

    /**
     * V2-N-a1-3: under a Turkish JVM default locale the jar still matches field names with Go's fold only, so a
     * U+0130 key is an unknown field (400 on both; Java answered 404 before, the key binding to device_id).
     */
    @Test
    void turkishDefaultLocaleDoesNotChangeNameMatching() throws Exception {
        for (Path binary : both()) {
            Map<String, String> env = env("127.0.0.1:0");
            env.put("FLEETRELAY_JAVA_OPTS", "-Duser.language=tr -Duser.country=TR");
            try (ManagedProcess p = ManagedProcess.start(binary, env)) {
                int port = listeningPort(p.pid());
                for (String body : new String[] {"{\"device_\u0130d\":\"nobody\"}", "{\"DEV\u0130CE_ID\":\"nobody\"}"}) {
                    RawHttp.Response r = RawHttp.exchange(port, RawHttp.request("POST", "/v1/leases/acquire",
                            body.getBytes(StandardCharsets.UTF_8), "Authorization: Bearer dev-operator-token"));
                    assertThat(r.status()).as(side(binary) + " " + body).isEqualTo(400);
                    assertThat(r.text()).isEqualTo("{\"error\":\"invalid request\"}\n");
                }
                RawHttp.Response control = RawHttp.exchange(port, RawHttp.request("POST", "/v1/leases/acquire",
                        "{\"DEVICE_ID\":\"nobody\"}".getBytes(StandardCharsets.UTF_8),
                        "Authorization: Bearer dev-operator-token"));
                assertThat(control.status()).as(side(binary) + " ASCII fold binds").isEqualTo(404);
            }
        }
    }

    /**
     * R2-P1 on both binaries: /readyz against a refused REDIS_ADDR takes go-redis's dial retries on both (Go
     * measured 1647-1749 ms), and a Redis that starts listening 0.3 s after the request is reached (200).
     */
    @Test
    void redisDialRetriesOnBothBinaries() throws Exception {
        try (dev.fleetrelay.testsupport.RedisFixture redis = dev.fleetrelay.testsupport.RedisFixture.open()) {
            String[] hp = redis.address.split(":");
            java.net.InetSocketAddress upstream = new java.net.InetSocketAddress(hp[0], Integer.parseInt(hp[1]));
            for (Path binary : both()) {
                int redisPort = FreePort.ephemeral();
                Map<String, String> env = env("127.0.0.1:0");
                env.put("REDIS_ADDR", "127.0.0.1:" + redisPort);
                try (ManagedProcess p = ManagedProcess.start(binary, env)) {
                    int port = listeningPort(p.pid());
                    get("127.0.0.1", port, "/healthz");
                    long started = System.nanoTime();
                    RawHttp.Response refused = get("127.0.0.1", port, "/readyz");
                    long refusedMs = Duration.ofNanos(System.nanoTime() - started).toMillis();
                    assertThat(refused.status()).as(side(binary)).isEqualTo(503);
                    assertThat(refusedMs).as(side(binary) + " refused /readyz ms").isBetween(1400L, 3000L);
                    List<RedisPresenceIT.CountingProxy> late = new java.util.concurrent.CopyOnWriteArrayList<>();
                    Thread opener = Thread.ofVirtual().start(() -> {
                        try {
                            Thread.sleep(300);
                            late.add(new RedisPresenceIT.CountingProxy(upstream, redisPort));
                        } catch (Exception e) {
                            throw new IllegalStateException(e);
                        }
                    });
                    started = System.nanoTime();
                    RawHttp.Response ready = get("127.0.0.1", port, "/readyz");
                    long lateMs = Duration.ofNanos(System.nanoTime() - started).toMillis();
                    opener.join(5000);
                    assertThat(ready.status()).as(side(binary) + " late listener").isEqualTo(200);
                    evidence(side(binary) + " REDIS_ADDR refused /readyz=" + refused.status() + " " + refusedMs
                            + " ms; listener after 300 ms /readyz=" + ready.status() + " " + lateMs + " ms");
                    for (RedisPresenceIT.CountingProxy proxy : late) {
                        proxy.close();
                    }
                }
            }
        }
    }

    /** One RESP command to a TCP Redis; returns the raw reply. */
    static String resp(String address, String... args) throws IOException {
        String[] hp = address.split(":");
        try (Socket s = new Socket(hp[0], Integer.parseInt(hp[1]))) {
            StringBuilder sb = new StringBuilder("*" + args.length + "\r\n");
            for (String a : args) {
                sb.append('$').append(a.getBytes(StandardCharsets.UTF_8).length).append("\r\n").append(a).append("\r\n");
            }
            s.getOutputStream().write(sb.toString().getBytes(StandardCharsets.UTF_8));
            byte[] buf = new byte[256];
            int n = s.getInputStream().read(buf);
            return new String(buf, 0, Math.max(n, 0), StandardCharsets.UTF_8);
        }
    }

    /** Run-time UUIDs and timestamps blanked, so two processes' bodies compare. */
    static String normalized(String body) {
        return body.replaceAll("[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "<uuid>")
                .replaceAll("\"(created_at|updated_at)\":\"[^\"]*\"", "\"$1\":\"<ts>\"");
    }

    static String commandBody(String device, String leaseId, String key) {
        return "{\"device_id\":\"" + device + "\",\"lease_id\":\"" + leaseId + "\",\"idempotency_key\":\"" + key
                + "\",\"command_type\":\"PAUSE_TASK\",\"payload\":{},\"delivery_policy\":\"REQUIRE_ONLINE\","
                + "\"expires_at\":\"2030-01-01T00:00:00Z\"}";
    }

    static void registerDevice(int port, String device) throws IOException {
        RawHttp.Response r = RawHttp.post(port, "/v1/sessions", "{\"device\":{\"device_id\":\"" + device
                + "\",\"capabilities\":[\"PAUSE_TASK\"]},\"gateway_id\":\"g-u\"}",
                "X-FleetRelay-Internal-Token: dev-internal-only");
        assertThat(r.status()).as(r.text()).isEqualTo(201);
    }

    /**
     * AM14 c (D-29 is a match): REDIS_ADDR starting with "/" is a unix socket on both binaries (go-redis
     * options.go:469-475; RedisURI.Builder.socket over epoll). A test-owned forwarder at a /tmp path relays to the
     * integration Redis and records the commands. (1) Forwarder up: same /readyz, same REQUIRE_ONLINE outcomes for an
     * online and an offline device, same Redis command sequence. (2) Path absent: same statuses and bodies, latencies
     * recorded. (3) The listener appears after the dial-error circuit opened (PoolSize 10 via GOMAXPROCS=1 and
     * -XX:ActiveProcessorCount=1): both recover; recovery times recorded.
     */
    @Test
    void unixSocketRedisAddr() throws Exception {
        try (dev.fleetrelay.testsupport.RedisFixture redis = dev.fleetrelay.testsupport.RedisFixture.open()) {
            String[] hp = redis.address.split(":");
            java.net.InetSocketAddress upstream = new java.net.InetSocketAddress(hp[0], Integer.parseInt(hp[1]));
            resp(redis.address, "SET", "relay:presence:du-on", "{\"gateway_id\":\"g-u\",\"gateway_instance\":\"g-u:1\"}");
            resp(redis.address, "SET", "relay:gateway:g-u:alive", "g-u:1");
            resp(redis.address, "DEL", "relay:presence:du-off");
            Map<String, List<String>> outcomes = new HashMap<>();
            Map<String, List<String>> commands = new HashMap<>();
            for (Path binary : both()) {
                try (UnixRedisForwarder fwd = new UnixRedisForwarder(UnixRedisForwarder.freshPath(), upstream)) {
                    Map<String, String> env = env("127.0.0.1:0");
                    env.put("REDIS_ADDR", fwd.path.toString());
                    try (ManagedProcess p = ManagedProcess.start(binary, env)) {
                        int port = listeningPort(p.pid());
                        List<String> out = new ArrayList<>();
                        RawHttp.Response ready = get("127.0.0.1", port, "/readyz");
                        out.add(ready.status() + " " + ready.text());
                        for (String device : new String[] {"du-on", "du-off"}) {
                            registerDevice(port, device);
                            String leaseId = RawHttp.json("lease_id", RawHttp.post(port, "/v1/leases/acquire",
                                    "{\"device_id\":\"" + device + "\"}", "Authorization: Bearer dev-operator-token"));
                            RawHttp.Response cmd = RawHttp.post(port, "/v1/commands", commandBody(device, leaseId, "k-" + device),
                                    "Authorization: Bearer dev-operator-token");
                            out.add(cmd.status() + " " + normalized(cmd.text()));
                        }
                        outcomes.put(side(binary), out);
                        commands.put(side(binary), fwd.commandLines());
                        evidence(side(binary) + " unix REDIS_ADDR up: " + out.get(0).trim() + " | online " + out.get(1).substring(0, 3)
                                + " | offline " + out.get(2).trim() + " | redis " + fwd.commandLines() + " accepted=" + fwd.accepted.get());
                    }
                }
            }
            assertThat(outcomes.get("go").get(0)).isEqualTo("200 {\"status\":\"ok\"}\n");
            assertThat(outcomes.get("go").get(1)).startsWith("201 ");
            assertThat(outcomes.get("go").get(2)).isEqualTo("422 {\"error\":\"device is offline\"}\n");
            assertThat(outcomes.get("java")).isEqualTo(outcomes.get("go"));
            // go-redis v9.22 also sends CLIENT MAINT_NOTIFICATIONS in its default "auto" mode; Redis 8.2.9 answers
            // "ERR unknown subcommand" and go-redis ignores it. Every other command, in order, is the same; CLIENT
            // SETINFO names each library.
            List<String> go = commands.get("go");
            List<String> java = commands.get("java");
            assertThat(go).containsExactly("HELLO 3", "CLIENT maint_notifications on moving-endpoint-type external-ip",
                    "CLIENT setinfo LIB-NAME go-redis(,go1.26.8)", "CLIENT setinfo LIB-VER 9.22.0", "PING",
                    "GET relay:presence:du-on", "GET relay:gateway:g-u:alive", "GET relay:presence:du-off");
            assertThat(java).hasSize(7);
            assertThat(java.get(0)).isEqualTo("HELLO 3");
            assertThat(java.get(1)).isEqualTo("CLIENT SETINFO lib-name Lettuce");
            assertThat(java.get(2)).startsWith("CLIENT SETINFO lib-ver 6.8.2.RELEASE");
            assertThat(java.subList(3, 7)).isEqualTo(go.subList(4, 8));

            Map<String, List<String>> absent = new HashMap<>();
            for (Path binary : both()) {
                Path missing = UnixRedisForwarder.freshPath();
                Map<String, String> env = env("127.0.0.1:0");
                env.put("REDIS_ADDR", missing.toString());
                try (ManagedProcess p = ManagedProcess.start(binary, env)) {
                    int port = listeningPort(p.pid());
                    registerDevice(port, "du-x");
                    long t0 = System.nanoTime();
                    RawHttp.Response ready = get("127.0.0.1", port, "/readyz");
                    long t1 = System.nanoTime();
                    RawHttp.Response devices = RawHttp.get(port, "/v1/devices", "Authorization: Bearer dev-viewer-token");
                    long t2 = System.nanoTime();
                    // V4-NC-1: the same latency class as Go, 4 command attempts of 5 dials (Go 1653-1754 ms)
                    assertThat(Duration.ofNanos(t1 - t0).toMillis()).as(side(binary) + " absent /readyz ms")
                            .isGreaterThanOrEqualTo(1400L);
                    assertThat(Duration.ofNanos(t2 - t1).toMillis()).as(side(binary) + " absent /v1/devices ms")
                            .isGreaterThanOrEqualTo(1400L);
                    absent.put(side(binary), List.of(ready.status() + " " + ready.text(), devices.status() + " " + devices.text()));
                    evidence(side(binary) + " unix REDIS_ADDR absent: /readyz " + ready.status() + " "
                            + Duration.ofNanos(t1 - t0).toMillis() + " ms, /v1/devices " + devices.status() + " "
                            + Duration.ofNanos(t2 - t1).toMillis() + " ms");
                }
            }
            assertThat(absent.get("go")).containsExactly("503 {\"status\":\"unavailable\"}\n",
                    "503 {\"error\":\"dependency unavailable\"}\n");
            assertThat(absent.get("java")).isEqualTo(absent.get("go"));

            for (Path binary : both()) {
                Path later = UnixRedisForwarder.freshPath();
                Map<String, String> env = env("127.0.0.1:0");
                env.put("REDIS_ADDR", later.toString());
                env.put("GOMAXPROCS", "1");
                env.put("FLEETRELAY_JAVA_OPTS", "-XX:ActiveProcessorCount=1");
                try (ManagedProcess p = ManagedProcess.start(binary, env)) {
                    int port = listeningPort(p.pid());
                    List<Long> failing = new ArrayList<>();
                    boolean open = false;
                    for (int i = 0; i < 10 && !open; i++) {
                        long t0 = System.nanoTime();
                        assertThat(get("127.0.0.1", port, "/readyz").status()).isEqualTo(503);
                        long ms = Duration.ofNanos(System.nanoTime() - t0).toMillis();
                        failing.add(ms);
                        open = ms < 400;
                    }
                    assertThat(open).as(side(binary) + " circuit opened after " + failing).isTrue();
                    // V4-NC-1: the fast failure follows slow ones (dial retries), so it is the circuit, not no retries
                    assertThat(failing.get(0)).as(side(binary) + " first failure ms " + failing)
                            .isGreaterThanOrEqualTo(1400L);
                    try (UnixRedisForwarder fwd = new UnixRedisForwarder(later, upstream)) {
                        long t0 = System.nanoTime();
                        int status = 0;
                        while (status != 200 && Duration.ofNanos(System.nanoTime() - t0).toMillis() < 10_000) {
                            status = get("127.0.0.1", port, "/readyz").status();
                            if (status != 200) {
                                Thread.sleep(100);
                            }
                        }
                        long recovery = Duration.ofNanos(System.nanoTime() - t0).toMillis();
                        assertThat(status).as(side(binary) + " recovered").isEqualTo(200);
                        assertThat(recovery).as(side(binary) + " recovery ms").isLessThan(5000L);
                        evidence(side(binary) + " unix REDIS_ADDR circuit: failing /readyz ms " + failing
                                + "; listener up -> /readyz 200 after " + recovery + " ms");
                    }
                }
            }
        }
    }

    /** A synchronous, one-request-at-a-time HTTP/1.1 session owned by a single loader. */
    static final class LoadSession implements AutoCloseable {
        static final long LIMIT = Duration.ofSeconds(3).toNanos();
        static final long RETRY = Duration.ofMillis(100).toNanos();

        final java.util.concurrent.ScheduledThreadPoolExecutor timer;
        final LoadTrace trace;
        private final java.net.InetSocketAddress endpoint;
        private final byte[] request;
        private RawHttp.Conn connection;
        private Socket socket;
        private Exchange active;
        private boolean stopped;
        private long nextDial;
        // Only loopback lifecycle tests replace these observers.
        java.util.function.LongConsumer timerDue = token -> {};
        java.util.function.IntConsumer bodyProgress = count -> {};
        java.util.function.Consumer<Runnable> observeArm;
        int lastReason;
        private long ordinal;

        private static final class Exchange {
            final long number, deadline;
            boolean expired;
            java.util.concurrent.ScheduledFuture<?> alarm;
            Exchange(long number, long deadline) {
                this.number = number;
                this.deadline = deadline;
            }
        }

        LoadSession(int port, String header, LoadTrace trace, java.util.concurrent.ScheduledThreadPoolExecutor timer) {
            endpoint = new java.net.InetSocketAddress(InetAddress.getLoopbackAddress(), port);
            request = RawHttp.request("GET", "/v1/devices", (byte[]) null, header);
            this.timer = timer;
            this.trace = trace;
        }

        int get() throws InterruptedException {
            long pause = nextDial - System.nanoTime();
            if (pause > 0) {
                java.util.concurrent.TimeUnit.NANOSECONDS.sleep(pause);
            }
            long begin = System.nanoTime();
            Exchange exchange;
            Socket current;
            boolean fresh;
            synchronized (this) {
                if (stopped) {
                    throw new InterruptedException("load group closed");
                }
                fresh = socket == null;
                if (fresh) {
                    socket = new Socket();
                }
                current = socket;
                exchange = new Exchange(++ordinal, begin + LIMIT);
                active = exchange;
                if (observeArm != null) {
                    observeArm.accept(() -> expire(exchange));
                }
                exchange.alarm = timer.schedule(() -> expire(exchange), exchange.deadline - System.nanoTime(),
                        java.util.concurrent.TimeUnit.NANOSECONDS);
            }
            int status = -1;
            int reason;
            try {
                if (fresh) {
                    trace.dial = System.nanoTime();
                    current.connect(endpoint, remainingMs(exchange));
                    trace.connected = System.nanoTime();
                    connection = new RawHttp.Conn(current);
                }
                current.setSoTimeout(remainingMs(exchange));
                trace.write = System.nanoTime();
                connection.send(request);
                trace.written = System.nanoTime();
                RawHttp.Response response = connection.readLoadResponse(bodyProgress);
                trace.parsed = System.nanoTime();
                trace.wireStatus = response.status();
                status = trace.wireStatus;
                reason = response.persistent() ? LoadTrace.OK : LoadTrace.PEER_CLOSE;
            } catch (IOException e) {
                reason = e instanceof java.net.SocketTimeoutException ? LoadTrace.IDLE_TIMEOUT : LoadTrace.IO_ERROR;
            }
            synchronized (this) {
                long now = System.nanoTime();
                if (stopped) {
                    reason = LoadTrace.STOPPED;
                } else if (exchange.expired || now >= exchange.deadline) {
                    reason = LoadTrace.DEADLINE;
                }
                lastReason = reason;
                exchange.alarm.cancel(false);
                active = null;
                if (reason != LoadTrace.OK) {
                    retireSocket();
                    connection = null;
                }
                if (reason >= LoadTrace.IO_ERROR) {
                    status = -1;
                    nextDial = begin + RETRY;
                }
                // On shutdown before a first write there is no attempted exchange on a reused socket.
                if (trace.write != 0 || trace.dial != 0) {
                    trace.finish(now, status, reason);
                }
            }
            return status;
        }

        private static int remainingMs(Exchange exchange) throws java.net.SocketTimeoutException {
            long left = exchange.deadline - System.nanoTime();
            if (left <= 0) {
                throw new java.net.SocketTimeoutException("load deadline");
            }
            return (int) Math.ceilDiv(left, 1_000_000L);
        }

        private void expire(Exchange exchange) {
            timerDue.accept(exchange.number);
            synchronized (this) {
                if (active == exchange) {
                    exchange.expired = true;
                    retireSocket();
                }
            }
        }

        private void retireSocket() {
            if (socket != null) {
                try {
                    socket.close();
                } catch (IOException e) {
                    throw new java.io.UncheckedIOException(e);
                }
                socket = null;
            }
        }

        @Override
        public synchronized void close() {
            stopped = true;
            if (active != null) {
                active.alarm.cancel(false);
            }
            retireSocket();
        }
    }

    /** Owns sessions before worker startup, and releases their sockets before joining any worker. */
    static final class LoadGroup implements AutoCloseable {
        final java.util.concurrent.ScheduledThreadPoolExecutor timer = new java.util.concurrent.ScheduledThreadPoolExecutor(1,
                Thread.ofPlatform().daemon().name("load-deadline").factory());
        final List<LoadSession> sessions = new ArrayList<>();
        final List<Thread> workers = new ArrayList<>();
        final java.util.concurrent.ConcurrentLinkedQueue<Throwable> failures = new java.util.concurrent.ConcurrentLinkedQueue<>();
        final List<Integer> duringHole = new java.util.concurrent.CopyOnWriteArrayList<>();
        volatile boolean inHole;
        volatile boolean stopped;

        LoadGroup() {
            timer.setRemoveOnCancelPolicy(true);
        }

        void start(int port, String header, LoadTrace[] traces, java.util.function.IntConsumer launch) {
            for (int i = 0; i < traces.length; i++) {
                var session = new LoadSession(port, header, traces[i], timer);
                sessions.add(session);
                Thread worker = Thread.ofVirtual().name("http-load-" + i).unstarted(() -> {
                    try (session) {
                        while (!stopped) {
                            boolean during = inHole;
                            int status = session.get();
                            if (during && inHole) {
                                duringHole.add(status);
                            }
                        }
                    } catch (InterruptedException e) {
                        if (!stopped) {
                            failures.add(e);
                        }
                        Thread.currentThread().interrupt();
                    } catch (Throwable t) {
                        failures.add(t);
                    }
                });
                workers.add(worker);
                launch.accept(i);
                worker.start();
            }
        }

        @Override
        public void close() {
            if (stopped) {
                return;
            }
            stopped = true;
            long until = System.nanoTime() + Duration.ofSeconds(5).toNanos();
            try {
                sessions.forEach(LoadSession::close);
            } finally {
                workers.forEach(Thread::interrupt);
                timer.shutdownNow();
                joinOwned(workers, until);
                boolean interrupted = Thread.interrupted();
                try {
                    while (!timer.isTerminated() && System.nanoTime() < until) {
                        try {
                            timer.awaitTermination(Math.max(0, until - System.nanoTime()),
                                    java.util.concurrent.TimeUnit.NANOSECONDS);
                        } catch (InterruptedException e) {
                            interrupted = true;
                        }
                    }
                    assertThat(timer.isTerminated()).as("deadline executor stopped").isTrue();
                } finally {
                    if (interrupted) {
                        Thread.currentThread().interrupt();
                    }
                }
            }
            if (!failures.isEmpty()) {
                AssertionError e = new AssertionError("HTTP load worker failed", failures.remove());
                failures.forEach(e::addSuppressed);
                throw e;
            }
        }
    }

    private static void joinOwned(List<Thread> threads, long until) {
        boolean interrupted = Thread.interrupted();
        try {
            for (Thread thread : threads) {
                while (thread.isAlive() && System.nanoTime() < until) {
                    try {
                        thread.join(Duration.ofNanos(Math.max(0, until - System.nanoTime())));
                    } catch (InterruptedException e) {
                        interrupted = true;
                    }
                }
            }
            assertThat(threads.stream().filter(Thread::isAlive).map(Thread::getName).toList())
                    .as("threads alive after fixture cleanup").isEmpty();
        } finally {
            if (interrupted) {
                Thread.currentThread().interrupt();
            }
        }
    }

    private static ServerSocket loopback() throws IOException {
        return new ServerSocket(0, 8, InetAddress.getLoopbackAddress());
    }

    private static void requestHead(Socket socket) throws IOException {
        socket.setSoTimeout(10_000);
        var in = new java.io.BufferedReader(new java.io.InputStreamReader(socket.getInputStream(),
                StandardCharsets.ISO_8859_1));
        String first = in.readLine();
        assertThat(first).isEqualTo("GET /v1/devices HTTP/1.1");
        for (String header = in.readLine(); !"".equals(header); header = in.readLine()) {
            if (header == null) {
                throw new IOException("request ended before header terminator");
            }
        }
    }

    private static void sendText(Socket socket, String text) throws IOException {
        socket.getOutputStream().write(text.getBytes(StandardCharsets.US_ASCII));
        socket.getOutputStream().flush();
    }

    private static void await(java.util.concurrent.CountDownLatch latch) {
        try {
            assertThat(latch.await(9, java.util.concurrent.TimeUnit.SECONDS)).as("loopback event").isTrue();
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new AssertionError("interrupted waiting for loopback peer", e);
        }
    }

    private static final String LENGTH_OK = "HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok";

    @Test
    void loaderReusesCompleteResponsesAndRetiresEveryCloseToken() throws Exception {
        try (var server = loopback(); var group = new LoadGroup();
                var session = new LoadSession(server.getLocalPort(), "X-Test: reuse", new LoadTrace(), group.timer);
                var executor = java.util.concurrent.Executors.newVirtualThreadPerTaskExecutor()) {
            server.setSoTimeout(6000);
            var peer = executor.submit(() -> {
                try (Socket first = server.accept()) {
                    requestHead(first);
                    sendText(first, "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nok\r\n0\r\nX-End: 1\r\n\r\n");
                    requestHead(first);
                    sendText(first, "HTTP/1.1 200 OK\r\nConnection: keep-alive\r\nConnection: other, Close\r\n"
                            + "Content-Length: 1\r\n\r\ny");
                    assertThat(first.getInputStream().read()).as("peer close honored").isEqualTo(-1);
                }
                try (Socket second = server.accept()) {
                    requestHead(second);
                    sendText(second, LENGTH_OK);
                }
                return null;
            });
            assertThat(session.get()).isEqualTo(200);
            assertThat(session.get()).isEqualTo(200);
            assertThat(session.get()).isEqualTo(200);
            peer.get(7, java.util.concurrent.TimeUnit.SECONDS);
        }
    }

    @Test
    void previousDeadlineCannotCloseTheNextExchange() throws Exception {
        try (var server = loopback(); var group = new LoadGroup();
                var session = new LoadSession(server.getLocalPort(), "X-Test: stale", new LoadTrace(), group.timer);
                var executor = java.util.concurrent.Executors.newVirtualThreadPerTaskExecutor()) {
            server.setSoTimeout(6000);
            var old = new java.util.concurrent.atomic.AtomicReference<Runnable>();
            session.observeArm = action -> old.compareAndSet(null, action);
            var peer = executor.submit(() -> {
                try (Socket shared = server.accept()) {
                    requestHead(shared);
                    sendText(shared, LENGTH_OK);
                    requestHead(shared);
                    old.get().run();
                    sendText(shared, LENGTH_OK);
                }
                return null;
            });
            assertThat(session.get()).isEqualTo(200);
            assertThat(session.get()).as("next request survived the first timer").isEqualTo(200);
            peer.get(6, java.util.concurrent.TimeUnit.SECONDS);
        }
    }

    @Test
    void loadDeadlineClosesAProgressingResponseAndRedials() throws Exception {
        deadlineCase(false);
    }

    @Test
    void completionRetiresAnExpiredExchangeWhileItsTimerIsHeld() throws Exception {
        deadlineCase(true);
    }

    private static void deadlineCase(boolean holdCallback) throws Exception {
        var latchDue = new java.util.concurrent.CountDownLatch(1);
        var release = new java.util.concurrent.CountDownLatch(1);
        var closed = new java.util.concurrent.CountDownLatch(1);
        var completed = new java.util.concurrent.CountDownLatch(1);
        // `closed` follows EOF, which can arrive before the write loop records its last send.
        var writeLoopEnded = new java.util.concurrent.CountDownLatch(1);
        var bytes = new java.util.concurrent.atomic.AtomicInteger();
        var dueAt = new java.util.concurrent.atomic.AtomicLong();
        var lastByte = new java.util.concurrent.atomic.AtomicLong();
        var sent = new java.util.concurrent.CopyOnWriteArrayList<Long>();
        var firstEof = new java.util.concurrent.atomic.AtomicLong();
        try (var server = loopback(); var group = new LoadGroup();
                var session = new LoadSession(server.getLocalPort(), "X-Test: deadline", new LoadTrace(), group.timer);
                var executor = java.util.concurrent.Executors.newVirtualThreadPerTaskExecutor()) {
            server.setSoTimeout(9000);
            session.bodyProgress = bytes::addAndGet;
            if (holdCallback) {
                session.timerDue = n -> {
                    if (n == 1) {
                        dueAt.set(System.nanoTime());
                        latchDue.countDown();
                        await(release);
                        completed.countDown();
                    }
                };
            }
            var peer = executor.submit(() -> {
                try (Socket first = server.accept()) {
                    requestHead(first);
                    var closure = executor.submit(() -> {
                        try {
                            assertThat(first.getInputStream().read()).isEqualTo(-1);
                        } catch (java.net.SocketException reset) {
                            // The client may reset after a concurrent write.
                        }
                        firstEof.set(System.nanoTime());
                        closed.countDown();
                        return null;
                    });
                    int length = holdCallback ? 7 : 12;
                    sendText(first, "HTTP/1.1 200 OK\r\nContent-Length: " + length + "\r\n\r\n");
                    try {
                        for (int i = 0; i < length; i++) {
                            if (closed.getCount() == 0) {
                                break;
                            }
                            if (holdCallback && i == length - 1) {
                                await(latchDue);
                            }
                            try {
                                sendText(first, "a");
                                sent.add(System.nanoTime());
                                if (i == length-1) {
                                    lastByte.set(sent.getLast());
                                }
                            } catch (java.net.SocketException reset) {
                                break;
                            }
                            if (i < length-1) {
                                Thread.sleep(500);
                            }
                        }
                    } finally {
                        writeLoopEnded.countDown();
                    }
                    closure.get(8, java.util.concurrent.TimeUnit.SECONDS);
                }
                try (Socket second = server.accept()) {
                    requestHead(second);
                    sendText(second, LENGTH_OK);
                }
                return null;
            });
            try {
                long begin = System.nanoTime();
                int result = session.get();
                long end = System.nanoTime();
                int received = bytes.get();
                System.out.printf("load deadline held=%b begin=%d due=%d finalWrite=%d decision=%d status=%d received=%d sends=%s%n",
                        holdCallback, begin, dueAt.get(), lastByte.get(), end, result, received, sent);
                assertThat(result).as("absolute deadline status").isEqualTo(-1);
                assertThat(session.lastReason).as("deadline outcome").isEqualTo(LoadTrace.DEADLINE);
                assertThat(end - begin).isBetween(LoadSession.LIMIT, Duration.ofSeconds(4).toNanos());
                assertThat(received).isGreaterThanOrEqualTo(4);
                assertThat(writeLoopEnded.await(2, java.util.concurrent.TimeUnit.SECONDS))
                        .as("peer write loop").isTrue();
                for (int i = 1; i < sent.size(); i++) {
                    assertThat(sent.get(i) - sent.get(i-1)).isLessThan(LoadSession.LIMIT);
                }
                await(closed);
                if (holdCallback) {
                    assertThat(received).as("complete late body").isEqualTo(7);
                    assertThat(dueAt.get()).isGreaterThanOrEqualTo(begin+LoadSession.LIMIT);
                    assertThat(lastByte.get()).isGreaterThanOrEqualTo(dueAt.get());
                } else {
                    assertThat(received).isLessThan(12);
                }
                System.out.println("load peer closed at " + firstEof.get());
                release.countDown();
                if (holdCallback) {
                    await(completed);
                }
                assertThat(session.get()).as("fresh connection").isEqualTo(200);
                peer.get(9, java.util.concurrent.TimeUnit.SECONDS);
            } finally {
                release.countDown();
                session.close();
                server.close();
            }
        }
    }

    @Test
    void rapidFailedRedialsArePaced() throws Exception {
        try (var listener = loopback(); var group = new LoadGroup();
                var session = new LoadSession(listener.getLocalPort(), "X-Test: pace", new LoadTrace(), group.timer)) {
            listener.close();
            long begin = System.nanoTime();
            for (int i = 0; i < 4; i++) {
                assertThat(session.get()).isEqualTo(-1);
            }
            assertThat(System.nanoTime()-begin).isGreaterThanOrEqualTo(3 * LoadSession.RETRY);
        }
    }

    @Test
    void interruptedOrFailingOwnerReapsAWorkerWaitingForAReply() throws Exception {
        for (boolean interrupt : List.of(false, true)) {
            try (var server = loopback(); var executor = java.util.concurrent.Executors.newVirtualThreadPerTaskExecutor()) {
                server.setSoTimeout(6000);
                var request = new java.util.concurrent.CountDownLatch(1);
                var parked = new java.util.concurrent.CountDownLatch(1);
                var owner = new java.util.concurrent.atomic.AtomicReference<Thread>();
                var peer = executor.submit(() -> {
                    try (Socket socket = server.accept()) {
                        requestHead(socket);
                        request.countDown();
                        assertThat(socket.getInputStream().read()).as("socket released by load owner").isEqualTo(-1);
                    }
                    return null;
                });
                var group = new LoadGroup();
                var result = executor.submit(() -> {
                    owner.set(Thread.currentThread());
                    try (group) {
                        group.start(server.getLocalPort(), "X-Test: cleanup", new LoadTrace[] {new LoadTrace()}, i -> {});
                        await(request);
                        if (interrupt) {
                            parked.countDown();
                            Thread.sleep(7000);
                        }
                        throw new IOException("injected owner failure");
                    }
                });
                if (interrupt) {
                    await(parked);
                    owner.get().interrupt();
                }
                try {
                    result.get(6, java.util.concurrent.TimeUnit.SECONDS);
                    throw new AssertionError("owner returned normally");
                } catch (java.util.concurrent.ExecutionException e) {
                    if (interrupt) {
                        assertThat(e.getCause()).isInstanceOf(InterruptedException.class);
                    } else {
                        assertThat(e.getCause()).isInstanceOf(IOException.class).hasMessage("injected owner failure");
                    }
                }
                peer.get(6, java.util.concurrent.TimeUnit.SECONDS);
                assertThat(group.workers).noneMatch(Thread::isAlive);
                assertThat(group.timer.isTerminated()).isTrue();
            }
        }
    }

    /** One side of a half-open run. */
    record HalfOpenSide(String side, List<Integer> duringHole, DirectProbe beforeHeal, int readyzDuringHole, long recoveredMs,
            boolean loadEnded) {}

    /**
     * AM16 c: a half-open PostgreSQL path, on both binaries at once. Durable mode, pool_max_conns=4, each binary
     * behind its own HalfOpenProxy; {@code loaders} loops per side send GET /v1/devices with a 3 s client timeout.
     * After 2 s the proxy black-holes the existing connections and holds new ones silent; after {@code holeMs} it
     * heals (old connections stay dead). Optionally one /readyz runs at the start of the hole. Then GET /v1/devices
     * and /readyz are polled until both answer 200, at most {@code windowMs} after the heal.
     */
    static Map<String, HalfOpenSide> halfOpen(String name, long boundMs, int loaders, long holeMs,
            boolean readyzDuringHole, long windowMs) throws Exception {
        Map<String, HalfOpenSide> out = new java.util.concurrent.ConcurrentHashMap<>();
        try (PostgresFixture db = PostgresFixture.open();
                dev.fleetrelay.testsupport.RedisFixture redis = dev.fleetrelay.testsupport.RedisFixture.open()) {
            java.util.regex.Matcher m = java.util.regex.Pattern.compile("@([^/@:]+):(\\d+)/").matcher(db.dsn);
            assertThat(m.find()).as(db.dsn).isTrue();
            java.net.InetSocketAddress upstream = new java.net.InetSocketAddress(m.group(1), Integer.parseInt(m.group(2)));
            List<Thread> sides = new ArrayList<>();
            List<Throwable> failures = new java.util.concurrent.CopyOnWriteArrayList<>();
            try {
                for (Path binary : both()) {
                    Thread sideThread = Thread.ofVirtual().unstarted(() -> {
                        try {
                            out.put(side(binary), halfOpenSide(binary, db.dsn, m, upstream, redis.address, boundMs, loaders,
                                    holeMs, readyzDuringHole, windowMs));
                        } catch (Throwable t) {
                            failures.add(t);
                        }
                    });
                    sides.add(sideThread);
                    sideThread.start();
                }
                for (Thread t : sides) {
                    t.join();
                }
            } finally {
                sides.forEach(Thread::interrupt);
                joinOwned(sides, System.nanoTime() + Duration.ofSeconds(15).toNanos());
            }
            assertThat(failures).isEmpty();
        }
        for (HalfOpenSide h : out.values()) {
            evidence(h.side() + " half-open " + name + " (store bound " + boundMs + " ms, " + loaders + " loaders, hole "
                    + holeMs + " ms" + (readyzDuringHole ? ", /readyz during the hole " + h.readyzDuringHole() : "")
                    + "): during the hole " + h.duringHole().size() + " load replies, " + h.duringHole().stream()
                    .filter(st -> st != 200).count() + " not 200; just before the heal " + h.beforeHeal().status
                    + "; devices 200 and readyz 200 " + (h.recoveredMs() < 0 ? "never" : h.recoveredMs() + " ms after heal"));
        }
        return out;
    }

    private static HalfOpenSide halfOpenSide(Path binary, String baseDsn, java.util.regex.Matcher m,
            java.net.InetSocketAddress upstream, String redisAddress, long boundMs, int loaders, long holeMs,
            boolean readyzDuringHole, long windowMs) throws Exception {
        LoadRun run;
        HalfOpenSide result;
        try (HalfOpenProxy proxy = new HalfOpenProxy(upstream)) {
            String dsn = baseDsn.substring(0, m.start()) + "@127.0.0.1:" + proxy.port() + "/" + baseDsn.substring(m.end());
            dsn += (dsn.contains("?") ? "&" : "?") + "pool_max_conns=4";
            Map<String, String> env = env("127.0.0.1:0");
            env.put("DATABASE_URL", dsn);
            env.put("REDIS_ADDR", redisAddress);
            env.put("FLEETRELAY_JAVA_OPTS", "-D" + ControlRouter.STORE_BOUND_PROPERTY + "=" + boundMs);
            try (ManagedProcess p = ManagedProcess.start(binary, env)) {
                int port = listeningPort(p.pid());
                String view = "Authorization: Bearer dev-viewer-token";
                run = new LoadRun(side(binary), holeMs, loaders, boundMs, windowMs, port, p);
                try (run;
                        LoadGroup load = new LoadGroup()) {
                    assertThat(run.probe("baseline", port, "/v1/devices", view, 10_000).status)
                            .as(side(binary) + " baseline").isEqualTo(200);
                    load.start(port, view, run.workers, i -> run.mark("launch-" + i));
                    run.mark("warm");
                    Thread.sleep(2000);
                    run.mark("blackhole");
                    proxy.blackhole();
                    long holeStart = run.mark("hole");
                    load.inHole = true;
                    int[] readyz = {0};
                    Thread probe = null;
                    DirectProbe beforeHeal;
                    long healed;
                    try {
                        if (readyzDuringHole) {
                            probe = Thread.ofVirtual().name("half-open-readyz").start(
                                    () -> readyz[0] = run.probe("in-hole", port, "/readyz", null, 10_000).status);
                        }
                        sleepUntil(holeStart, holeMs - 3200);
                        beforeHeal = run.probe("before-heal", port, "/v1/devices", view, 3000);
                        sleepUntil(holeStart, holeMs);
                        load.inHole = false;
                        run.mark("heal-call");
                        proxy.heal();
                        healed = run.mark("healed");
                        load.close();
                        run.mark("joined");
                        if (probe != null) {
                            assertThat(probe.join(Duration.ofSeconds(15))).as("readiness probe completed").isTrue();
                        }
                    } finally {
                        if (probe != null) {
                            probe.interrupt();
                            joinOwned(List.of(probe), System.nanoTime() + Duration.ofSeconds(5).toNanos());
                        }
                    }
                    int polls = 0;
                    long first = -1;
                    while (Duration.ofNanos(System.nanoTime() - healed).toMillis() < windowMs) {
                        String poll = "recovery-" + ++polls;
                        run.mark(poll);
                        int devices = run.probe(poll, port, "/v1/devices", view, 40_000).status;
                        int ready = run.probe(poll, port, "/readyz", null, 10_000).status;
                        if (devices == 200 && ready == 200) {
                            first = Duration.ofNanos(System.nanoTime() - healed).toMillis();
                            break;
                        }
                        Thread.sleep(500);
                    }
                    run.mark("polls-end-" + polls);
                    result = new HalfOpenSide(side(binary), List.copyOf(load.duringHole), beforeHeal, readyz[0], first, true);
                }
            }
        }
        run.recordCleanup();
        return result;
    }

    static void sleepUntil(long startNanos, long offsetMs) throws InterruptedException {
        long left = offsetMs - Duration.ofNanos(System.nanoTime() - startNanos).toMillis();
        if (left > 0) {
            Thread.sleep(left);
        }
    }

    static long storeBoundForIt() {
        return Long.parseLong(System.getenv().getOrDefault("FLEETRELAY_P2_3_STORE_BOUND_MS", "10000"));
    }

    /** The fault took effect on both sides and the load threads ended (R7-5). */
    static void assertFaultInjected(Map<String, HalfOpenSide> sides) {
        assertThat(sides).containsOnlyKeys("go", "java");
        for (HalfOpenSide h : sides.values()) {
            assertThat(h.duringHole()).as(h.side() + " load replies during the hole").isNotEmpty();
            assertThat(h.duringHole()).as(h.side() + " requests failed or timed out during the hole")
                    .anyMatch(st -> st != 200);
            DirectProbe fault = h.beforeHeal();
            assertThat(fault.witnessedStoreFault())
                    .as("%s pre-heal devices probe: %s, timeout %d ms, %s, status %d",
                            h.side(), fault.request, fault.readTimeout, fault.outcome, fault.status)
                    .isTrue();
            assertThat(h.loadEnded()).as(h.side() + " load threads ended").isTrue();
        }
    }

    /**
     * AM16 c: with 16 loaders, an 8 s hole and Java's 35 s store bound lowered to 10 s, both binaries answer GET
     * /v1/devices 200 and /readyz 200 within the bound plus 15 s after the heal. FLEETRELAY_P2_3_STORE_BOUND_MS=0 is
     * the saved negative control (Java never recovers).
     */
    @Test
    void halfOpenPostgresRecovers() throws Exception {
        long boundMs = storeBoundForIt();
        long deadlineMs = (boundMs > 0 ? boundMs : 10_000) + 15_000;
        Map<String, HalfOpenSide> sides = halfOpen("8 s hole", boundMs, 16, 8000, false, deadlineMs + 30_000);
        assertFaultInjected(sides);
        for (HalfOpenSide h : sides.values()) {
            assertThat(h.recoveredMs()).as(h.side() + " recovered after heal (ms)").isBetween(0L, deadlineMs);
        }
    }

    /**
     * V7-C6-S7-1 (i): a hole longer than the bound. The bound evicts the stuck connections during the hole and Hikari
     * opens replacements into it; pgjdbc's loginTimeout (control-api's driverconfig.properties) ends those, so the
     * pool refills once the path heals. Go recovers too, sometimes only after one to two minutes (93.9 s after the
     * heal of a 45 s hole in one run, 120 s in another).
     */
    @Test
    void halfOpenHoleLongerThanTheBound() throws Exception {
        long boundMs = storeBoundForIt();
        Map<String, HalfOpenSide> sides = halfOpen("hole longer than the bound", boundMs, 16,
                Math.max(boundMs, 10_000) + 8000, false, 240_000);
        assertFaultInjected(sides);
        // Java: within the bound plus the 10 s loginTimeout plus 15 s (it measures about 4 s).
        assertThat(sides.get("java").recoveredMs()).as("java recovered after heal (ms)")
                .isBetween(0L, boundMs + 10_000L + 15_000L);
        // Go only: pgxpool bounds a background connect at 2 min (no connect_timeout), so Go's recovery is 7 ms in
        // one run and 120006 ms in the next.
        assertThat(sides.get("go").recoveredMs()).as("go recovered after heal (ms)").isBetween(0L, 240_000L);
    }

    /**
     * V7-C6-S7-1 (ii): AM16's 8 s hole under light load (2 loaders) with one /readyz during the hole. AM3's readiness
     * worker is interrupted at 5 s and evicts its connection, and Hikari's replacement goes into the hole; the
     * loginTimeout ends it. Both binaries recover after the heal.
     */
    @Test
    void halfOpenReadyzDuringTheHole() throws Exception {
        long boundMs = storeBoundForIt();
        Map<String, HalfOpenSide> sides = halfOpen("readyz during the hole", boundMs, 2, 8000, true, 150_000);
        assertFaultInjected(sides);
        assertThat(sides.get("java").readyzDuringHole()).as("java /readyz during the hole").isEqualTo(503);
        // Java: within the bound plus the 10 s loginTimeout plus 15 s (it measures about 2 s). This case targets the
        // login path, so it also passes with the store bound off; the driverconfig negative control covers it.
        assertThat(sides.get("java").recoveredMs()).as("java recovered after heal (ms)")
                .isBetween(0L, boundMs + 10_000L + 15_000L);
        // Go only: pgxpool's 2 min background-connect bound leaves room for its slow mode (about 10 s measured).
        assertThat(sides.get("go").recoveredMs()).as("go recovered after heal (ms)").isBetween(0L, 150_000L);
    }
}

/** Direct one-shot GET. All transport clocks are taken on the thread issuing this request. */
final class DirectProbe {
    private static final byte[] VIEWER_QUERY = RawHttp.request("GET", "/v1/devices", (byte[]) null,
            "Authorization: Bearer " + new String(RawHttp.DEV_TOKENS.viewer(), StandardCharsets.UTF_8));
    private static final byte[] READINESS = RawHttp.request("GET", "/readyz", (byte[]) null);
    private static final String STORE_ERROR = digest("{\"error\":\"internal error\"}\n".getBytes(StandardCharsets.UTF_8));

    long dial, connected, write, written, read, completed;
    int peerPort, readTimeout, sentBytes, status = -1;
    final RawHttp.ProbeRead response = new RawHttp.ProbeRead();
    String request = "other", outcome = "io-error", bodyDigest = "-";

    void get(int port, String path, String header, int timeoutMs) {
        var endpoint = new java.net.InetSocketAddress(InetAddress.getLoopbackAddress(), port);
        byte[] bytes = header == null ? RawHttp.request("GET", path, (byte[]) null)
                : RawHttp.request("GET", path, (byte[]) null, header);
        try (var channel = java.nio.channels.SocketChannel.open()) {
            Socket socket = channel.socket();
            dial = System.nanoTime();
            socket.connect(endpoint);
            connected = System.nanoTime();
            peerPort = socket.getPort();
            RawHttp.Conn conn = new RawHttp.Conn(socket);
            socket.setSoTimeout(timeoutMs); // Conn installed its default; read back the effective value below.
            send(channel, java.nio.ByteBuffer.wrap(bytes));
            readTimeout = socket.getSoTimeout();
            read = System.nanoTime();
            RawHttp.Response reply;
            try {
                reply = conn.readProbe(response);
            } catch (java.net.SocketTimeoutException e) {
                completed = System.nanoTime();
                outcome = response.phase.equals("waiting") ? "read-timeout" : "incomplete-timeout";
                return;
            }
            completed = System.nanoTime();
            status = reply.status();
            bodyDigest = digest(reply.body());
            outcome = "response";
        } catch (IOException | RuntimeException e) {
            completed = System.nanoTime();
            status = -1;
            outcome = "io-error";
            bodyDigest = "-";
        }
    }

    private void send(java.nio.channels.SocketChannel channel, java.nio.ByteBuffer data) throws IOException {
        // SocketChannel advances this buffer by the number of bytes actually written.
        var sent = data.asReadOnlyBuffer();
        write = System.nanoTime();
        while (data.hasRemaining()) {
            int position = data.position();
            int n = channel.write(data);
            if (n <= 0 || data.position() - position != n) {
                throw new IOException("incomplete probe write");
            }
            sentBytes += n;
        }
        written = System.nanoTime();
        sent.limit(sent.position() + sentBytes);
        if (sent.equals(java.nio.ByteBuffer.wrap(VIEWER_QUERY))) {
            request = "viewer-devices";
        } else if (sent.equals(java.nio.ByteBuffer.wrap(READINESS))) {
            request = "readyz";
        }
    }

    private static String digest(byte[] body) {
        try {
            return java.util.HexFormat.of().formatHex(java.security.MessageDigest.getInstance("SHA-256").digest(body));
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new AssertionError(e);
        }
    }

    boolean witnessedStoreFault() {
        return request.equals("viewer-devices") && sentBytes == VIEWER_QUERY.length
                && readTimeout == 3000 && written > 0 && read >= written
                && ((outcome.equals("read-timeout") && response.phase.equals("waiting") && response.finalStatus == -1
                        && completed - read >= Duration.ofMillis(2999).toNanos())
                || (status == 500 && response.finalStatus == 500 && response.phase.equals("complete")
                        && outcome.equals("response") && bodyDigest.equals(STORE_ERROR)));
    }

    String fields() {
        return dial + "\t" + connected + "\t" + peerPort + "\t" + write + "\t" + written + "\t" + request + "\t"
                + readTimeout + "\t" + read + "\t" + completed + "\t" + outcome + "\t" + bodyDigest
                + "\t" + sentBytes + "\t" + response.phase + "\t" + response.finalStatus;
    }
}

/** Each worker records on its own thread. Disk I/O starts after all workers have joined. */
final class LoadTrace {
    static final int OK = 0, PEER_CLOSE = 1, IO_ERROR = 2, DEADLINE = 3, STOPPED = 4, IDLE_TIMEOUT = 5;
    private static final int WIDTH = 9, ROWS = 1024;
    private final List<long[]> chunks = new ArrayList<>();
    long dial, connected, write, written, parsed;
    int wireStatus;
    private int size;

    void finish(long end, int result, int reason) {
        int row = size % ROWS;
        if (row == 0) {
            chunks.add(new long[WIDTH * ROWS]);
        }
        long[] chunk = chunks.getLast();
        int offset = row * WIDTH;
        chunk[offset] = dial;
        chunk[offset + 1] = connected;
        chunk[offset + 2] = write;
        chunk[offset + 3] = written;
        chunk[offset + 4] = parsed;
        chunk[offset + 5] = end;
        chunk[offset + 6] = wireStatus;
        chunk[offset + 7] = result;
        chunk[offset + 8] = reason;
        size++;
        dial = connected = write = written = parsed = wireStatus = 0;
    }

    void save(java.io.BufferedWriter out, int worker) throws IOException {
        for (int i = 0; i < size; i++) {
            out.write(worker + "\t" + i);
            long[] chunk = chunks.get(i / ROWS);
            int offset = (i % ROWS) * WIDTH;
            for (int j = 0; j < WIDTH; j++) {
                out.write("\t" + chunk[offset + j]);
            }
            out.newLine();
        }
    }
}

/** The service, direct probes and load workers use the Linux monotonic clock also sampled by ss. */
final class LoadRun implements AutoCloseable {
    final Path directory;
    final LoadTrace[] workers;
    final List<String> markers = new ArrayList<>();
    final List<String> probes = new ArrayList<>();
    private final ManagedProcess process;

    LoadRun(String side, long holeMs, int count, long boundMs, long windowMs, int port, ManagedProcess process)
            throws IOException {
        this.process = process;
        directory = Path.of(System.getenv().getOrDefault("FLEETRELAY_LOAD_TRACE", "target/half-open"))
                .resolve(side + "-" + count + "-" + holeMs);
        Files.createDirectories(directory);
        workers = new LoadTrace[count];
        for (int i = 0; i < count; i++) {
            workers[i] = new LoadTrace();
        }
        Files.writeString(directory.resolve("endpoint.tmp"), "side\tpid\tport\tworkers\tholeMs\tboundMs\twindowMs\topened\n"
                + side + "\t" + process.pid() + "\t" + port + "\t" + count + "\t" + holeMs + "\t" + boundMs
                + "\t" + windowMs + "\t" + System.nanoTime() + "\n");
        Files.move(directory.resolve("endpoint.tmp"), directory.resolve("endpoint.tsv"),
                java.nio.file.StandardCopyOption.ATOMIC_MOVE, java.nio.file.StandardCopyOption.REPLACE_EXISTING);
    }

    /** Called only after the service has been reaped and the proxy has closed successfully. */
    void recordCleanup() throws IOException, java.security.NoSuchAlgorithmException {
        Files.writeString(directory.resolve("markers.tsv"), "cleanup-complete\t" + System.nanoTime() + "\n",
                StandardOpenOption.APPEND);
        var digest = java.security.MessageDigest.getInstance("SHA-256");
        List<String> manifest = new ArrayList<>();
        for (String file : List.of("endpoint.tsv", "markers.tsv", "probes.tsv", "workers.tsv")) {
            try (var stream = new java.security.DigestInputStream(Files.newInputStream(directory.resolve(file)), digest)) {
                stream.transferTo(OutputStream.nullOutputStream());
            }
            manifest.add(java.util.HexFormat.of().formatHex(digest.digest()) + "  " + file);
        }
        Files.write(directory.resolve("trace.sha256"), manifest);
    }

    long mark(String name) {
        long now = System.nanoTime();
        markers.add(name + "\t" + now);
        return now;
    }

    DirectProbe probe(String role, int port, String path, String header, int timeoutMs) {
        boolean alive = process.alive();
        long begin = System.nanoTime();
        DirectProbe direct = new DirectProbe();
        direct.get(port, path, header, timeoutMs);
        long end = System.nanoTime();
        synchronized (probes) {
            probes.add(role + "\t" + path + "\t" + begin + "\t" + end + "\t" + direct.status + "\t" + alive
                    + "\t" + process.alive() + "\t" + direct.fields());
        }
        return direct;
    }

    @Override
    public void close() throws IOException {
        mark(process.alive() ? "teardown-alive" : "teardown-exited");
        Files.write(directory.resolve("markers.tsv"), markers);
        synchronized (probes) {
            Files.write(directory.resolve("probes.tsv"), probes);
        }
        try (var out = Files.newBufferedWriter(directory.resolve("workers.tsv"))) {
            out.write("worker\tordinal\tdial\tconnected\twrite\twritten\tparsed\tend\twireStatus\tresult\treason\n");
            for (int i = 0; i < workers.length; i++) {
                workers[i].save(out, i);
            }
        }
        Files.copy(process.logFile(), directory.resolve("process.log"), java.nio.file.StandardCopyOption.REPLACE_EXISTING);
    }
}
