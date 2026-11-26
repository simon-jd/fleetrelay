package dev.fleetrelay.jcstress.relay;

import dev.fleetrelay.relay.Outbound;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;
import org.openjdk.jcstress.annotations.Actor;
import org.openjdk.jcstress.annotations.Arbiter;
import org.openjdk.jcstress.annotations.Expect;
import org.openjdk.jcstress.annotations.JCStressTest;
import org.openjdk.jcstress.annotations.Outcome;
import org.openjdk.jcstress.annotations.State;
import org.openjdk.jcstress.infra.results.I_Result;

/**
 * One putter writes values 1..{@link #PUTS} in order for a single device and topic. One drainer swaps the map
 * several times. The arbiter drains once more, after every put has finished, so the latest put cannot be
 * superseded.
 *
 * <p>The outcome is a bit field. Only 0 is acceptable.
 * <ul>
 *   <li>bit 0 (1): a value was returned by more than one drain
 *   <li>bit 1 (2): a drain value is older than one already returned, or a returned map changed after drain
 *   <li>bit 2 (4): a quiescent drain missed the value published before it, or the latest put is absent
 *   <li>bit 3 (8): a drain returned a value that was not put, or an unexpected key
 * </ul>
 * A missing middle value is allowed when a later put superseded it. It is not allowed when a drain observes the
 * publication counter unchanged, that counter is still ahead of every value already returned, and the drained value
 * is older than the counter (an empty drain counts as older). A newer value is a put that has already entered the
 * map while its counter store is not yet visible; that put superseded the counter. The counter is stored only after
 * {@code putTelemetry} returns.
 */
@JCStressTest
@Outcome(id = "0", expect = Expect.ACCEPTABLE, desc = "each put is in one drain or superseded; drain values increase; the latest put is returned")
@Outcome(id = "1", expect = Expect.FORBIDDEN, desc = "a value was returned by two drains")
@Outcome(id = "2", expect = Expect.FORBIDDEN, desc = "a drain returned an older value, or a returned map changed")
@Outcome(id = "3", expect = Expect.FORBIDDEN, desc = "duplicate and stale drain")
@Outcome(id = "4", expect = Expect.FORBIDDEN, desc = "a quiescent drain missed the published value, or the latest put was lost")
@Outcome(id = "5", expect = Expect.FORBIDDEN, desc = "duplicate and the latest put was lost")
@Outcome(id = "6", expect = Expect.FORBIDDEN, desc = "stale drain and the latest put was lost")
@Outcome(id = "7", expect = Expect.FORBIDDEN, desc = "duplicate, stale drain, and the latest put was lost")
@Outcome(id = "8", expect = Expect.FORBIDDEN, desc = "a drain returned a value that was never put")
@Outcome(id = "9", expect = Expect.FORBIDDEN, desc = "duplicate and a phantom value")
@Outcome(id = "10", expect = Expect.FORBIDDEN, desc = "stale drain and a phantom value")
@Outcome(id = "11", expect = Expect.FORBIDDEN, desc = "duplicate, stale drain, and a phantom value")
@Outcome(id = "12", expect = Expect.FORBIDDEN, desc = "the latest put was lost and a phantom value was returned")
@Outcome(id = "13", expect = Expect.FORBIDDEN, desc = "duplicate, lost latest, and a phantom value")
@Outcome(id = "14", expect = Expect.FORBIDDEN, desc = "stale drain, lost latest, and a phantom value")
@Outcome(id = "15", expect = Expect.FORBIDDEN, desc = "duplicate, stale drain, lost latest, and a phantom value")
@State
public class TelemetryCoalesceStress {

    static final int PUTS = 8;
    static final int DRAINS = 4;
    static final String KEY = "d\u0000battery";

    private final Outbound outbound = new Outbound(1);
    private final Snap[] snaps = new Snap[DRAINS];
    /** Completed puts. Advanced only after {@code putTelemetry} returns. */
    private final AtomicInteger published = new AtomicInteger();

    @Actor
    public void putter() {
        for (int v = 1; v <= PUTS; v++) {
            outbound.putTelemetry("d", "battery", new byte[] {(byte) v});
            published.set(v);
        }
    }

    @Actor
    public void drainer() {
        for (int i = 0; i < DRAINS; i++) {
            Snap snap = new Snap();
            snap.before = published.get();
            snap.map = outbound.drainTelemetry();
            snap.value = value(snap.map);
            snap.after = published.get();
            snaps[i] = snap;
        }
    }

    @Arbiter
    public void arbiter(I_Result r) {
        boolean dup = false;
        boolean stale = false;
        boolean phantom = false;
        boolean missed = false;
        int[] counts = new int[PUTS + 1];
        int prev = 0;
        for (int i = 0; i < DRAINS; i++) {
            Snap snap = snaps[i];
            if (snap == null || value(snap.map) != snap.value) {
                stale = true;
            }
            int v = snap == null ? -1 : snap.value;
            if (snap != null && snap.before == snap.after && snap.before > prev && v < snap.before) {
                missed = true;
            }
            if (v == 0) {
                continue;
            }
            if (v < 1 || v > PUTS) {
                phantom = true;
                continue;
            }
            if (prev != 0 && v <= prev) {
                stale = true;
            }
            prev = v;
            counts[v]++;
            if (counts[v] > 1) {
                dup = true;
            }
        }
        int fin = value(outbound.drainTelemetry());
        if (fin != 0) {
            if (fin < 1 || fin > PUTS) {
                phantom = true;
            } else {
                if (prev != 0 && fin <= prev) {
                    stale = true;
                }
                counts[fin]++;
                if (counts[fin] > 1) {
                    dup = true;
                }
            }
        }
        boolean lost = missed || counts[PUTS] == 0;
        int code = 0;
        if (dup) {
            code |= 1;
        }
        if (stale) {
            code |= 2;
        }
        if (lost) {
            code |= 4;
        }
        if (phantom) {
            code |= 8;
        }
        r.r1 = code;
    }

    /** 0 when the key is absent, the byte value when it is the only entry, -1 otherwise. */
    private static int value(Map<String, byte[]> map) {
        if (map == null) {
            return -1;
        }
        if (map.size() > 1) {
            return -1;
        }
        byte[] raw = map.get(KEY);
        if (raw == null) {
            return map.isEmpty() ? 0 : -1;
        }
        if (raw.length != 1 || map.size() != 1) {
            return -1;
        }
        return raw[0] & 0xff;
    }

    static final class Snap {
        Map<String, byte[]> map;
        int value;
        int before;
        int after;
    }
}
