package dev.fleetrelay.gateway.connect;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.gateway.GatewayApplication;
import dev.fleetrelay.gateway.GatewayEnvironment;
import dev.fleetrelay.gateway.redis.GatewayRedis;
import dev.fleetrelay.gateway.support.DeviceStream;
import dev.fleetrelay.gateway.support.FreezingTcpProxy;
import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.HttpStub;
import dev.fleetrelay.gateway.support.RedisFreezeProxy;
import dev.fleetrelay.gateway.support.RedisOps;
import dev.fleetrelay.relay.Registry;
import fleetrelay.v1.Relay;
import io.grpc.ManagedChannel;
import io.grpc.Status;
import io.grpc.inprocess.InProcessChannelBuilder;
import io.grpc.inprocess.InProcessServerBuilder;
import io.grpc.netty.NettyChannelBuilder;
import java.io.IOException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.LongAdder;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ContextConfiguration;

/** G2. Redis and the control-api stub sit behind proxies so a single command can be frozen. */
@SpringBootTest(classes = GatewayApplication.class, webEnvironment = SpringBootTest.WebEnvironment.DEFINED_PORT)
@ContextConfiguration(initializers = DeliveryAckOrderingIT.Init.class)
@DirtiesContext(classMode = DirtiesContext.ClassMode.AFTER_CLASS)
@Timeout(180)
class DeliveryAckOrderingIT {

    @Autowired ConnectService connect;
    @Autowired Registry registry;
    @Autowired GatewayEnvironment environment;

    private RedisOps redis;
    private final List<ManagedChannel> channels = new ArrayList<>();
    private final List<io.grpc.Server> inProcess = new ArrayList<>();

    public static class Init extends GatewayLab {
        public Init() {
            super("DeliveryAckOrderingIT");
        }

        @Override
        protected void customize(Handle handle) throws IOException {
            handle.redisProxy = new RedisFreezeProxy(handle.redis.address);
            handle.redisProxy.start();
            handle.httpProxy = new FreezingTcpProxy("127.0.0.1", handle.stub.port());
            handle.httpProxy.start();
        }
    }

    @BeforeEach
    void open() {
        ConnectHooks.reset();
        GatewayRedis.failNextExec = false;
        GatewayLab.current.stub.reset();
        if (GatewayLab.current.httpProxy != null) {
            GatewayLab.current.httpProxy.disarm();
        }
        if (GatewayLab.current.redisProxy != null) {
            GatewayLab.current.redisProxy.disarm();
        }
        GatewayLab.awaitReady();
        redis = RedisOps.open(GatewayLab.current.redis.address);
    }

    @AfterEach
    void close() {
        ConnectHooks.reset();
        for (ManagedChannel channel : channels) {
            channel.shutdownNow();
        }
        channels.clear();
        for (io.grpc.Server server : inProcess) {
            server.shutdownNow();
        }
        inProcess.clear();
        if (redis != null) {
            redis.close();
        }
    }

    @Test
    void happyPathAcksOnlyAfterDispatched() throws Exception {
        String device = "dev-happy-ack";
        ManagedChannel channel = track(DeviceStream.netty(GatewayLab.current.grpcPort));
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello(device);
        long generation = stream.awaitHello(5).getSessionGeneration();
        CountDownLatch inPostGap = new CountDownLatch(1);
        ConnectHooks.afterOnNext = () -> {
            inPostGap.countDown();
            try {
                Thread.sleep(300);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            }
        };
        String id = xadd(device, generation, "cmd-happy");
        assertTrue(inPostGap.await(5, TimeUnit.SECONDS));
        assertTrue(pending(id), "probe between onNext and the POST still saw the id");
        GatewayLab.waitUntil(Duration.ofSeconds(8), () -> !pending(id) && gone(id), "acked");
        assertTrue(GatewayLab.current.stub.dispatchedCount("cmd-happy") >= 1);
        stream.cancel();
        stream.awaitStatus(5);
    }

