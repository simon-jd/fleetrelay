package dev.fleetrelay.jcstress.relay;

import dev.fleetrelay.relay.Outbound;
import dev.fleetrelay.relay.SlowConsumerException;
import java.util.ArrayList;
import java.util.List;
import org.openjdk.jcstress.annotations.Actor;
import org.openjdk.jcstress.annotations.Arbiter;
import org.openjdk.jcstress.annotations.Expect;
import org.openjdk.jcstress.annotations.JCStressTest;
import org.openjdk.jcstress.annotations.Outcome;
import org.openjdk.jcstress.annotations.State;
import org.openjdk.jcstress.infra.results.I_Result;

/**
 * Two producers and one consumer on a capacity-2 reliable queue.
 *
 * <p>The outcome is a bit field. Only 0 is acceptable, so a lost offer, a double delivery, a broken per-producer
 * order, or a size above capacity cannot be reported as success.
 * <ul>
 *   <li>bit 0 (1): an accepted id is missing, or an offer neither succeeded nor threw
 *   <li>bit 1 (2): an id was delivered twice, delivered after rejection, or is unknown
 *   <li>bit 2 (4): a producer's delivered ids are not in offer order
 *   <li>bit 3 (8): a size above capacity: read by each producer right after each accepted offer, by the consumer
 *       before each poll, or after the actors finished
 * </ul>
 */
@JCStressTest
@Outcome(id = "0", expect = Expect.ACCEPTABLE, desc = "each offer is delivered once or rejected; per-producer FIFO; size <= capacity")
@Outcome(id = "1", expect = Expect.FORBIDDEN, desc = "accepted command missing, or an offer neither succeeded nor rejected")
@Outcome(id = "2", expect = Expect.FORBIDDEN, desc = "delivered twice, delivered after rejection, or unknown id")
@Outcome(id = "3", expect = Expect.FORBIDDEN, desc = "lost and double delivery")
@Outcome(id = "4", expect = Expect.FORBIDDEN, desc = "per-producer FIFO broken")
@Outcome(id = "5", expect = Expect.FORBIDDEN, desc = "lost and FIFO broken")
@Outcome(id = "6", expect = Expect.FORBIDDEN, desc = "double delivery and FIFO broken")
@Outcome(id = "7", expect = Expect.FORBIDDEN, desc = "lost, double delivery, and FIFO broken")
@Outcome(id = "8", expect = Expect.FORBIDDEN, desc = "queue size exceeded capacity")
@Outcome(id = "9", expect = Expect.FORBIDDEN, desc = "lost and capacity exceeded")
@Outcome(id = "10", expect = Expect.FORBIDDEN, desc = "double delivery and capacity exceeded")
@Outcome(id = "11", expect = Expect.FORBIDDEN, desc = "lost, double delivery, and capacity exceeded")
@Outcome(id = "12", expect = Expect.FORBIDDEN, desc = "FIFO broken and capacity exceeded")
@Outcome(id = "13", expect = Expect.FORBIDDEN, desc = "lost, FIFO broken, and capacity exceeded")
@Outcome(id = "14", expect = Expect.FORBIDDEN, desc = "double delivery, FIFO broken, and capacity exceeded")
@Outcome(id = "15", expect = Expect.FORBIDDEN, desc = "lost, double delivery, FIFO broken, and capacity exceeded")
@State
public class OutboundReliableStress {

    static final int CAP = 2;
    static final int PER = 4;

    private final Outbound outbound = new Outbound(CAP);
    /** 0 neither, 1 accepted, 2 rejected. Producer A writes this. Ids are 1..PER. */
    private final int[] acceptA = new int[PER];
    /** Producer B. Ids are PER+1 .. 2*PER. */
    private final int[] acceptB = new int[PER];
    private final int[] takenIds = new int[PER * 2];
    private int taken;
    private boolean overflowTakes;
    /** Largest {@code reliableSize()} each actor read: producer A, producer B, consumer. */
    private int maxA;
    private int maxB;
    private int maxC;

    @Actor
    public void producerA() {
        for (int i = 0; i < PER; i++) {
            acceptA[i] = offer(i + 1);
            if (acceptA[i] == 1) {
                maxA = Math.max(maxA, outbound.reliableSize());
            }
        }
    }

    @Actor
    public void producerB() {
        for (int i = 0; i < PER; i++) {
            acceptB[i] = offer(PER + i + 1);
            if (acceptB[i] == 1) {
                maxB = Math.max(maxB, outbound.reliableSize());
            }
        }
    }

    @Actor
    public void consumer() {
        for (int n = 0; n < PER * 4; n++) {
            maxC = Math.max(maxC, outbound.reliableSize());
            byte[] v = outbound.pollReliable();
            if (v == null) {
                continue;
            }
            int id = v[0] & 0xff;
            if (taken < takenIds.length) {
                takenIds[taken++] = id;
            } else {
                overflowTakes = true;
            }
        }
    }

    @Arbiter
    public void arbiter(I_Result r) {
        int[] expect = new int[PER * 2 + 1];
        int[] orderA = new int[PER];
        int[] orderB = new int[PER];
        int nA = 0;
        int nB = 0;
        boolean lost = false;
        for (int i = 0; i < PER; i++) {
            int st = acceptA[i];
            if (st == 1) {
                expect[i + 1] = 1;
                orderA[nA++] = i + 1;
            } else if (st != 2) {
                lost = true;
            }
        }
        for (int i = 0; i < PER; i++) {
            int st = acceptB[i];
            int id = PER + i + 1;
            if (st == 1) {
                expect[id] = 1;
                orderB[nB++] = id;
            } else if (st != 2) {
                lost = true;
            }
        }

        int finalSize = outbound.reliableSize();
        List<Integer> all = new ArrayList<>();
        for (int i = 0; i < taken; i++) {
            all.add(takenIds[i]);
        }
        boolean extra = overflowTakes;
        int guard = 0;
        byte[] left;
        while ((left = outbound.pollReliable()) != null) {
            all.add(left[0] & 0xff);
            if (++guard > PER * 2) {
                extra = true;
                break;
            }
        }

        int[] got = new int[PER * 2 + 1];
        int posA = 0;
        int posB = 0;
        boolean fifo = false;
        for (int id : all) {
            if (id < 1 || id > PER * 2) {
                extra = true;
                continue;
            }
            got[id]++;
            if (id <= PER) {
                if (posA >= nA || orderA[posA] != id) {
                    fifo = true;
                } else {
                    posA++;
                }
            } else if (posB >= nB || orderB[posB] != id) {
                fifo = true;
            } else {
                posB++;
            }
        }
        for (int id = 1; id <= PER * 2; id++) {
            if (got[id] < expect[id]) {
                lost = true;
            }
            if (got[id] > expect[id]) {
                extra = true;
            }
        }
        boolean cap = Math.max(maxA, Math.max(maxB, maxC)) > CAP || finalSize > CAP;
        int code = 0;
        if (lost) {
            code |= 1;
        }
        if (extra) {
            code |= 2;
        }
        if (fifo) {
            code |= 4;
        }
        if (cap) {
            code |= 8;
        }
        r.r1 = code;
    }

    private int offer(int id) {
        try {
            outbound.pushReliable(new byte[] {(byte) id});
            return 1;
        } catch (SlowConsumerException e) {
            return 2;
        }
    }
}
