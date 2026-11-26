package dev.fleetrelay.core.memory;

import dev.fleetrelay.core.ControlException;
import dev.fleetrelay.core.ErrorKind;
import dev.fleetrelay.core.Store;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.json.GoTime;
import dev.fleetrelay.core.model.Ack;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandAttempt;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.core.model.CreateCommandRequest;
import dev.fleetrelay.core.model.CreateResult;
import dev.fleetrelay.core.model.DeadlineResolution;
import dev.fleetrelay.core.model.Delivery;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.PrepareResult;
import dev.fleetrelay.core.model.StateResult;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.core.model.DispatchReceipt;
import dev.fleetrelay.core.model.Lease;
import dev.fleetrelay.core.model.OutboxItem;
import dev.fleetrelay.core.model.RetryCandidate;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

/**
 * Port of {@code internal/control/memory/store.go}: a deterministic, concurrency-safe reference implementation used by
 * unit tests and single-process demos. Production uses the PostgreSQL store.
 *
 * <p>Differences from Go: maps iterate in insertion order (Go's are randomised), and the sorts are stable, so ties in
 * {@link #claimOutbox} and {@link #listRetryCandidates} come back in insertion order. Where Go returns a value
 * together with an error, Java throws and the value is not available.
 */
public final class MemoryStore implements Store {

    private static final Lease NO_LEASE = new Lease(null, null, null, 0, null, null);

    private final Map<String, Device> devices = new LinkedHashMap<>();
    private final Map<String, DeviceSession> sessions = new LinkedHashMap<>();
    private final Map<String, Long> currentGen = new HashMap<>();
    private final Map<String, Lease> leases = new LinkedHashMap<>();
    private final Map<String, String> leaseByDev = new HashMap<>();
    private final Map<String, Long> leaseEpoch = new HashMap<>();
    private final Map<String, Command> commands = new LinkedHashMap<>();
    private final Map<String, String> idempotency = new HashMap<>();
    private final Map<String, Long> sequence = new HashMap<>();
    private final Map<String, List<CommandAttempt>> attempts = new LinkedHashMap<>();
    private final Map<String, OutboxItem> outbox = new LinkedHashMap<>();
    private final Set<String> published = new HashSet<>();

    @Override
    public void ping() {}

    @Override
    public synchronized List<Device> listDevices() {
        List<Device> out = new ArrayList<>(devices.values());
        out.sort(Comparator.comparing(Device::id));
        return out;
    }

    private void appendOutbox(String kind, String aggregate, Object value, Instant now) {
        String id = UUID.randomUUID().toString();
        outbox.put(id, new OutboxItem(id, aggregate, kind, GoJson.write(value), GoTime.utc(now), 0));
    }

    private long gen(String deviceId) {
        return currentGen.getOrDefault(deviceId, 0L);
    }

    private List<CommandAttempt> attemptsOf(String commandId) {
        return attempts.getOrDefault(commandId, List.of());
    }

    @Override
    public synchronized DeviceSession registerSession(Device d, String gatewayId, Instant now) {
        long g = gen(d.id()) + 1;
        currentGen.put(d.id(), g);
        devices.put(d.id(), d.withLastSeenAt(now));
        DeviceSession sess = new DeviceSession(UUID.randomUUID().toString(), d.id(), gatewayId, g, GoTime.utc(now));
        sessions.put(sess.id(), sess);
        appendOutbox("device.session.started", d.id(), sess, now);
        return sess;
    }

