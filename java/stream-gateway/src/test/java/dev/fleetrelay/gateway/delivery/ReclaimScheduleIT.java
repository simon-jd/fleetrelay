package dev.fleetrelay.gateway.delivery;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertSame;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.config.GoConfig;
import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.gateway.GatewayEnvironment;
import dev.fleetrelay.gateway.connect.ControlClient;
import dev.fleetrelay.gateway.redis.GatewayRedis;
import dev.fleetrelay.gateway.support.HttpStub;
import dev.fleetrelay.gateway.support.RedisOps;
import dev.fleetrelay.relay.DeviceConnection;
import dev.fleetrelay.relay.Registry;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.testsupport.RedisFixture;
import io.lettuce.core.StreamMessage;
import io.lettuce.core.models.stream.PendingMessage;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.BooleanSupplier;
import java.util.function.Supplier;
import java.util.function.UnaryOperator;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/**
 * The delivery loop against a real Redis with {@code fleetrelay.gateway.reclaim-off-read-path} on, and the command
 * sequence of the default loop with it off. The commands are read from {@code MONITOR}.
 */
@Timeout(45)
class ReclaimScheduleIT {

    private final String gateway = "reclaim-" + UUID.randomUUID();
    private final String stream = RedisKeys.gatewayCommands(gateway);
    private final Registry registry = new Registry();
    private final HttpStub control = new HttpStub();
    private final Ctx root = Ctx.background().withCancel();
    private final AtomicBoolean stopMonitor = new AtomicBoolean();
    private final List<String> monitored = new CopyOnWriteArrayList<>();
    /** Opens what a test holds. {@link #close()} opens it too, so a failed test leaves no thread behind. */
    private final CountDownLatch release = new CountDownLatch(1);
    /** A test replaces these to hold a command or its reply. */
    private volatile UnaryOperator<Supplier<Rows>> read = UnaryOperator.identity();
    private volatile UnaryOperator<Supplier<Rows>> claim = UnaryOperator.identity();
    private RedisFixture fixture;
    private RedisOps ops;
    private GatewayRedis redis;
    private Thread monitor;
    private Thread delivery;
    private String previous;

    private record Rows(List<StreamMessage<String, String>> list) {}

    @BeforeEach
    void open() throws Exception {
        previous = System.getProperty(ReclaimSchedule.PROPERTY);
        fixture = RedisFixture.open();
        ops = RedisOps.open(fixture.address);
        redis = new GatewayRedis();
        redis.start(fixture.address);
        control.start();
        ops.createGroup(stream, RedisKeys.DELIVERY_GROUP);
        monitor = RedisOps.monitor(fixture.address, monitored::add, stopMonitor);
        await(Duration.ofSeconds(2), "MONITOR", () -> monitored.contains("+OK"));
    }

    @AfterEach
    void close() throws Exception {
        try {
            release.countDown();
            root.cancel();
            if (delivery != null) {
                delivery.join(7500);
                assertFalse(delivery.isAlive(), "the delivery loop survived cancellation");
            }
        } finally {
            stopMonitor.set(true);
            if (monitor != null) {
                monitor.join(1500);
            }
            if (redis != null) {
                redis.close();
            }
            control.close();
            if (ops != null) {
                try {
                    ops.del(stream);
                } finally {
                    ops.close();
                }
            }
            if (fixture != null) {
                fixture.close();
            }
            if (previous == null) {
                System.clearProperty(ReclaimSchedule.PROPERTY);
            } else {
                System.setProperty(ReclaimSchedule.PROPERTY, previous);
            }
        }
    }

    @Test
    void backlogIsReadWithoutAClaimInBetween() throws Exception {
        var claiming = new CountDownLatch(1);
        claim = real -> () -> {
            claiming.countDown();
            hold("claim");
            return real.get();
        };
        start(true);
        assertTrue(claiming.await(4, TimeUnit.SECONDS), "no scheduled claim");

        deliverBacklog();
        var commands = commandsSoFar();
        assertTrue(commands.size() >= 3, commands.toString());
        assertTrue(commands.stream().allMatch(line -> line.contains("\"XREADGROUP\"")), commands.toString());

        release.countDown();
        await(Duration.ofSeconds(4), "a claim", () -> claims() >= 1);
        assertArguments();
    }