    @Test
    void notReadyCancelScripted() throws Exception {
        ScriptedOutbound scripted = new ScriptedOutbound();
        scripted.ready = false;
        ConnectHooks.factory = server -> scripted;
        String device = "dev-scripted";
        ManagedChannel channel = track(DeviceStream.netty(GatewayLab.current.grpcPort));
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello(device);
        GatewayLab.waitUntil(Duration.ofSeconds(5), () -> redis.get(RedisKeys.presence(device)) != null, "registered");
        long generation = generationOf(redis.get(RedisKeys.presence(device)));
        String id = xadd(device, generation, "cmd-scripted");
        GatewayLab.waitUntil(Duration.ofSeconds(3), () -> pending(id), "queued");
        stream.cancel();
        Status status = stream.awaitStatus(1);
        assertNotNull(status);
        assertEquals(0, scripted.calls());
        assertFalse(dispatched(id));
        assertTrue(pending(id));
        GatewayLab.waitUntil(Duration.ofSeconds(2),
                () -> !registeredAs(device, generation),
                "unregistered");
        GatewayLab.waitUntil(Duration.ofSeconds(2), () -> redis.get(RedisKeys.presence(device)) == null, "presence");
        assertEquals(0, scripted.calls());
        assertFalse(dispatched(id));
        assertTrue(pending(id));
    }

    @Test
    void notReadyCancelInProcess() throws Exception {
        String device = "dev-inproc";
        ManagedChannel channel = inProcessChannel();
        DeviceStream stream = DeviceStream.openLimited(channel, 1);
        stream.hello(device);
        Relay.ServerHello hello = stream.awaitHello(5);
        long generation = hello.getSessionGeneration();
        LongAdder choices = new LongAdder();
        ConnectHooks.beforeSendChoice = choices::increment;
        String id = xadd(device, generation, "cmd-inproc");
        GatewayLab.waitUntil(Duration.ofSeconds(3), () -> pending(id), "queued");
        // The cancel must find the command inside the isReady gate. A cancel that wins the race against the
        // dequeue passes even without the gate. Once the command is in the gate the send loop stops iterating.
        long before = -1;
        long deadline = System.nanoTime() + Duration.ofSeconds(3).toNanos();
        while (System.nanoTime() < deadline) {
            before = choices.sum();
            Thread.sleep(200);
            if (choices.sum() == before) {
                break;
            }
        }
        assertEquals(before, choices.sum(), "send loop parked in the isReady gate");
        assertEquals(0, registry.lookup(device).commandSize(), "command dequeued into the gate");
        stream.cancel();
        Status status = stream.awaitStatus(1);
        assertNotNull(status);
        assertEquals(1, ConnectHooks.currentServer.onNextCount());
        GatewayLab.waitUntil(Duration.ofSeconds(2), () -> ConnectHooks.cancelUnparks.sum() >= 1, "cancel unpark");
        assertFalse(dispatched(id));
        assertTrue(pending(id));
        GatewayLab.waitUntil(Duration.ofSeconds(2),
                () -> !registeredAs(device, generation),
                "unregistered");
        GatewayLab.waitUntil(Duration.ofSeconds(2), () -> redis.get(RedisKeys.presence(device)) == null, "presence");
        assertEquals(1, ConnectHooks.currentServer.onNextCount());
        assertFalse(dispatched(id));
        assertTrue(pending(id));
    }

