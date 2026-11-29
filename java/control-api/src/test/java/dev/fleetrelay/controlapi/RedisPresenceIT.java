package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.RedisFixture;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

/** The presence func of main.go:41-64 against a real Redis. */
class RedisPresenceIT {

    private static RedisFixture redis;

    @BeforeAll
    static void open() {
        redis = RedisFixture.open();
    }

    @AfterAll
    static void close() {
        redis.close();
    }

    private static void redisCommand(String... args) throws IOException {
        String[] hp = redis.address.split(":");
        try (Socket s = new Socket(hp[0], Integer.parseInt(hp[1]))) {
            StringBuilder sb = new StringBuilder("*" + args.length + "\r\n");
            for (String a : args) {
                sb.append('$').append(a.getBytes(java.nio.charset.StandardCharsets.UTF_8).length).append("\r\n")
                        .append(a).append("\r\n");
            }
            s.getOutputStream().write(sb.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8));
            s.getInputStream().read(new byte[256]);
        }
    }

    @Test
    void onlineFollowsPresenceAndAliveKeys() throws Exception {
        try (RedisPresence presence = new RedisPresence(redis.address)) {
            presence.ping();
            redisCommand("SET", "relay:presence:it-on", "{\"gateway_id\":\"gw-it\",\"gateway_instance\":\"gw-it:1\"}");
            redisCommand("SET", "relay:gateway:gw-it:alive", "gw-it:1");
            assertThat(presence.online("it-on")).isTrue();
            assertThat(presence.online("it-missing")).isFalse();
            redisCommand("SET", "relay:presence:it-empty", "{\"gateway_id\":\"gw-it\",\"gateway_instance\":\"\"}");
            assertThat(presence.online("it-empty")).isFalse();
            redisCommand("SET", "relay:presence:it-mismatch", "{\"Gateway_ID\":\"gw-it\",\"gateway_instance\":\"gw-it:2\"}");
            assertThat(presence.online("it-mismatch")).isFalse();
            redisCommand("SET", "relay:presence:it-noalive", "{\"gateway_id\":\"gw-none\",\"gateway_instance\":\"x\"}");
            assertThat(presence.online("it-noalive")).isFalse();
            redisCommand("SET", "relay:presence:it-bad", "{not json");
            assertThatThrownBy(() -> presence.online("it-bad")).isInstanceOf(RuntimeException.class);
        }
    }

    /**
     * R2-P1: a refused address is dialled as go-redis v9.22 dials it: 4 command attempts (MaxRetries 3), each a
     * connect of 5 dials 100 ms apart. Go measured 1647-1749 ms for /readyz with "failed to dial after 5 attempts"
     * (build/diagnostics/round-2/rev/process/mem_forms.log). Nothing is dialled at construction.
     */
    @Test
    void refusedPortIsDialledLikeGoRedis() throws Exception {
        int port = FreePort.ephemeral();
        try (RedisPresence warm = new RedisPresence(redis.address)) {
            warm.ping(); // class loading and event loops are not part of the measured connect
        }
        try (RedisPresence presence = new RedisPresence("127.0.0.1:" + port)) {
            assertThat(presence.currentAttempt()).isNull();
            long started = System.nanoTime();
            assertThatThrownBy(presence::ping).isInstanceOf(RuntimeException.class);
            assertThat(TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started)).isBetween(1500L, 3000L);
        }
    }

    /**
     * R2-P1: a Redis listener that appears 0.3 s or 0.8 s after the request is reached inside the dial retries, so
     * the lookup succeeds, as Go's did (200 after 342-877 ms, build/diagnostics/round-2/rev/process/blip.warm.out).
     */
    @Test
    void lateListenerIsReachedWithinTheDialRetries() throws Exception {
        String[] hp = redis.address.split(":");
        InetSocketAddress upstream = new InetSocketAddress(hp[0], Integer.parseInt(hp[1]));
        try (RedisPresence warm = new RedisPresence(redis.address)) {
            warm.ping();
        }
        for (long delay : new long[] {300, 800}) {
            int port = FreePort.ephemeral();
            try (RedisPresence presence = new RedisPresence("127.0.0.1:" + port)) {
                List<CountingProxy> late = new CopyOnWriteArrayList<>();
                Thread opener = Thread.ofVirtual().start(() -> {
                    try {
                        Thread.sleep(delay);
                        late.add(new CountingProxy(upstream, port));
                    } catch (Exception e) {
                        throw new IllegalStateException(e);
                    }
                });
                long started = System.nanoTime();
                presence.ping();
                long millis = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started);
                opener.join(5000);
                assertThat(millis).as("delay %d", delay).isBetween(delay, delay + 1000);
                assertThat(late).hasSize(1);
                assertThat(late.get(0).accepted.get()).isEqualTo(1);
                late.get(0).close();
            }
        }
    }

    /**
     * R2-P2: a server error reply (WRONGTYPE) keeps the connection and is not retried: five lookups use one
     * connection, each fails at once (Go: 1 connection, 5 commands, 0.2-0.6 ms each,
     * build/diagnostics/round-2/rev/process/wrongtype.out).
     */
    @Test
    void errorReplyKeepsTheConnection() throws Exception {
        String[] hp = redis.address.split(":");
        InetSocketAddress upstream = new InetSocketAddress(hp[0], Integer.parseInt(hp[1]));
        redisCommand("DEL", "relay:presence:it-wrongtype");
        redisCommand("LPUSH", "relay:presence:it-wrongtype", "x");
        try (CountingProxy proxy = new CountingProxy(upstream);
                RedisPresence presence = new RedisPresence("127.0.0.1:" + proxy.port())) {
            presence.ping();
            for (int i = 0; i < 5; i++) {
                long started = System.nanoTime();
                assertThatThrownBy(() -> presence.online("it-wrongtype"))
                        .isInstanceOf(io.lettuce.core.RedisCommandExecutionException.class)
                        .hasMessageStartingWith("WRONGTYPE");
                assertThat(TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started)).isLessThan(100L);
            }
            assertThat(proxy.accepted.get()).isEqualTo(1);
        }
    }

    /**
     * V2-N-a1-2: the owner JSON is decoded as json.Unmarshal decodes it: an unpaired surrogate escape and an invalid
     * byte inside a string are U+FFFD, and the alive value is compared as raw bytes.
     */
    @Test
    void ownerStringsAreDecodedLikeGo() throws Exception {
        try (RedisPresence presence = new RedisPresence(redis.address)) {
            redisCommand("SET", "relay:presence:it-surr", "{\"gateway_id\":\"gs\\ud800\",\"gateway_instance\":\"i\\udc00\"}");
            redisCommand("SET", "relay:gateway:gs\ufffd:alive", "i\ufffd");
            assertThat(presence.online("it-surr")).isTrue();
            redisRaw("SET".getBytes(), "relay:presence:it-raw".getBytes(),
                    bytes("{\"gateway_id\":\"gr", 0xff, "\",\"gateway_instance\":\"j\"}"));
            redisCommand("SET", "relay:gateway:gr\ufffd:alive", "j");
            assertThat(presence.online("it-raw")).isTrue();
            redisCommand("SET", "relay:presence:it-alive", "{\"gateway_id\":\"ga\",\"gateway_instance\":\"\\ufffd\"}");
            redisRaw("SET".getBytes(), "relay:gateway:ga:alive".getBytes(), new byte[] {(byte) 0xff});
            assertThat(presence.online("it-alive")).as("raw FF is not U+FFFD").isFalse();
        }
    }

    private static byte[] bytes(String a, int b, String c) {
        byte[] x = a.getBytes(java.nio.charset.StandardCharsets.UTF_8);
        byte[] z = c.getBytes(java.nio.charset.StandardCharsets.UTF_8);
        byte[] out = new byte[x.length + 1 + z.length];
        System.arraycopy(x, 0, out, 0, x.length);
        out[x.length] = (byte) b;
        System.arraycopy(z, 0, out, x.length + 1, z.length);
        return out;
    }

    private static void redisRaw(byte[]... args) throws IOException {
        String[] hp = redis.address.split(":");
        try (Socket s = new Socket(hp[0], Integer.parseInt(hp[1]))) {
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            out.writeBytes(("*" + args.length + "\r\n").getBytes());
            for (byte[] a : args) {
                out.writeBytes(("$" + a.length + "\r\n").getBytes());
                out.writeBytes(a);
                out.writeBytes("\r\n".getBytes());
            }
            s.getOutputStream().write(out.toByteArray());
            s.getInputStream().read(new byte[256]);
        }
    }

    /** AM12: ten callers through a barrier, twenty rounds; a counting proxy accepts exactly one connection per round. */
    @Test
    void oneConnectionPerRound() throws Exception {
        String[] hp = redis.address.split(":");
        InetSocketAddress upstream = new InetSocketAddress(hp[0], Integer.parseInt(hp[1]));
        for (int round = 0; round < 20; round++) {
            try (CountingProxy proxy = new CountingProxy(upstream);
                    RedisPresence presence = new RedisPresence("127.0.0.1:" + proxy.port())) {
                CyclicBarrier allSawEmpty = new CyclicBarrier(10);
                presence.afterEmptyRead = () -> {
                    try {
                        allSawEmpty.await(5, TimeUnit.SECONDS);
                    } catch (Exception e) {
                        throw new IllegalStateException(e);
                    }
                };
                CyclicBarrier barrier = new CyclicBarrier(10);
                List<Throwable> errors = new CopyOnWriteArrayList<>();
                List<Thread> threads = new ArrayList<>();
                for (int i = 0; i < 10; i++) {
                    threads.add(Thread.ofVirtual().start(() -> {
                        try {
                            barrier.await(5, TimeUnit.SECONDS);
                            presence.online("nobody");
                        } catch (Throwable e) {
                            errors.add(e);
                        }
                    }));
                }
                for (Thread t : threads) {
                    t.join(10_000);
                }
                assertThat(errors).as("round %d", round).isEmpty();
                assertThat(proxy.accepted.get()).as("round %d", round).isEqualTo(1);
            }
        }
    }

    /**
     * R0-9: a connection that goes half-open (bytes vanish, no FIN or RST) is dropped after the 5 s command timeout (go-redis ReadTimeout)
     * and the command is retried on a new connection, as go-redis removes a bad pool connection and redials.
     */
    @Test
    void halfOpenConnectionIsReplaced() throws Exception {
        String[] hp = redis.address.split(":");
        InetSocketAddress upstream = new InetSocketAddress(hp[0], Integer.parseInt(hp[1]));
        try (CountingProxy proxy = new CountingProxy(upstream);
                RedisPresence presence = new RedisPresence("127.0.0.1:" + proxy.port())) {
            presence.ping();
            assertThat(proxy.accepted.get()).isEqualTo(1);
            proxy.blackholeExisting();
            long started = System.nanoTime();
            presence.ping();
            long millis = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started);
            assertThat(millis).isBetween(4500L, 7500L); // go-redis ReadTimeout 5 s
            assertThat(proxy.accepted.get()).isEqualTo(2);
            presence.ping();
            assertThat(proxy.accepted.get()).isEqualTo(2);
        }
    }

    /** V4/R0-10: REDIS_ADDR is split like net.Dial when connecting; a bad form fails the command, not the start. */
    @Test
    void addressFormsGoRedisRejectsFailOnUse() {
        for (String address : new String[] {"redis://127.0.0.1:6379", "127.0.0.1:99999", "127.0.0.1", ""}) {
            try (RedisPresence presence = new RedisPresence(address)) {
                assertThat(presence.currentAttempt()).isNull();
                assertThatThrownBy(presence::ping).as(address).isInstanceOf(RuntimeException.class);
            }
        }
    }

    /** Accepts and counts connections, piping each to the upstream Redis; can silence existing connections. */
    static final class CountingProxy implements AutoCloseable {
        final ServerSocket server;
        final AtomicInteger accepted = new AtomicInteger();
        final List<Socket> sockets = new CopyOnWriteArrayList<>();
        final List<java.util.concurrent.atomic.AtomicBoolean> silenced = new CopyOnWriteArrayList<>();

        CountingProxy(InetSocketAddress upstream) throws IOException {
            this(upstream, 0);
        }

        CountingProxy(InetSocketAddress upstream, int port) throws IOException {
            server = new ServerSocket(port, 50, java.net.InetAddress.getLoopbackAddress());
            Thread.ofVirtual().start(() -> {
                while (!server.isClosed()) {
                    try {
                        Socket client = server.accept();
                        accepted.incrementAndGet();
                        Socket up = new Socket(upstream.getAddress(), upstream.getPort());
                        sockets.add(client);
                        sockets.add(up);
                        java.util.concurrent.atomic.AtomicBoolean silent = new java.util.concurrent.atomic.AtomicBoolean();
                        silenced.add(silent);
                        pipe(client.getInputStream(), up.getOutputStream(), silent);
                        pipe(up.getInputStream(), client.getOutputStream(), silent);
                    } catch (IOException e) {
                        return;
                    }
                }
            });
        }

        int port() {
            return server.getLocalPort();
        }

        /** Existing connections keep their sockets open but forward nothing (half-open); new ones work. */
        void blackholeExisting() {
            for (java.util.concurrent.atomic.AtomicBoolean s : silenced) {
                s.set(true);
            }
        }

        private static void pipe(InputStream in, OutputStream out, java.util.concurrent.atomic.AtomicBoolean silent) {
            Thread.ofVirtual().start(() -> {
                byte[] buf = new byte[8192];
                try {
                    for (int n; (n = in.read(buf)) >= 0; ) {
                        if (!silent.get()) {
                            out.write(buf, 0, n);
                            out.flush();
                        }
                    }
                } catch (IOException ignored) {
                    // closed
                }
            });
        }

        @Override
        public void close() throws IOException {
            server.close();
            for (Socket s : sockets) {
                s.close();
            }
        }
    }

    /**
     * AM14 c: REDIS_ADDR starting with "/" is a unix socket. Through a forwarder to the integration Redis, ping and
     * the presence lookup work on one connection; a missing path (ENOENT) and a path with no listener
     * (ECONNREFUSED) are dial errors, retried like a refused TCP dial (4 attempts of 5 dials, about 1.6 s).
     */
    @Test
    void unixSocketAddress() throws Exception {
        String[] hp = redis.address.split(":");
        InetSocketAddress upstream = new InetSocketAddress(hp[0], Integer.parseInt(hp[1]));
        redisCommand("SET", "relay:presence:it-unix", "{\"gateway_id\":\"gw-ux\",\"gateway_instance\":\"gw-ux:1\"}");
        redisCommand("SET", "relay:gateway:gw-ux:alive", "gw-ux:1");
        try (UnixRedisForwarder fwd = new UnixRedisForwarder(UnixRedisForwarder.freshPath(), upstream);
                RedisPresence presence = new RedisPresence(fwd.path.toString())) {
            presence.ping();
            assertThat(presence.online("it-unix")).isTrue();
            assertThat(fwd.accepted.get()).isEqualTo(1);
            assertThat(fwd.commands()).containsExactly("HELLO", "CLIENT", "CLIENT", "PING", "GET", "GET");
        }
        java.nio.file.Path missing = UnixRedisForwarder.freshPath();
        try (RedisPresence presence = new RedisPresence(missing.toString())) {
            long started = System.nanoTime();
            Throwable enoent = org.assertj.core.api.Assertions.catchThrowable(presence::ping);
            assertThat(TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started)).as("ENOENT is a dial error")
                    .isBetween(1400L, 3000L);
            assertThat(RedisPresence.isDialError(enoent)).isTrue();
            causes("ENOENT", enoent);
        }
        java.nio.file.Path stale = UnixRedisForwarder.freshPath();
        try (java.nio.channels.ServerSocketChannel bound =
                java.nio.channels.ServerSocketChannel.open(java.net.StandardProtocolFamily.UNIX)) {
            bound.bind(java.net.UnixDomainSocketAddress.of(stale));
        }
        try (RedisPresence presence = new RedisPresence(stale.toString())) {
            long started = System.nanoTime();
            Throwable refused = org.assertj.core.api.Assertions.catchThrowable(presence::ping);
            assertThat(TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started)).as("ECONNREFUSED is a dial error")
                    .isBetween(1400L, 3000L);
            assertThat(RedisPresence.isDialError(refused)).isTrue();
            causes("ECONNREFUSED", refused);
        } finally {
            java.nio.file.Files.deleteIfExists(stale);
        }
    }

    /** Writes an exception's cause chain to target/unix-dial-errors.txt (evidence for the dial-error rule). */
    private static void causes(String label, Throwable e) throws IOException {
        StringBuilder sb = new StringBuilder(label);
        for (Throwable t = e; t != null; t = t.getCause() == t ? null : t.getCause()) {
            sb.append(" <- ").append(t.getClass().getName()).append(": ").append(t.getMessage());
        }
        java.nio.file.Files.writeString(java.nio.file.Path.of("target", "unix-dial-errors.txt"), sb + "\n",
                java.nio.file.StandardOpenOption.CREATE, java.nio.file.StandardOpenOption.APPEND);
    }
}
