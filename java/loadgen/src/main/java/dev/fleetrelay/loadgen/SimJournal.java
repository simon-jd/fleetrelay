package dev.fleetrelay.loadgen;

import fleetrelay.v1.Relay;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.Instant;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.Map;
import java.util.concurrent.locks.ReentrantLock;

/**
 * In-memory {@code deviceState.execute} from {@code cmd/device-sim/journal.go}. The journal is not written to disk
 * (the simulator's empty {@code DEVICE_JOURNAL_PATH}). The lock is held across the adapter delay, as
 * {@code journal.go:139-184} holds {@code s.mu} across the timer.
 *
 * <p>Order matches {@code journal.go:149-185}: invalid command, stale session, fingerprint cache, stale lease,
 * stale sequence, expiry, capacity, then the delay and {@code ACK_RESULT_SUCCEEDED} with detail
 * {@code executed by deterministic simulator}. A cache hit ({@code journal.go:159-164}) returns the cached result
 * without another delay.
 */
final class SimJournal {

    static final int MAX_ENTRIES = 10_000; // journal.go:21
    static final String SUCCEEDED_DETAIL = "executed by deterministic simulator"; // journal.go:185

    /** Protobuf timestamp seconds bounds used by {@code timestamppb.CheckValid}. */
    private static final long MIN_SECONDS = -62_135_596_800L;
    private static final long MAX_SECONDS = 253_402_300_799L;

    record Execution(Relay.CommandAck ack, Throwable failure) {}

    private record Cached(int result, String detail, String fingerprint, long sequence, long leaseEpoch) {}

    private final ReentrantLock lock = new ReentrantLock();
    private final String deviceId;
    private final Map<String, Cached> executed = new HashMap<>();
    private long lastSequence;
    private long leaseEpoch;

    SimJournal(String deviceId) {
        this.deviceId = deviceId;
    }

    Execution execute(long generation, Relay.Command c, int delayMs) {
        lock.lock();
        try {
            // journal.go:144
            Relay.CommandAck.Builder ack = Relay.CommandAck.newBuilder()
                    .setCommandId(c.getCommandId())
                    .setDeviceId(deviceId)
                    .setSessionGeneration(generation)
                    .setLeaseEpoch(c.getLeaseEpoch())
                    .setDeviceSequence(c.getDeviceSequence());
            if (c.getCommandId().isEmpty() || c.getDeviceSequence() == 0 || c.getLeaseEpoch() == 0
                    || !c.hasExpiresAt() || !validTimestamp(c.getExpiresAt())) {
                return reject(ack, "invalid_command"); // journal.go:149-150
            }
            if (c.getSessionGeneration() != generation) {
                return reject(ack, "stale_session"); // journal.go:152-153
            }
            String fingerprint = fingerprint(c); // journal.go:123-132 zeroes session_generation
            Cached cached = executed.get(c.getCommandId());
            if (cached != null) {
                if (!cached.fingerprint.equals(fingerprint)) {
                    return reject(ack, "command_fingerprint_conflict");
                }
                ack.setResultValue(cached.result).setDetail(cached.detail);
                return new Execution(ack.build(), null);
            }
            if (Long.compareUnsigned(c.getLeaseEpoch(), leaseEpoch) < 0) {
                return reject(ack, "stale_lease"); // journal.go:166-167
            }
            if (Long.compareUnsigned(c.getDeviceSequence(), lastSequence) <= 0) {
                return reject(ack, "stale_sequence"); // journal.go:169-170
            }
            Instant expires = Instant.ofEpochSecond(c.getExpiresAt().getSeconds(), c.getExpiresAt().getNanos());
            if (!expires.isAfter(Instant.now())) {
                return reject(ack, "expired"); // journal.go:172-173
            }
            if (executed.size() >= MAX_ENTRIES) {
                return new Execution(null, new IllegalStateException("simulator journal capacity reached"));
            }
            if (delayMs > 0) {
                try {
                    Thread.sleep(delayMs);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    return new Execution(null, e);
                }
                if (Thread.currentThread().isInterrupted()) {
                    return new Execution(null, new InterruptedException("interrupted"));
                }
            }
            ack.setResult(Relay.AckResult.ACK_RESULT_SUCCEEDED).setDetail(SUCCEEDED_DETAIL);
            executed.put(c.getCommandId(), new Cached(Relay.AckResult.ACK_RESULT_SUCCEEDED.getNumber(),
                    SUCCEEDED_DETAIL, fingerprint, c.getDeviceSequence(), c.getLeaseEpoch()));
            lastSequence = c.getDeviceSequence();
            leaseEpoch = c.getLeaseEpoch();
            return new Execution(ack.build(), null);
        } finally {
            lock.unlock();
        }
    }

    private static Execution reject(Relay.CommandAck.Builder ack, String detail) {
        ack.setResult(Relay.AckResult.ACK_RESULT_REJECTED).setDetail(detail);
        return new Execution(ack.build(), null);
    }

    private static boolean validTimestamp(com.google.protobuf.Timestamp ts) {
        return ts.getSeconds() >= MIN_SECONDS && ts.getSeconds() <= MAX_SECONDS
                && ts.getNanos() >= 0 && ts.getNanos() < 1_000_000_000;
    }

    /** SHA-256 of the command with {@code session_generation} cleared. Stable for one parsed message. */
    private static String fingerprint(Relay.Command c) {
        try {
            Relay.Command stable = c.toBuilder().setSessionGeneration(0).build();
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(stable.toByteArray());
            return HexFormat.of().formatHex(digest);
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }
}
