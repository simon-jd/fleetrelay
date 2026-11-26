package dev.fleetrelay.relay;

import java.util.Map;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.locks.Condition;
import java.util.concurrent.locks.ReentrantLock;

/**
 * Port of {@code internal/relay/outbound.go}. Reliable control frames stay in a bounded queue. Telemetry is
 * coalesced per device and topic, and a drain hands the whole map to the caller.
 *
 * <p>Reliable pushes call {@link ArrayBlockingQueue#offer} and never block. A full queue throws
 * {@link SlowConsumerException} with Go's text ({@code select} with {@code default}). Offer and removal share one
 * lock so the high-water mark is the size after a successful offer, before any other thread can remove that item.
 *
 * <p>Telemetry puts and drains share one {@link ReentrantLock}, matching Go's {@code sync.Mutex}. Drain swaps in a
 * new {@link ConcurrentHashMap} and returns the previous one. A put cannot land in a map that has already been
 * handed out. Values are copied on the way in, like {@code append([]byte(nil), v...)}.
 */
public final class Outbound {

    private final ArrayBlockingQueue<byte[]> reliable;
    private final ReentrantLock reliableLock = new ReentrantLock();
    private final Condition reliableNotEmpty = reliableLock.newCondition();
    private int reliableHighWater;
    private final ReentrantLock telemetryLock = new ReentrantLock();
    private ConcurrentHashMap<String, byte[]> telemetry = new ConcurrentHashMap<>();

    /** {@code NewOutbound(capacity)}. A capacity below 1 becomes 1. */
    public Outbound(int capacity) {
        this.reliable = new ArrayBlockingQueue<>(Math.max(capacity, 1));
    }

    /** {@code PushReliable}: enqueue a copy of {@code v}, or throw {@link SlowConsumerException} when full. */
    public void pushReliable(byte[] v) {
        byte[] copy = v.clone();
        reliableLock.lock();
        try {
            if (!reliable.offer(copy)) {
                throw new SlowConsumerException();
            }
            int n = reliable.size();
            if (n > reliableHighWater) {
                reliableHighWater = n;
            }
            reliableNotEmpty.signal();
        } finally {
            reliableLock.unlock();
        }
    }

    /** Blocking receive on {@code Reliable()}. */
    public byte[] takeReliable() throws InterruptedException {
        reliableLock.lock();
        try {
            byte[] v = reliable.poll();
            while (v == null) {
                reliableNotEmpty.await();
                v = reliable.poll();
            }
            return v;
        } finally {
            reliableLock.unlock();
        }
    }

    /** Non-blocking receive. {@code null} when the queue is empty. */
    public byte[] pollReliable() {
        reliableLock.lock();
        try {
            return reliable.poll();
        } finally {
            reliableLock.unlock();
        }
    }

    /** Receive with a timeout. {@code null} when nothing arrived in time. A non-positive timeout does not wait. */
    public byte[] pollReliable(long timeout, TimeUnit unit) throws InterruptedException {
        reliableLock.lock();
        try {
            byte[] v = reliable.poll();
            if (v != null || timeout <= 0) {
                return v;
            }
            long nanos = unit.toNanos(timeout);
            while (v == null && nanos > 0) {
                nanos = reliableNotEmpty.awaitNanos(nanos);
                v = reliable.poll();
            }
            return v;
        } finally {
            reliableLock.unlock();
        }
    }

    /** {@code len(q.reliable)}. */
    public int reliableSize() {
        reliableLock.lock();
        try {
            return reliable.size();
        } finally {
            reliableLock.unlock();
        }
    }

    /**
     * Largest {@code len(q.reliable)} observed in the same critical section as a successful {@code offer}, before a
     * removal can run. The queue is constructed at its capacity, so this stays at or below that capacity.
     */
    public int reliableHighWater() {
        reliableLock.lock();
        try {
            return reliableHighWater;
        } finally {
            reliableLock.unlock();
        }
    }

    /** {@code PutTelemetry}. The latest value for the device and topic wins. */
    public void putTelemetry(String device, String topic, byte[] v) {
        byte[] copy = v.clone();
        telemetryLock.lock();
        try {
            telemetry.put(device + "\u0000" + topic, copy);
        } finally {
            telemetryLock.unlock();
        }
    }

    /** {@code DrainTelemetry}: hand out the current map and start a new one. */
    public Map<String, byte[]> drainTelemetry() {
        telemetryLock.lock();
        try {
            Map<String, byte[]> out = telemetry;
            telemetry = new ConcurrentHashMap<>();
            return out;
        } finally {
            telemetryLock.unlock();
        }
    }

    /** {@code TelemetrySize}. */
    public int telemetrySize() {
        telemetryLock.lock();
        try {
            return telemetry.size();
        } finally {
            telemetryLock.unlock();
        }
    }
}
