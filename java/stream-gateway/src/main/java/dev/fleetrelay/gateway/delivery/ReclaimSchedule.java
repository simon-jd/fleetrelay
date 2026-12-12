package dev.fleetrelay.gateway.delivery;

import dev.fleetrelay.relay.DeviceConnection;
import dev.fleetrelay.relay.Registry;
import dev.fleetrelay.relay.RoutedCommand;
import dev.fleetrelay.runtime.Ctx;
import io.lettuce.core.StreamMessage;
import java.time.Duration;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.WeakHashMap;
import java.util.concurrent.locks.ReentrantLock;
import java.util.function.Consumer;
import java.util.function.Supplier;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * {@code XAUTOCLAIM} on its own schedule, so the delivery loop reads again as soon as it has routed a reply. The
 * thread {@code delivery-reclaim-<id>} is virtual in both thread modes. It starts a claim every {@link #PERIOD}, or at
 * once after a full reply.
 *
 * <p>Both threads route a whole reply under one lock, so the entries of two replies never mix. The lock is never held
 * during a call to Redis or control-api: those run after the reply is routed.
 *
 * <p>An entry that one thread has handed to a device connection is not handed to the same connection by the other:
 * <ul>
 *   <li>Each connection keeps the ids of its last deliveries, as many as it can hold without an {@code XACK}. While a
 *       claim is under way no id is dropped, so an entry acknowledged before the claim's reply is routed is still
 *       known.
 *   <li>A read replies only with entries that Redis never delivered before. Such an entry can be claimed only when the
 *       reply is routed more than 3 s late, and then the claim came after this read began. The ids claimed since then
 *       are skipped in the reply.
 * </ul>
 * A skipped entry stays in the pending list until its {@code XACK}, or until the connection is gone and a later claim
 * finds it.
 */
final class ReclaimSchedule {

    /** JVM system property. Default false: the delivery loop claims after every read. */
    static final String PROPERTY = "fleetrelay.gateway.reclaim-off-read-path";

    /** From the start of one claim to the start of the next. An idle default loop claims every 2 s. */
    static final Duration PERIOD = Duration.ofSeconds(1);

    /** {@code COUNT} of {@code XAUTOCLAIM}. A reply of this size can have left more idle entries behind. */
    private static final int FULL_REPLY = 32;

    /** A full connection buffer plus the command its sender holds. */
    private static final int UNACKNOWLEDGED = DeviceConnection.COMMAND_BUFFER + 1;

    private static final Logger log = LoggerFactory.getLogger(ReclaimSchedule.class);

    /** Routes one entry through the given offer and passes its Redis and control-api calls to the consumer. */
    @FunctionalInterface
    interface Route {
        void accept(StreamMessage<String, String> message, DeliveryLoop.Offer offer, Consumer<Runnable> afterwards);
    }

    private final Registry registry;
    private final Supplier<List<StreamMessage<String, String>>> readGroup;
    private final Supplier<List<StreamMessage<String, String>>> autoClaim;
    private final Route route;

    private final ReentrantLock routing = new ReentrantLock();
    // Guarded by routing.
    private final Map<DeviceConnection, ArrayDeque<String>> delivered = new WeakHashMap<>();
    private final Set<String> claimedSinceRead = new HashSet<>();
    private boolean claiming;

    ReclaimSchedule(Registry registry, Supplier<List<StreamMessage<String, String>>> readGroup,
            Supplier<List<StreamMessage<String, String>>> autoClaim, Route route) {
        this.registry = registry;
        this.readGroup = readGroup;
        this.autoClaim = autoClaim;
        this.route = route;
    }

    void start(Ctx root, String threadName) {
        Thread.ofVirtual().name(threadName).start(() -> run(root));
    }

    private void run(Ctx root) {
        while (root.err() == null) {
            long started = System.nanoTime();
            int claimed = 0;
            try {
                claimed = claim();
            } catch (RuntimeException ignored) {
                // Claim errors are ignored, as in the default loop. The next claim starts again at 0-0.
            }
            Duration rest = claimed < FULL_REPLY ? PERIOD.minusNanos(System.nanoTime() - started) : Duration.ZERO;
            if (!DeliveryLoop.pause(root, rest)) {
                return;
            }
        }
    }

    /** One {@code XREADGROUP} and its reply. Redis errors reach the caller. */
    void read() {
        routing.lock();
        try {
            claimedSinceRead.clear();
        } finally {
            routing.unlock();
        }
        route(readGroup.get(), false);
    }

    private int claim() {
        setClaiming(true);
        try {
            List<StreamMessage<String, String>> reply = autoClaim.get();
            route(reply, true);
            return reply.size();
        } finally {
            setClaiming(false);
        }
    }

    private void setClaiming(boolean value) {
        routing.lock();
        try {
            claiming = value;
        } finally {
            routing.unlock();
        }
    }

    private void route(List<StreamMessage<String, String>> reply, boolean claimed) {
        List<Runnable> afterwards = new ArrayList<>();
        routing.lock();
        try {
            DeliveryLoop.routeEach(reply, message -> {
                if (claimed) {
                    claimedSinceRead.add(message.getId());
                } else if (claimedSinceRead.contains(message.getId())) {
                    return;
                }
                route.accept(message, this::offer, afterwards::add);
            });
            if (claimed) {
                claiming = false;
            }
        } finally {
            routing.unlock();
        }
        for (Runnable call : afterwards) {
            try {
                call.run();
            } catch (RuntimeException | StackOverflowError failure) {
                log.warn("delivery remains pending: {}", failure.toString());
            }
        }
    }

    private void offer(String deviceId, long generation, RoutedCommand command) {
        String id = command.redisMessageId();
        ArrayDeque<String> known = delivered.get(registry.lookup(deviceId));
        if (known != null && known.contains(id)) {
            return;
        }
        registry.route(deviceId, generation, command);
        // A device never gets the same generation twice, so this is the connection that took the command.
        DeviceConnection connection = registry.lookup(deviceId);
        if (connection == null || connection.generation() != generation) {
            return;
        }
        known = delivered.computeIfAbsent(connection, added -> new ArrayDeque<>());
        known.addLast(id);
        while (!claiming && known.size() > UNACKNOWLEDGED) {
            known.removeFirst();
        }
    }
}