    @Override
    public synchronized Lease acquireLease(String deviceId, String operatorId, Duration ttl, Instant now) {
        if (!devices.containsKey(deviceId)) {
            throw ControlException.of(ErrorKind.NOT_FOUND);
        }
        String id = leaseByDev.getOrDefault(deviceId, "");
        if (!id.isEmpty()) {
            Lease old = leases.getOrDefault(id, NO_LEASE);
            if (old.active(now)) {
                if (old.operatorId().equals(operatorId)) {
                    return old;
                }
                throw ControlException.of(ErrorKind.CONFLICT);
            }
            leases.put(id, old.withStatus(Lease.EXPIRED));
        }
        long epoch = leaseEpoch.getOrDefault(deviceId, 0L) + 1;
        leaseEpoch.put(deviceId, epoch);
        Lease l = new Lease(UUID.randomUUID().toString(), deviceId, operatorId, epoch, GoTime.utc(now.plus(ttl)),
                Lease.ACTIVE);
        leases.put(l.id(), l);
        leaseByDev.put(deviceId, l.id());
        appendOutbox("lease.changed", deviceId, l, now);
        return l;
    }

    @Override
    public synchronized Lease renewLease(String leaseId, String operatorId, Duration ttl, Instant now) {
        Lease l = leases.get(leaseId);
        if (l == null) {
            throw ControlException.of(ErrorKind.NOT_FOUND);
        }
        if (!l.operatorId().equals(operatorId) || !l.active(now)) {
            throw ControlException.of(ErrorKind.STALE_LEASE);
        }
        l = l.withExpiresAt(now.plus(ttl));
        leases.put(leaseId, l);
        appendOutbox("lease.changed", l.deviceId(), l, now);
        return l;
    }

    @Override
    public synchronized Lease releaseLease(String leaseId, String operatorId, Instant now) {
        Lease l = leases.get(leaseId);
        if (l == null) {
            throw ControlException.of(ErrorKind.NOT_FOUND);
        }
        if (!l.operatorId().equals(operatorId) || !Lease.ACTIVE.equals(l.status())) {
            throw ControlException.of(ErrorKind.STALE_LEASE);
        }
        l = l.withStatus(Lease.RELEASED).withExpiresAt(now);
        leases.put(leaseId, l);
        appendOutbox("lease.changed", l.deviceId(), l, now);
        return l;
    }

    @Override
    public synchronized CreateResult createCommand(CreateCommandRequest req, Instant now) {
        String key = req.operatorId() + "\u0000" + req.deviceId() + "\u0000" + req.idempotencyKey();
        String existing = idempotency.getOrDefault(key, "");
        if (!existing.isEmpty()) {
            return new CreateResult(commands.get(existing), true);
        }
        Lease l = leases.get(req.leaseId());
        if (l == null || !l.deviceId().equals(req.deviceId()) || !l.operatorId().equals(req.operatorId())
                || !l.active(now)) {
            throw ControlException.of(ErrorKind.STALE_LEASE);
        }
        Device d = devices.get(req.deviceId());
        boolean found = d != null && d.capabilities() != null && d.capabilities().contains(req.type());
        if (!found) {
            throw ControlException.wrap(ErrorKind.INVALID, "unsupported capability " + req.type());
        }
        long seq = sequence.getOrDefault(req.deviceId(), 0L) + 1;
        sequence.put(req.deviceId(), seq);
        Command c = new Command(UUID.randomUUID().toString(), req.idempotencyKey(), req.operatorId(), req.deviceId(),
                seq, l.id(), l.epoch(), req.type(), req.payload(), req.policy(), req.expiresAt(),
                CommandStatus.PENDING_TRANSPORT, "", GoTime.utc(now), GoTime.utc(now));
        commands.put(c.id(), c);
        idempotency.put(key, c.id());
        appendOutbox("command.created", c.id(), c, now);
        return new CreateResult(c, false);
    }

    @Override
    public synchronized Command getCommand(String id) {
        Command c = commands.get(id);
        if (c == null) {
            throw ControlException.of(ErrorKind.NOT_FOUND);
        }
        return c;
    }