    /**
     * A client cancel completes locally. The server unregisters only after it sees the cancel and leaves
     * {@code cleanup}. Holding {@code beforeExitCleanup} keeps the session registered across that gap.
     */
    @Test
    void cancelCleanupWindowIsAwaited() throws Exception {
        ConnectHooks.beforeExitCleanup = () -> {
            try {
                Thread.sleep(300);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            }
        };
        ScriptedOutbound scripted = new ScriptedOutbound();
        scripted.ready = false;
        ConnectHooks.factory = server -> scripted;
        String device = "dev-cleanup-window";
        ManagedChannel channel = track(DeviceStream.netty(GatewayLab.current.grpcPort));
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello(device);
        GatewayLab.waitUntil(Duration.ofSeconds(5), () -> redis.get(RedisKeys.presence(device)) != null, "registered");
        long generation = generationOf(redis.get(RedisKeys.presence(device)));
        String id = xadd(device, generation, "cmd-cleanup-window");
        GatewayLab.waitUntil(Duration.ofSeconds(3), () -> pending(id), "queued");
        stream.cancel();
        Status status = stream.awaitStatus(1);
        assertNotNull(status);
        assertTrue(registeredAs(device, generation),
                "session still registered immediately after the client status");
        assertEquals(0, scripted.calls());
        assertFalse(dispatched(id));
        assertTrue(pending(id));
        GatewayLab.waitUntil(Duration.ofSeconds(2),
                () -> !registeredAs(device, generation),
                "unregistered");
        GatewayLab.waitUntil(Duration.ofSeconds(2), () -> redis.get(RedisKeys.presence(device)) == null, "presence");
        assertEquals(0, scripted.calls());
        assertFalse(dispatched(id));
        assertTrue(pending(id));
    }

    /**
     * The registry wait must fail while cleanup is held, and the session must still leave once the hold ends.
     */
    @Test
    void missingCleanupFailsTheWait() throws Exception {
        CountDownLatch release = new CountDownLatch(1);
        ConnectHooks.beforeExitCleanup = () -> {
            try {
                release.await();
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            }
        };
        try {
            ScriptedOutbound scripted = new ScriptedOutbound();
            scripted.ready = false;
            ConnectHooks.factory = server -> scripted;
            String device = "dev-cleanup-blocked";
            ManagedChannel channel = track(DeviceStream.netty(GatewayLab.current.grpcPort));
            DeviceStream stream = DeviceStream.open(channel);
            stream.hello(device);
            GatewayLab.waitUntil(Duration.ofSeconds(5),
                    () -> redis.get(RedisKeys.presence(device)) != null, "registered");
            long generation = generationOf(redis.get(RedisKeys.presence(device)));
            String id = xadd(device, generation, "cmd-cleanup-blocked");
            GatewayLab.waitUntil(Duration.ofSeconds(3), () -> pending(id), "queued");
            stream.cancel();
            Status status = stream.awaitStatus(1);
            assertNotNull(status);
            AssertionError failure = null;
            long started = System.nanoTime();
            try {
                GatewayLab.waitUntil(Duration.ofSeconds(2),
                        () -> !registeredAs(device, generation),
                        "unregistered");
            } catch (AssertionError error) {
                failure = error;
            }
            long elapsed = System.nanoTime() - started;
            release.countDown();
            assertNotNull(failure, "bounded registry wait returned");
            assertEquals("unregistered", failure.getMessage());
            assertTrue(elapsed >= Duration.ofSeconds(2).toNanos() && elapsed <= Duration.ofMillis(3000).toNanos(),
                    "elapsed ms " + TimeUnit.NANOSECONDS.toMillis(elapsed));
            GatewayLab.waitUntil(Duration.ofSeconds(2),
                    () -> !registeredAs(device, generation),
                    "unregistered after release");
            GatewayLab.waitUntil(Duration.ofSeconds(2),
                    () -> redis.get(RedisKeys.presence(device)) == null, "presence");
            assertEquals(0, scripted.calls());
            assertFalse(dispatched(id));
            assertTrue(pending(id));
        } finally {
            release.countDown();
        }
    }

    @Test
    void cancelBeforeOnNext() throws Exception {
        String device = "dev-before";
        ManagedChannel channel = track(DeviceStream.netty(GatewayLab.current.grpcPort));
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello(device);
        long generation = stream.awaitHello(5).getSessionGeneration();
        Hook hook = hook(ConnectHooksHolder.BEFORE);
        long sent = commandOnNext();
        String id = xadd(device, generation, "cmd-before");
        try {
            assertTrue(hook.entered.await(5, TimeUnit.SECONDS));
            stream.cancel();
            assertTrue(hook.observed.await(1, TimeUnit.SECONDS));
        } finally {
            hook.release.countDown();
        }
        stream.awaitStatus(5);
        awaitExit(hook);
        assertFalse(dispatched(id));
        assertTrue(pending(id));
        assertEquals(sent, commandOnNext());
    }