    @Test
    void propertyOffKeepsOneClaimAfterEveryRead() throws Exception {
        start(false);
        deliverBacklog();
        var commands = commandsSoFar();
        assertTrue(commands.size() >= 5, commands.toString());
        for (int i = 0; i < commands.size(); i++) {
            String expected = i % 2 == 0 ? "\"XREADGROUP\"" : "\"XAUTOCLAIM\"";
            assertTrue(commands.get(i).contains(expected), commands.toString());
        }
        assertArguments();
    }

    /** Three full read replies, one entry per device, so no device queue fills up. */
    private void deliverBacklog() throws Exception {
        var connections = new ArrayList<DeviceConnection>();
        var bodies = new ArrayList<Map<String, String>>();
        for (int i = 0; i < 96; i++) {
            connections.add(connect("backlog-" + i));
            bodies.add(body("backlog-" + i));
        }
        var ids = ops.xaddAll(stream, bodies);
        for (int i = 0; i < connections.size(); i++) {
            var routed = connections.get(i).pollCommand(5, TimeUnit.SECONDS);
            assertNotNull(routed, "no delivery for " + ids.get(i));
            assertEquals(ids.get(i), routed.redisMessageId());
            assertEquals("cmd-backlog-" + i, routed.command().getCommandId());
            redis.ackDelivery(stream, routed.redisMessageId());
        }
        assertTrue(pending().isEmpty());
        assertTrue(ops.xrange(stream).isEmpty());
    }

    @Test
    void deadConsumersRowsAreTakenOverOnceWithinTheThresholdPlusOnePeriod() throws Exception {
        // More than one claim reply, so a full reply must not wait for the next period.
        int rows = 40;
        var devices = new ArrayList<DeviceConnection>();
        var bodies = new ArrayList<Map<String, String>>();
        for (int i = 0; i < rows; i++) {
            devices.add(connect("lost-" + i));
            bodies.add(body("lost-" + i));
        }
        var ids = ops.xaddAll(stream, bodies);
        long delivered = System.nanoTime();
        assertEquals(32, redis.readGroup(stream, "gone").size());
        assertEquals(8, redis.readGroup(stream, "gone").size());
        start(true);
        for (int i = 0; i < rows; i++) {
            expectDelivery(devices.get(i), ids.get(i));
        }
        long ms = Duration.ofNanos(System.nanoTime() - delivered).toMillis();
        assertTrue(ms >= 2900 && ms <= 4000, "takeover after " + ms + " ms");

        // The senders have taken the rows and have not acknowledged them. The next claim must not send them again.
        await(Duration.ofSeconds(6), "second claim of every row", () -> pending().size() == rows
                && pending().stream().allMatch(row -> row.getRedeliveryCount() >= 3));
        awaitNextClaim();
        for (DeviceConnection device : devices) {
            assertNull(device.pollCommand(), "row sent twice to one live session");
        }
        assertArguments();
    }

    @Test
    void aRowReadAndClaimedGoesOnceToOneSessionAndAgainOnlyToTheNext() throws Exception {
        var first = connect("fresh");
        start(true);
        String id = ops.xadd(stream, body("fresh"));
        expectDelivery(first, id);
        await(Duration.ofSeconds(6), "a claim of the row", () -> row(id).getRedeliveryCount() >= 2);
        awaitNextClaim();
        assertNull(first.pollCommand(), "the read and the claim both routed the row");

        // The session ends without an XACK. The row is still pending, so the next connection must get it.
        registry.remove("fresh", 1);
        var next = connect("fresh");
        expectDelivery(next, id);
        redis.ackDelivery(stream, id);
        assertNull(first.pollCommand());
        assertNull(next.pollCommand());
    }