    @Override
    public synchronized StateResult transitionCommand(String id, CommandStatus to, String detail, Instant now) {
        Command c = commands.get(id);
        if (c == null) {
            throw ControlException.of(ErrorKind.NOT_FOUND);
        }
        if (c.status() == to) {
            return new StateResult(c, true);
        }
        CommandStatus.validateTransition(c.status(), to);
        // Quirk kept from Go: the memory store also checks expiry for SUCCEEDED; PostgreSQL only for DISPATCHED.
        if ((to == CommandStatus.DISPATCHED || to == CommandStatus.SUCCEEDED) && !c.expiresAt().isAfter(now)) {
            throw ControlException.of(ErrorKind.EXPIRED);
        }
        c = c.withStatus(to, detail, now);
        commands.put(id, c);
        appendOutbox("command.status", id, c, now);
        return new StateResult(c, false);
    }

    @Override
    public synchronized StateResult markDispatched(DispatchReceipt receipt, Instant now) {
        Command c = commands.get(receipt.commandId());
        if (c == null) {
            throw ControlException.of(ErrorKind.NOT_FOUND);
        }
        if (!c.deviceId().equals(receipt.deviceId()) || gen(c.deviceId()) != receipt.sessionGeneration()) {
            throw ControlException.of(ErrorKind.STALE_SESSION);
        }
        List<CommandAttempt> as = attemptsOf(c.id());
        if (as.isEmpty()) {
            throw ControlException.of(ErrorKind.INVALID_STATE);
        }
        CommandAttempt a = as.getLast();
        if (!a.targetGatewayId().equals(receipt.gatewayId())
                || a.targetSessionGeneration() != receipt.sessionGeneration()) {
            throw ControlException.of(ErrorKind.STALE_SESSION);
        }
        if (c.status() == CommandStatus.DISPATCHED || c.status() == CommandStatus.SUCCEEDED
                || c.status() == CommandStatus.FAILED) {
            return new StateResult(c, true);
        }
        if (!c.expiresAt().isAfter(now)) {
            throw ControlException.of(ErrorKind.EXPIRED);
        }
        CommandStatus.validateTransition(c.status(), CommandStatus.DISPATCHED);
        c = c.withStatus(CommandStatus.DISPATCHED, now);
        commands.put(c.id(), c);
        appendOutbox("command.status", c.id(), c, now);
        return new StateResult(c, false);
    }

    @Override
    public synchronized StateResult acknowledge(Ack ack, Instant now) {
        Command c = commands.get(ack.commandId());
        if (c == null) {
            throw ControlException.of(ErrorKind.NOT_FOUND);
        }
        if (!c.deviceId().equals(ack.deviceId()) || c.leaseEpoch() != ack.leaseEpoch()
                || c.deviceSequence() != ack.deviceSequence()) {
            throw ControlException.of(ErrorKind.INVALID);
        }
        if (gen(c.deviceId()) != ack.sessionGeneration()) {
            throw ControlException.of(ErrorKind.STALE_SESSION);
        }
        List<CommandAttempt> as = attemptsOf(c.id());
        if (as.isEmpty()) {
            throw ControlException.of(ErrorKind.INVALID_STATE);
        }
        CommandAttempt a = as.getLast();
        if (!a.targetGatewayId().equals(ack.gatewayId()) || a.targetSessionGeneration() != ack.sessionGeneration()) {
            throw ControlException.of(ErrorKind.STALE_SESSION);
        }
        CommandStatus result = ack.status();
        if (c.status().name().equals(ack.result())) {
            return new StateResult(c, true);
        }
        if (c.status() == CommandStatus.SUCCEEDED || c.status() == CommandStatus.FAILED) {
            throw ControlException.of(ErrorKind.ACK_CONFLICT);
        }
        if (c.status() != CommandStatus.PENDING_TRANSPORT) {
            if (!CommandStatus.canTransition(c.status(), result)) {
                throw ControlException.wrap(ErrorKind.INVALID_STATE, c.status() + " -> " + ack.result());
            }
        } else if (!c.expiresAt().isAfter(now)) {
            throw ControlException.of(ErrorKind.EXPIRED);
        }
        if (result != CommandStatus.SUCCEEDED && result != CommandStatus.FAILED) {
            throw ControlException.of(ErrorKind.INVALID);
        }
        c = c.withStatus(result, ack.detail(), now);
        commands.put(c.id(), c);
        appendOutbox("command.status", c.id(), c, now);
        return new StateResult(c, false);
    }