    @Test
    void realIsReadyStallsUntilTheClientRequests() throws Exception {
        String transport = stall(false);
        if ("window-open".equals(transport)) {
            transport = stall(true);
        }
        System.out.println("isReady transport=" + transport);
        assertFalse("window-open".equals(transport));
    }

    @Test
    void cancelWhileExecutorBusy() throws Exception {
        GatewayLab.current.stub.ackDelayMs = 2500;
        GatewayLab.current.stub.ackWatchEof = true;
        String device = "dev-busy";
        Hook hook = hook(ConnectHooksHolder.AFTER);
        ManagedChannel channel = track(DeviceStream.netty(GatewayLab.current.grpcPort));
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello(device);
        long generation = stream.awaitHello(5).getSessionGeneration();
        String id = xadd(device, generation, "cmd-busy");
        stream.send(DeviceStream.ack("ack-busy", device, Relay.AckResult.ACK_RESULT_SUCCEEDED, generation));
        HttpStub stub = GatewayLab.current.stub;
        try {
            assertTrue(hook.entered.await(5, TimeUnit.SECONDS), "afterOnNext");
            // The ACK onMessage must be blocked in the delayed POST when the client cancels: that is the busy executor.
            GatewayLab.waitUntil(Duration.ofSeconds(2), () -> stub.ackReceivedNanos > 0, "ack reached the stub");
            long cancelAt = System.nanoTime();
            assertEquals(-1L, stub.ackEofNanos, "ack connection closed before the cancel");
            assertTrue(cancelAt - stub.ackReceivedNanos < Duration.ofMillis(1500).toNanos(), "ack delay nearly over");
            stream.cancel();
            assertTrue(hook.observed.await(1, TimeUnit.SECONDS), "cancelObserved within 1 s of the cancel");
            GatewayLab.waitUntil(Duration.ofSeconds(3), () -> stub.ackEofNanos > 0, "ack eof");
            assertTrue(stub.ackEofNanos > cancelAt, "ack eof came before the cancel");
            assertTrue(stub.ackEofNanos - stub.ackReceivedNanos < Duration.ofMillis(2500).toNanos(),
                    "gateway closed the ACK connection only after the 2.5 s delay");
        } finally {
            hook.release.countDown();
        }
        stream.awaitStatus(5);
        awaitExit(hook);
        assertFalse(dispatched(id));
        assertTrue(pending(id));
    }

    @Test
    void cancelAfterOnNextSkipsDispatched() throws Exception {
        String device = "dev-a";
        Hook hook = hook(ConnectHooksHolder.AFTER);
        ManagedChannel channel = track(DeviceStream.netty(GatewayLab.current.grpcPort));
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello(device);
        long generation = stream.awaitHello(5).getSessionGeneration();
        String id = xadd(device, generation, "cmd-a");
        try {
            assertTrue(hook.entered.await(5, TimeUnit.SECONDS));
            stream.cancel();
            assertTrue(hook.observed.await(1, TimeUnit.SECONDS));
        } finally {
            hook.release.countDown();
        }
        stream.awaitStatus(5);
        awaitExit(hook);
        assertFalse(dispatched(id));
        assertTrue(pending(id));
    }

    @Test
    void cancelAfterDispatchedSkipsAck() throws Exception {
        String device = "dev-b";
        Hook hook = hook(ConnectHooksHolder.DISPATCHED);
        ManagedChannel channel = track(DeviceStream.netty(GatewayLab.current.grpcPort));
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello(device);
        long generation = stream.awaitHello(5).getSessionGeneration();
        String id = xadd(device, generation, "cmd-b");
        int multis;
        try {
            assertTrue(hook.entered.await(5, TimeUnit.SECONDS));
            assertTrue(dispatched(id));
            multis = GatewayLab.current.redisProxy.multiNanos().size();
            stream.cancel();
            assertTrue(hook.observed.await(1, TimeUnit.SECONDS));
        } finally {
            hook.release.countDown();
        }
        stream.awaitStatus(5);
        awaitExit(hook);
        assertEquals(multis, GatewayLab.current.redisProxy.multiNanos().size(), "MULTI after the step 5 read");
        assertTrue(pending(id));
        assertTrue(redis.xrange(streamName()).stream().anyMatch(message -> id.equals(message.getId())));
    }