    @Test
    void aLateClaimReplyDoesNotResendAnAcknowledgedRow() throws Exception {
        var device = connect("busy");
        String id = ops.xadd(stream, body("busy"));
        var claimed = new CountDownLatch(1);
        var routed = new CountDownLatch(1);
        claim = real -> () -> {
            if (claimed.getCount() == 0) {
                routed.countDown(); // The held reply has been routed, because the next claim starts.
            }
            return holdReplyWith(id, real.get(), claimed);
        };

        start(true);
        expectDelivery(device, id);
        assertTrue(claimed.await(6, TimeUnit.SECONDS), "Redis did not claim the row in flight");
        redis.ackDelivery(stream, id);
        // More rows than one live connection can hold pass before the claim reply is routed.
        for (int i = 0; i < 2 * DeviceConnection.COMMAND_BUFFER; i++) {
            String next = ops.xadd(stream, body("busy"));
            expectDelivery(device, next);
            redis.ackDelivery(stream, next);
        }
        assertTrue(pending().isEmpty());
        release.countDown();
        assertTrue(routed.await(4, TimeUnit.SECONDS), "no claim followed the held reply");
        assertNull(device.pollCommand(), "a late claim reply sent an acknowledged row again");
    }

    @Test
    void aLateReadReplyDoesNotResendARowTheClaimDelivered() throws Exception {
        var first = connect("late-read");
        String id = ops.xadd(stream, body("late-read"));
        var delivered = new CountDownLatch(1);
        var routed = new CountDownLatch(1);
        read = real -> () -> {
            if (delivered.getCount() == 0) {
                routed.countDown(); // The held reply has been routed, because the next read starts.
            }
            return holdReplyWith(id, real.get(), delivered);
        };

        start(true);
        assertTrue(delivered.await(3, TimeUnit.SECONDS), "Redis did not deliver the fresh row");
        expectDelivery(first, id); // The read reply is still held, so only the claim can have routed the row.
        redis.ackDelivery(stream, id);
        assertTrue(pending().isEmpty());
        var replacement = new DeviceConnection(1);
        assertSame(first, registry.register("late-read", replacement));
        release.countDown();
        assertTrue(routed.await(4, TimeUnit.SECONDS), "no read followed the held reply");
        assertNull(replacement.pollCommand(), "a late read reply sent an acknowledged row to the next session");
        assertNull(first.pollCommand());
    }

    @Test
    void aHeldStatusLookupOfAClaimedRowDoesNotStopReads() throws Exception {
        String orphan = ops.xadd(stream, body("absent"));
        assertEquals(orphan, redis.readGroup(stream, "gone").getFirst().getId());
        var lookup = new CountDownLatch(1);
        control.commandStatus = "SUCCEEDED";
        control.console = request -> {
            if (request.path().equals("/v1/commands/cmd-absent")) {
                lookup.countDown();
                hold("status lookup");
            }
            return null; // The stub's normal command reply.
        };
        var device = connect("online");
        start(true);
        assertTrue(lookup.await(6, TimeUnit.SECONDS), "the claimed row never reached its status lookup");

        String fresh = ops.xadd(stream, body("online"));
        expectDelivery(device, fresh);
        redis.ackDelivery(stream, fresh);
        assertEquals(List.of(orphan), pending().stream().map(PendingMessage::getId).toList());

        release.countDown();
        await(Duration.ofSeconds(3), "the terminal row to leave", () -> pending().isEmpty());
        assertTrue(ops.xrange(stream).isEmpty());
        assertNull(device.pollCommand());
    }

    @Test
    void cancellationStopsTheReadsAndTheClaims() throws Exception {
        start(true);
        await(Duration.ofSeconds(5), "two claims", () -> claims() >= 2);
        root.cancel();
        delivery.join(3500);
        assertFalse(delivery.isAlive(), "the read loop survived cancellation");
        Thread.sleep(200); // A claim that was already under way may still reach Redis.
        int before = commandsSoFar().size();
        Thread.sleep(2 * ReclaimSchedule.PERIOD.toMillis());
        assertEquals(before, commandsSoFar().size(), () -> commands().toString());
    }

    private void start(boolean on) {
        System.setProperty(ReclaimSchedule.PROPERTY, Boolean.toString(on));
        GatewayEnvironment.use(GoConfig.of(Map.of("GATEWAY_ID", gateway)));
        DeliveryLoop loop;
        try {
            var client = new ControlClient("http://127.0.0.1:" + control.port(), "internal", "operator");
            loop = new DeliveryLoop(new GatewayEnvironment(), redis, registry, client) {
                @Override
                List<StreamMessage<String, String>> scheduledRead(String stream) {
                    return read.apply(() -> new Rows(super.scheduledRead(stream))).get().list();
                }

                @Override
                List<StreamMessage<String, String>> scheduledClaim(String stream) {
                    return claim.apply(() -> new Rows(super.scheduledClaim(stream))).get().list();
                }
            };
        } finally {
            GatewayEnvironment.clear();
        }
        delivery = Thread.ofVirtual().name("delivery-" + gateway).start(() -> loop.run(root));
    }