    @Override
    public synchronized CommandAttempt createAttempt(String commandId, String gateway, long generation,
            Instant routed, Instant deadline) {
        if (!deadline.isAfter(routed)) {
            throw ControlException.of(ErrorKind.INVALID);
        }
        Command c = commands.get(commandId);
        if (c == null) {
            throw ControlException.of(ErrorKind.NOT_FOUND);
        }
        if (!c.expiresAt().isAfter(routed)) {
            throw ControlException.of(ErrorKind.EXPIRED);
        }
        Lease l = leases.getOrDefault(c.leaseId(), NO_LEASE);
        if (!l.active(routed) || l.epoch() != c.leaseEpoch()) {
            throw ControlException.of(ErrorKind.STALE_LEASE);
        }
        if (c.status() != CommandStatus.PENDING_TRANSPORT && c.status() != CommandStatus.DISPATCHED) {
            throw ControlException.of(ErrorKind.INVALID_STATE);
        }
        if (gen(c.deviceId()) != generation) {
            throw ControlException.of(ErrorKind.STALE_SESSION);
        }
        boolean matchedGateway = false;
        for (DeviceSession sess : sessions.values()) {
            if (sess.deviceId().equals(c.deviceId()) && sess.generation() == generation
                    && sess.gatewayId().equals(gateway)) {
                matchedGateway = true;
                break;
            }
        }
        if (!matchedGateway) {
            throw ControlException.of(ErrorKind.STALE_SESSION);
        }
        for (Command other : commands.values()) {
            if (other.deviceId().equals(c.deviceId()) && !other.id().equals(c.id())
                    && !other.status().terminalForOrdering() && other.deviceSequence() < c.deviceSequence()) {
                throw ControlException.of(ErrorKind.CONFLICT);
            }
        }
        for (CommandAttempt a : attemptsOf(commandId)) {
            if (a.deadline().isAfter(routed)) {
                throw ControlException.of(ErrorKind.CONFLICT);
            }
        }
        if (deliveryPending(commandId)) {
            throw ControlException.of(ErrorKind.CONFLICT);
        }
        List<CommandAttempt> list = new ArrayList<>(attemptsOf(commandId));
        CommandAttempt a = new CommandAttempt(commandId, list.size() + 1, gateway, generation, GoTime.utc(routed),
                GoTime.utc(deadline));
        list.add(a);
        attempts.put(commandId, list);
        appendOutbox("command.delivery", commandId, new Delivery(c, a), routed);
        for (Map.Entry<String, OutboxItem> e : outbox.entrySet()) {
            if (e.getValue().aggregateId().equals(commandId) && e.getValue().kind().equals("command.created")) {
                published.add(e.getKey());
            }
        }
        return a;
    }

    // Caller holds the monitor.
    private boolean deliveryPending(String commandId) {
        for (Map.Entry<String, OutboxItem> e : outbox.entrySet()) {
            OutboxItem item = e.getValue();
            if (item.aggregateId().equals(commandId) && item.kind().equals("command.delivery")
                    && !published.contains(e.getKey())) {
                return true;
            }
        }
        return false;
    }

    @Override
    public synchronized PrepareResult prepareOutboxCommand(String id, Instant now) {
        Command c = commands.get(id);
        if (c == null) {
            throw ControlException.of(ErrorKind.NOT_FOUND);
        }
        if (c.status() != CommandStatus.PENDING_TRANSPORT || !attemptsOf(id).isEmpty()) {
            return new PrepareResult(c, true);
        }
        CommandStatus to = null;
        if (!c.expiresAt().isAfter(now)) {
            to = CommandStatus.EXPIRED;
        } else {
            Lease l = leases.getOrDefault(c.leaseId(), NO_LEASE);
            if (!l.active(now) || l.epoch() != c.leaseEpoch()) {
                to = CommandStatus.CANCELLED;
            }
        }
        if (to == null) {
            return new PrepareResult(c, false);
        }
        c = c.withStatus(to, now);
        commands.put(id, c);
        appendOutbox("command.status", id, c, now);
        return new PrepareResult(c, true);
    }