    @Test
    void dispatchedConflictStaysPending() throws Exception {
        GatewayLab.current.stub.dispatchedStatus = 409;
        GatewayLab.current.stub.dispatchedBody = "{\"error\":\"stale device session\"}\n";
        String device = "dev-409";
        ManagedChannel channel = track(DeviceStream.netty(GatewayLab.current.grpcPort));
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello(device);
        long generation = stream.awaitHello(5).getSessionGeneration();
        String id = xadd(device, generation, "cmd-409");
        Status status = stream.awaitStatus(5);
        assertEquals(Status.Code.UNKNOWN, status.getCode());
        assertEquals("persist DISPATCHED: control-api 409 Conflict: {\"error\":\"stale device session\"}",
                status.getDescription());
        assertTrue(pending(id));
    }

    @Test
    void onNextThrowSkipsDispatched() throws Exception {
        ScriptedOutbound scripted = new ScriptedOutbound();
        scripted.onNextFailure = new IllegalStateException("boom");
        ConnectHooks.factory = server -> scripted;
        GatewayLab.current.stub.fixedGeneration = 4L;
        GatewayLab.current.stub.fixedSessionId = "sess-throw";
        String device = "dev-throw";
        ManagedChannel channel = track(DeviceStream.netty(GatewayLab.current.grpcPort));
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello(device);
        long generation = 4L;
        String id = xadd(device, generation, "cmd-throw");
        Status status = stream.awaitStatus(5);
        assertNotNull(status);
        assertFalse(dispatched(id));
        assertTrue(pending(id));
    }

    @Test
    void frozenDispatchedTimesOut() throws Exception {
        GatewayLab.current.httpProxy.arm("POST", "/dispatched");
        String device = "dev-freeze-d";
        ManagedChannel channel = track(DeviceStream.netty(GatewayLab.current.grpcPort));
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello(device);
        long generation = stream.awaitHello(5).getSessionGeneration();
        long start = System.nanoTime();
        String id = xadd(device, generation, "cmd-fd");
        Status status = stream.awaitStatus(8);
        long elapsed = System.nanoTime() - start;
        assertEquals(Status.Code.UNKNOWN, status.getCode());
        assertTrue(status.getDescription().startsWith("persist DISPATCHED:"));
        assertTrue(elapsed >= Duration.ofMillis(2500).toNanos() && elapsed <= Duration.ofMillis(4500).toNanos(),
                "elapsed ms " + TimeUnit.NANOSECONDS.toMillis(elapsed));
        assertTrue(pending(id));
    }

    @Test
    void ackTimeoutDisconnects() throws Exception {
        GatewayLab.current.httpProxy.arm("POST", "/ack");
        String device = "dev-freeze-a";
        ManagedChannel channel = track(DeviceStream.netty(GatewayLab.current.grpcPort));
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello(device);
        long generation = stream.awaitHello(5).getSessionGeneration();
        long start = System.nanoTime();
        stream.send(DeviceStream.ack("ack-freeze", device, Relay.AckResult.ACK_RESULT_SUCCEEDED, generation));
        Status status = stream.awaitStatus(8);
        long elapsed = System.nanoTime() - start;
        assertEquals(Status.Code.UNKNOWN, status.getCode());
        assertTrue(status.getDescription().startsWith("persist ACK:"));
        assertTrue(elapsed >= Duration.ofMillis(2500).toNanos() && elapsed <= Duration.ofMillis(4500).toNanos(),
                "elapsed ms " + TimeUnit.NANOSECONDS.toMillis(elapsed));
        assertTrue(GatewayLab.current.httpProxy.sawClientEof());
    }

    @Test
    void malformedEntryIsDiscarded() throws Exception {
        String id = redis.xadd(streamName(), Map.of("command", "not-json", "generation", "1"));
        GatewayLab.waitUntil(Duration.ofSeconds(5), () -> !pending(id) && gone(id), "malformed retired");
    }