    private Rows holdReplyWith(String id, Rows reply, CountDownLatch holding) {
        if (reply.list().stream().anyMatch(row -> row.getId().equals(id))) {
            holding.countDown();
            hold("reply");
        }
        return reply;
    }

    private void hold(String what) {
        try {
            assertTrue(release.await(20, TimeUnit.SECONDS), what + " held too long");
        } catch (InterruptedException interrupted) {
            throw new IllegalStateException(interrupted);
        }
    }

    private DeviceConnection connect(String device) {
        var connection = new DeviceConnection(1);
        registry.register(device, connection);
        return connection;
    }

    private static void expectDelivery(DeviceConnection device, String id) throws InterruptedException {
        var routed = device.pollCommand(6, TimeUnit.SECONDS);
        assertNotNull(routed, "no delivery for " + id);
        assertEquals(id, routed.redisMessageId());
    }

    private static Map<String, String> body(String device) {
        String json = HttpStub.commandJson("cmd-" + device, "ACCEPTED").replace("vacuum-absent", device);
        return Map.of("command", json, "generation", "1");
    }

    private List<PendingMessage> pending() {
        return ops.pending(stream, RedisKeys.DELIVERY_GROUP);
    }

    private PendingMessage row(String id) {
        return pending().stream().filter(row -> id.equals(row.getId())).findFirst().orElseThrow();
    }

    /** The gateway's reads and claims in the order Redis ran them. */
    private List<String> commands() {
        return monitored.stream()
                .filter(line -> line.contains("\"" + stream + "\"") && line.contains("\"" + gateway + "\""))
                .filter(line -> line.contains("\"XREADGROUP\"") || line.contains("\"XAUTOCLAIM\""))
                .toList();
    }

    /** {@link #commands()} once MONITOR has reported everything that Redis has run until now. */
    private List<String> commandsSoFar() throws InterruptedException {
        String marker = "marker-" + UUID.randomUUID();
        ops.get(marker);
        await(Duration.ofSeconds(5), "MONITOR", () -> monitored.stream().anyMatch(line -> line.contains(marker)));
        return commands();
    }

    private long claims() {
        return commands().stream().filter(line -> line.contains("\"XAUTOCLAIM\"")).count();
    }

    /** A claim is sent only after the reply of the one before has been routed. */
    private void awaitNextClaim() throws InterruptedException {
        commandsSoFar();
        long seen = claims();
        await(Duration.ofSeconds(4), "the next claim", () -> claims() > seen);
    }

    private void assertArguments() {
        var commands = commands();
        assertTrue(commands.stream().anyMatch(line -> line.contains("\"XREADGROUP\"")), commands.toString());
        assertTrue(commands.stream().anyMatch(line -> line.contains("\"XAUTOCLAIM\"")), commands.toString());
        for (String line : commands) {
            if (line.contains("\"XREADGROUP\"")) {
                assertTrue(line.contains("\"GROUP\" \"" + RedisKeys.DELIVERY_GROUP + "\" \"" + gateway + "\""), line);
                assertTrue(line.contains("\"BLOCK\" \"2000\"") && line.contains("\"COUNT\" \"32\""), line);
                assertTrue(line.endsWith("\"STREAMS\" \"" + stream + "\" \">\""), line);
            } else {
                assertTrue(line.endsWith("\"XAUTOCLAIM\" \"" + stream + "\" \"" + RedisKeys.DELIVERY_GROUP
                        + "\" \"" + gateway + "\" \"3000\" \"0-0\" \"COUNT\" \"32\""), line);
            }
        }
    }

    private static void await(Duration bound, String what, BooleanSupplier done) throws InterruptedException {
        long start = System.nanoTime();
        while (!done.getAsBoolean()) {
            assertTrue(System.nanoTime() - start < bound.toNanos(), what + " did not happen within " + bound);
            Thread.sleep(10);
        }
    }
}
