package dev.fleetrelay.jcstress.relay;

import dev.fleetrelay.relay.DeviceConnection;
import dev.fleetrelay.relay.GenerationException;
import dev.fleetrelay.relay.NoConnectionException;
import dev.fleetrelay.relay.Registry;
import dev.fleetrelay.relay.RoutedCommand;
import dev.fleetrelay.relay.SlowConsumerException;
import fleetrelay.v1.Relay;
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
 * Starts with generation 1 registered. Two actors register generations 2 and 3, one actor removes generation 1,
 * and one actor routes one command to each generation. Remove of generation 1 cannot delete generation 2 or 3.
 * A route for generation N can land only in the connection constructed with N. The three routes share one actor:
 * they are ordered with each other and concurrent with register and remove. jcstress 0.16 emits a split-compilation
 * case for every actor ({@code 3^actors} cases, two JVM forks). Six actors plan 1394 cases, which does not finish
 * inside the quick-mode check.
 *
 * <p>The outcome is a bit field. Only 0 is acceptable.
 * <ul>
 *   <li>bit 0 (1): the connection left in the map is not generation 2 or 3
 *   <li>bit 1 (2): a command was queued on another generation, queued despite a rejection, or missing after success
 *   <li>bit 2 (4): a replaced signal fired twice, or the connection that was registered and then replaced was not
 *       signalled exactly once
 * </ul>
 * Generation 1's signal is 0 only when {@code remove} itself deletes generation 1, which means neither register
 * replaced it. Otherwise a register replaced it and the signal is 1. The connection that is registered second is
 * the one that stays, and its signal stays 0. The other of generations 2 and 3 was previous to that register, so
 * its signal is exactly 1. {@code remove} does not close Replaced.
 */
@JCStressTest
@Outcome(id = "0", expect = Expect.ACCEPTABLE, desc = "newer connection stays; routes stay on their generation; the replaced connection is signalled once")
@Outcome(id = "1", expect = Expect.FORBIDDEN, desc = "remove of the old generation deleted the newer connection")
@Outcome(id = "2", expect = Expect.FORBIDDEN, desc = "a route reached another generation, or a rejected route was queued")
@Outcome(id = "3", expect = Expect.FORBIDDEN, desc = "newer connection removed and a route crossed generations")
@Outcome(id = "4", expect = Expect.FORBIDDEN, desc = "replaced signal was missed or closed twice")
@Outcome(id = "5", expect = Expect.FORBIDDEN, desc = "newer connection removed and the replaced signal was wrong")
@Outcome(id = "6", expect = Expect.FORBIDDEN, desc = "a route crossed generations and the replaced signal was wrong")
@Outcome(id = "7", expect = Expect.FORBIDDEN, desc = "newer connection removed, a route crossed generations, and the replaced signal was wrong")
@State
public class RegistryGenerationStress {

    private final Registry registry = new Registry();
    private final DeviceConnection older = new DeviceConnection(1);
    private final DeviceConnection second = new DeviceConnection(2);
    private final DeviceConnection third = new DeviceConnection(3);
    private final RoutedCommand cmd1 = command("g1");
    private final RoutedCommand cmd2 = command("g2");
    private final RoutedCommand cmd3 = command("g3");
    /** 0 neither, 1 queued, 2 no connection, 3 stale generation, 4 slow consumer. */
    private int route1;
    private int route2;
    private int route3;
    /** True when {@code remove} deleted generation 1 under the registry write lock. */
    private boolean removedGen1;

    public RegistryGenerationStress() {
        registry.register("d", older);
    }

    @Actor
    public void registerSecond() {
        registry.register("d", second);
    }

    @Actor
    public void registerThird() {
        registry.register("d", third);
    }

    @Actor
    public void removeOlder() {
        removedGen1 = registry.remove("d", 1L);
    }

    @Actor
    public void routeAll() {
        route1 = attempt(1L, cmd1);
        route2 = attempt(2L, cmd2);
        route3 = attempt(3L, cmd3);
    }

    @Arbiter
    public void arbiter(I_Result r) {
        DeviceConnection current = registry.lookup("d");
        boolean removed = current != second && current != third;

        List<String> q1 = ids(older);
        List<String> q2 = ids(second);
        List<String> q3 = ids(third);
        boolean cross = false;
        cross |= misplaced(cmd1.redisMessageId(), route1, q1, q2, q3);
        cross |= misplaced(cmd2.redisMessageId(), route2, q2, q1, q3);
        cross |= misplaced(cmd3.redisMessageId(), route3, q3, q1, q2);
        cross |= foreign(q1, "g1");
        cross |= foreign(q2, "g2");
        cross |= foreign(q3, "g3");

        int s1 = older.replacedSignalCount();
        int s2 = second.replacedSignalCount();
        int s3 = third.replacedSignalCount();
        boolean signal = s1 < 0 || s1 > 1;
        if (removedGen1) {
            if (s1 != 0) {
                signal = true;
            }
        } else if (s1 != 1) {
            signal = true;
        }
        if (s2 + s3 != 1 || s2 < 0 || s3 < 0 || s2 > 1 || s3 > 1) {
            signal = true;
        }
        if (current == second && s2 != 0) {
            signal = true;
        }
        if (current == third && s3 != 0) {
            signal = true;
        }

        int code = 0;
        if (removed) {
            code |= 1;
        }
        if (cross) {
            code |= 2;
        }
        if (signal) {
            code |= 4;
        }
        r.r1 = code;
    }

    private int attempt(long generation, RoutedCommand command) {
        try {
            registry.route("d", generation, command);
            return 1;
        } catch (NoConnectionException e) {
            return 2;
        } catch (GenerationException e) {
            return 3;
        } catch (SlowConsumerException e) {
            return 4;
        }
    }

    private static boolean misplaced(String id, int status, List<String> right, List<String> otherA, List<String> otherB) {
        int inRight = count(right, id);
        int inOther = count(otherA, id) + count(otherB, id);
        if (status == 1) {
            return inRight != 1 || inOther != 0;
        }
        if (status == 2 || status == 3 || status == 4) {
            return inRight != 0 || inOther != 0;
        }
        return true;
    }

    private static boolean foreign(List<String> ids, String allowed) {
        for (String id : ids) {
            if (!allowed.equals(id)) {
                return true;
            }
        }
        return false;
    }

    private static int count(List<String> ids, String id) {
        int n = 0;
        for (String each : ids) {
            if (id.equals(each)) {
                n++;
            }
        }
        return n;
    }

    private static List<String> ids(DeviceConnection conn) {
        List<String> ids = new ArrayList<>();
        RoutedCommand cmd;
        while ((cmd = conn.pollCommand()) != null) {
            ids.add(cmd.redisMessageId());
        }
        return ids;
    }

    private static RoutedCommand command(String id) {
        return new RoutedCommand(Relay.Command.newBuilder().setCommandId(id).build(), id);
    }
}
