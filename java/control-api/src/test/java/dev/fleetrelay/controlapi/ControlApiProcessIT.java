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
        Files.writeString(javaLauncher, "#!/bin/sh\nexec \"" + java + "\" ${FLEETRELAY_JAVA_OPTS-} -jar \"" + jar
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
     * D-22 (AM13 c): DATABASE_URL forms pgx accepts and the frozen PgUrl does not. Without REDIS_ADDR, Go opens the
     * database and then exits 1 with the REDIS_ADDR message; Java exits 1 with "postgres unavailable" and the reason.
     */
    @Test
    void databaseUrlFormsPgxAcceptsAndPgUrlRejects() throws Exception {
        try (PostgresFixture db = PostgresFixture.open()) {
            java.net.URI uri = java.net.URI.create(db.dsn);
            String[] userInfo = uri.getUserInfo().split(":", 2);
            String dbName = uri.getPath().substring(1);
            String keyword = "host=" + uri.getHost() + " port=" + uri.getPort() + " user=" + userInfo[0] + " password="
                    + userInfo[1] + " dbname=" + dbName + " sslmode=disable";
            String noPassword = "postgres://" + userInfo[0] + "@" + uri.getHost() + ":" + uri.getPort() + "/" + dbName
                    + "?sslmode=disable";
            Object[][] forms = {{keyword, null, "unsupported database URL"}, {noPassword, userInfo[1], "password"}};
            for (Object[] form : forms) {
                for (Path binary : both()) {
                    Map<String, String> env = env("127.0.0.1:0");
                    env.put("DATABASE_URL", (String) form[0]);
                    if (form[1] != null) {
                        env.put("PGPASSWORD", (String) form[1]);
                    }
                    try (ManagedProcess p = ManagedProcess.start(binary, env)) {
                        assertThat(awaitExit(p)).as(side(binary)).isEqualTo(1);
                        String log = log(p);
                        evidence("D-22 " + side(binary) + " " + (form[1] == null ? "keyword/value DSN" : "PGPASSWORD")
                                + " exit=" + p.exitCode() + " log=" + log.replace('\n', ' '));
                        if (binary.equals(goBinary)) {
                            assertThat(log).as("Go opened the database")
                                    .contains("REDIS_ADDR is required with durable mode to enforce REQUIRE_ONLINE")
                                    .doesNotContain("postgres unavailable");
                        } else {
                            assertThat(log).contains("\"msg\":\"postgres unavailable\"")
                                    .containsIgnoringCase((String) form[2]);
                        }
                    }
                }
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
            // "ERR unknown subcommand" and go-redis ignores it (build/diagnostics/round-4/maint-notifications.txt). Every
            // other command, in order, is the same; CLIENT SETINFO names each library.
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

    /** GET with a client timeout, as stream-gateway gives up after 3 s; the status, or -1 on a timeout or error. */
    static int timedGet(int port, String path, String header, int timeoutMs) {
        try (Socket socket = new Socket(InetAddress.getLoopbackAddress(), port)) {
            RawHttp.Conn conn = new RawHttp.Conn(socket);
            socket.setSoTimeout(timeoutMs); // after Conn, whose constructor sets 15 s (R7-2)
            socket.getOutputStream().write(header == null ? RawHttp.request("GET", path, (byte[]) null)
                    : RawHttp.request("GET", path, (byte[]) null, header));
            return conn.read("GET").status();
        } catch (IOException | RuntimeException e) {
            return -1;
        }
    }

    /** One side of a half-open run. */
    record HalfOpenSide(String side, List<Integer> duringHole, int beforeHeal, int readyzDuringHole, long recoveredMs,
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
            for (Path binary : both()) {
                sides.add(Thread.ofVirtual().start(() -> {
                    try {
                        out.put(side(binary), halfOpenSide(binary, db.dsn, m, upstream, redis.address, boundMs, loaders,
                                holeMs, readyzDuringHole, windowMs));
                    } catch (Throwable t) {
                        failures.add(t);
                    }
                }));
            }
            for (Thread t : sides) {
                t.join();
            }
            assertThat(failures).isEmpty();
        }
        for (HalfOpenSide h : out.values()) {
            evidence(h.side() + " half-open " + name + " (store bound " + boundMs + " ms, " + loaders + " loaders, hole "
                    + holeMs + " ms" + (readyzDuringHole ? ", /readyz during the hole " + h.readyzDuringHole() : "")
                    + "): during the hole " + h.duringHole().size() + " load replies, " + h.duringHole().stream()
                    .filter(st -> st != 200).count() + " not 200; just before the heal " + h.beforeHeal()
                    + "; devices 200 and readyz 200 " + (h.recoveredMs() < 0 ? "never" : h.recoveredMs() + " ms after heal"));
        }
        return out;
    }

    private static HalfOpenSide halfOpenSide(Path binary, String baseDsn, java.util.regex.Matcher m,
            java.net.InetSocketAddress upstream, String redisAddress, long boundMs, int loaders, long holeMs,
            boolean readyzDuringHole, long windowMs) throws Exception {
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
                assertThat(timedGet(port, "/v1/devices", view, 10_000)).as(side(binary) + " baseline").isEqualTo(200);
                java.util.concurrent.atomic.AtomicBoolean stop = new java.util.concurrent.atomic.AtomicBoolean();
                java.util.concurrent.atomic.AtomicBoolean inHole = new java.util.concurrent.atomic.AtomicBoolean();
                List<Integer> duringHole = new java.util.concurrent.CopyOnWriteArrayList<>();
                List<Thread> load = new ArrayList<>();
                for (int i = 0; i < loaders; i++) {
                    load.add(Thread.ofVirtual().start(() -> {
                        while (!stop.get()) {
                            boolean hole = inHole.get();
                            int st = timedGet(port, "/v1/devices", view, 3000);
                            if (hole && inHole.get()) {
                                duringHole.add(st);
                            }
                        }
                    }));
                }
                Thread.sleep(2000);
                proxy.blackhole();
                long holeStart = System.nanoTime();
                inHole.set(true);
                int[] readyz = {0};
                Thread probe = readyzDuringHole ? Thread.ofVirtual().start(() -> readyz[0] = timedGet(port, "/readyz", null, 10_000))
                        : null;
                sleepUntil(holeStart, holeMs - 3200);
                int beforeHeal = timedGet(port, "/v1/devices", view, 3000);
                sleepUntil(holeStart, holeMs);
                inHole.set(false);
                proxy.heal();
                long healed = System.nanoTime();
                stop.set(true);
                boolean ended = true;
                for (Thread t : load) {
                    t.join(5000);
                    ended &= !t.isAlive();
                }
                if (probe != null) {
                    probe.join(15_000);
                }
                long first = -1;
                while (Duration.ofNanos(System.nanoTime() - healed).toMillis() < windowMs) {
                    int devices = timedGet(port, "/v1/devices", view, 40_000);
                    int ready = timedGet(port, "/readyz", null, 10_000);
                    if (devices == 200 && ready == 200) {
                        first = Duration.ofNanos(System.nanoTime() - healed).toMillis();
                        break;
                    }
                    Thread.sleep(500);
                }
                return new HalfOpenSide(side(binary), List.copyOf(duringHole), beforeHeal, readyz[0], first, ended);
            }
        }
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
            assertThat(h.beforeHeal()).as(h.side() + " GET /v1/devices just before the heal").isNotEqualTo(200);
            assertThat(h.loadEnded()).as(h.side() + " load threads ended").isTrue();
        }
    }

    /**
     * AM16 c: the integrator's setup (16 loaders, 8 s hole, the bound lowered to 10 s): both binaries answer GET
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
     * pool refills once the path heals. Go recovers too, sometimes only after about 2 minutes (93.9 s after a 45 s hole in round 7, build/diagnostics/round-7/v).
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
        // one run and 120006 ms in the next (round 8, first run).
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