    @Override
    public synchronized List<RetryCandidate> listRetryCandidates(Instant now, int limit) {
        List<RetryCandidate> out = new ArrayList<>();
        for (Map.Entry<String, List<CommandAttempt>> e : attempts.entrySet()) {
            List<CommandAttempt> as = e.getValue();
            if (as.isEmpty()) {
                continue;
            }
            Command c = commands.get(e.getKey());
            CommandAttempt last = as.getLast();
            if ((c.status() == CommandStatus.PENDING_TRANSPORT || c.status() == CommandStatus.DISPATCHED)
                    && !last.deadline().isAfter(now)
                    && (!c.expiresAt().isAfter(now) || !deliveryPending(e.getKey()))) {
                out.add(new RetryCandidate(c, last, as.size()));
            }
        }
        out.sort(Comparator.comparing(r -> r.lastAttempt().deadline()));
        if (limit > 0 && out.size() > limit) {
            out = new ArrayList<>(out.subList(0, limit));
        }
        return out;
    }

    @Override
    public synchronized DeadlineResolution resolveAttemptDeadline(String id, int maxAttempts, Instant now) {
        Command c = commands.get(id);
        if (c == null) {
            throw ControlException.of(ErrorKind.NOT_FOUND);
        }
        List<CommandAttempt> as = attemptsOf(id);
        if (c.expiresAt().isAfter(now)
                && (deliveryPending(id) || (!as.isEmpty() && as.getLast().deadline().isAfter(now)))) {
            return new DeadlineResolution(c, false);
        }
        CommandStatus to = null;
        if (c.status() == CommandStatus.PENDING_TRANSPORT && !c.expiresAt().isAfter(now)) {
            to = CommandStatus.EXPIRED;
        }
        if (c.status() == CommandStatus.DISPATCHED
                && (!c.expiresAt().isAfter(now) || Integer.compareUnsigned(as.size(), maxAttempts) >= 0)) {
            to = CommandStatus.ACK_TIMEOUT;
        }
        if (to == null) {
            return new DeadlineResolution(c, false);
        }
        CommandStatus.validateTransition(c.status(), to);
        c = c.withStatus(to, now);
        commands.put(id, c);
        appendOutbox("command.status", id, c, now);
        return new DeadlineResolution(c, true);
    }

    @Override
    public synchronized List<OutboxItem> claimOutbox(int limit) {
        List<OutboxItem> result = new ArrayList<>();
        for (Map.Entry<String, OutboxItem> e : outbox.entrySet()) {
            if (!published.contains(e.getKey())) {
                result.add(e.getValue());
            }
        }
        result.sort(Comparator.comparing(OutboxItem::createdAt));
        if (limit > 0 && result.size() > limit) {
            result = new ArrayList<>(result.subList(0, limit));
        }
        return result;
    }

    @Override
    public synchronized void markOutboxPublished(String id, Instant now) {
        OutboxItem item = outbox.get(id);
        if (item == null || published.contains(id)) {
            throw ControlException.of(ErrorKind.NOT_FOUND);
        }
        if (item.kind().equals("command.delivery")) {
            Delivery d = GoJson.read(item.payload(), Delivery.class);
            List<CommandAttempt> as = attempts.get(d.command().id());
            if (as != null) {
                Duration budget = Duration.between(d.attempt().routedAt().toInstant(), d.attempt().deadline().toInstant());
                for (int i = 0; i < as.size(); i++) {
                    if (as.get(i).attempt() == d.attempt().attempt()) {
                        as.set(i, as.get(i).withDeadline(now.plus(budget)));
                    }
                }
            }
        }
        published.add(id);
    }
}