    @Test
    void txReconnectAcksOnTheReopenedConnection() throws Exception {
        GatewayLab.current.stub.fixedSessionId = "sess-same";
        GatewayLab.current.stub.fixedGeneration = 1L;
        GatewayLab.current.stub.commandStatus = "DISPATCHED";
        String device = "dev-tx";
        ManagedChannel channel = track(DeviceStream.netty(GatewayLab.current.grpcPort));
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello(device);
        stream.awaitHello(5);
        GatewayLab.current.redisProxy.arm();
        String id = xadd(device, 1, "cmd-tx");
        Status status = stream.awaitStatus(20);
        assertEquals(Status.Code.UNKNOWN, status.getCode());
        assertTrue(status.getDescription().startsWith("ack Redis delivery: "), status.getDescription());
        assertTrue(pending(id));
        ManagedChannel again = track(DeviceStream.netty(GatewayLab.current.grpcPort));
        DeviceStream second = DeviceStream.open(again);
        second.hello(device);
        second.awaitHello(5);
        GatewayLab.waitUntil(Duration.ofSeconds(15), () -> !pending(id), "second ack");
        List<Long> multis = GatewayLab.current.redisProxy.multiNanos();
        assertTrue(multis.size() >= 2, "multis " + multis.size());
        List<HttpStub.Hit> posts = GatewayLab.current.stub.hits().stream()
                .filter(hit -> hit.path().endsWith("/cmd-tx/dispatched") && hit.status() / 100 == 2)
                .toList();
        assertTrue(posts.size() >= 2);
        long secondPost = posts.get(1).nano();
        assertTrue(secondPost > multis.get(0), "post " + secondPost + " multis " + multis);
        assertTrue(secondPost < multis.get(multis.size() - 1), "post " + secondPost + " multis " + multis);
        second.cancel();
        second.awaitStatus(5);
    }

    private String stall(boolean nettyLarge) throws Exception {
        String device = nettyLarge ? "dev-window-netty" : "dev-window";
        ManagedChannel channel = nettyLarge ? track(largeWindow()) : inProcessChannel();
        DeviceStream stream = DeviceStream.openLimited(channel, 1);
        stream.hello(device);
        long generation = stream.awaitHello(5).getSessionGeneration();
        long helloCount = ConnectHooks.currentServer.onNextCount();
        List<String> ids = new ArrayList<>();
        int payload = nettyLarge ? 80_000 : 1;
        for (int i = 0; i < 3; i++) {
            ids.add(xadd(device, generation, "cmd-w-" + i + "-" + nettyLarge, payload));
        }
        Thread.sleep(400);
        if (!nettyLarge && ConnectHooks.currentServer.onNextCount() > helloCount) {
            stream.cancel();
            stream.awaitStatus(5);
            return "window-open";
        }
        Thread.sleep(5600);
        assertEquals(helloCount, ConnectHooks.currentServer.onNextCount());
        assertTrue(ids.stream().anyMatch(this::pending));
        assertTrue(ids.stream().anyMatch(id -> !dispatched(id)));
        stream.requestMore(32);
        GatewayLab.waitUntil(Duration.ofSeconds(8), () -> ids.stream().noneMatch(this::pending), "released");
        for (int i = 0; i < ids.size(); i++) {
            if (!pending(ids.get(i))) {
                String commandId = "cmd-w-" + i + "-" + nettyLarge;
                assertTrue(GatewayLab.current.stub.dispatchedCount(commandId) >= 1, commandId);
            }
        }
        stream.cancel();
        stream.awaitStatus(5);
        return nettyLarge ? "netty-65535" : "in-process";
    }

    private ManagedChannel inProcessChannel() throws IOException {
        String name = InProcessServerBuilder.generateName();
        io.grpc.Server server = InProcessServerBuilder.forName(name).directExecutor().addService(connect).build().start();
        inProcess.add(server);
        ManagedChannel channel = InProcessChannelBuilder.forName(name).directExecutor().build();
        channels.add(channel);
        return channel;
    }

    private ManagedChannel largeWindow() {
        return NettyChannelBuilder.forAddress("127.0.0.1", GatewayLab.current.grpcPort)
                .usePlaintext()
                .flowControlWindow(65535)
                .build();
    }

    private ManagedChannel track(ManagedChannel channel) {
        channels.add(channel);
        return channel;
    }

    private String xadd(String device, long generation, String commandId) {
        return xadd(device, generation, commandId, 1);
    }

    private String xadd(String device, long generation, String commandId, int payloadChars) {
        String payload = payloadChars <= 1 ? "{}" : "{\"blob\":\"" + "x".repeat(payloadChars) + "\"}";
        String command = HttpStub.commandJson(commandId, "ACCEPTED")
                .replace("\"device_id\":\"vacuum-absent\"", "\"device_id\":\"" + device + "\"")
                .replace("\"payload\":{}", "\"payload\":" + payload);
        return redis.xadd(streamName(), Map.of(
                "delivery_id", "d-" + commandId,
                "attempt", "1",
                "command_id", commandId,
                "command", command,
                "generation", Long.toString(generation)));
    }

    /** One lookup per check: a second lookup could observe the server's concurrent remove in between. */
    private boolean registeredAs(String device, long generation) {
        var connection = registry.lookup(device);
        return connection != null && connection.generation() == generation;
    }

    private boolean pending(String id) {
        return redis.pending(streamName(), RedisKeys.DELIVERY_GROUP).stream().anyMatch(row -> id.equals(row.getId()));
    }

    private boolean gone(String id) {
        return redis.xrange(streamName()).stream().noneMatch(message -> id.equals(message.getId()));
    }

    private boolean dispatched(String id) {
        return GatewayLab.current.stub.dispatchedCount(commandIdOf(id)) > 0
                || GatewayLab.current.stub.hits().stream().anyMatch(hit -> hit.path().contains("/" + id + "/dispatched"));
    }

    private String commandIdOf(String redisId) {
        return redis.xrange(streamName()).stream()
                .filter(message -> redisId.equals(message.getId()))
                .map(message -> message.getBody().get("command_id"))
                .findFirst()
                .orElse(redisId);
    }

    private String streamName() {
        return RedisKeys.gatewayCommands(environment.gatewayId());
    }

    private static long generationOf(String presence) {
        int at = presence.lastIndexOf("\"generation\":");
        String rest = presence.substring(at + "\"generation\":".length()).trim();
        int end = 0;
        while (end < rest.length() && rest.charAt(end) >= '0' && rest.charAt(end) <= '9') {
            end++;
        }
        return Long.parseLong(rest.substring(0, end));
    }

    private long commandOnNext() {
        return ConnectHooks.currentServer == null ? 0 : ConnectHooks.currentServer.onNextCount();
    }

    private Hook hook(ConnectHooksHolder which) {
        Hook hook = new Hook();
        ConnectHooks.cancelObserved = () -> hook.observed.countDown();
        ConnectHooks.beforeExitCleanup = () -> hook.exited.countDown();
        Runnable body = () -> {
            hook.entered.countDown();
            try {
                hook.release.await();
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            }
        };
        switch (which) {
            case BEFORE -> ConnectHooks.beforeOnNext = body;
            case AFTER -> ConnectHooks.afterOnNext = body;
            case DISPATCHED -> ConnectHooks.afterDispatched = body;
        }
        return hook;
    }

    private enum ConnectHooksHolder { BEFORE, AFTER, DISPATCHED }

    private static final class Hook {
        final CountDownLatch entered = new CountDownLatch(1);
        final CountDownLatch release = new CountDownLatch(1);
        final CountDownLatch observed = new CountDownLatch(1);
        /** The server session left its send loop: every step 4 and step 5 side effect has happened or never will. */
        final CountDownLatch exited = new CountDownLatch(1);
    }

    /** The client's own status arrives at cancel time. Assertions wait for the server session to finish instead. */
    private static void awaitExit(Hook hook) throws InterruptedException {
        assertTrue(hook.exited.await(5, TimeUnit.SECONDS), "server session did not reach cleanup");
    }
}
