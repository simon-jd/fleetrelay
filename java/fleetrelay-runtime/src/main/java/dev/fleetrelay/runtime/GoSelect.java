package dev.fleetrelay.runtime;

import java.util.ArrayList;
import java.util.List;
import java.util.Random;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.locks.LockSupport;

/**
 * Single-threaded select loop. One handler finishes before the next wait.
 * A ready tick and a done context are chosen uniformly, so one tick may run after cancel.
 */
public final class GoSelect {

    private GoSelect() {}

    public static Arm tick(GoTicker ticker, Runnable handler) {
        return new Arm(ticker, handler);
    }

    public static void loop(Ctx ctx, Arm... arms) {
        loop(ctx, null, arms);
    }

    public static void loop(Ctx ctx, Random random, Arm... arms) {
        Random source = random == null ? ThreadLocalRandom.current() : random;
        boolean interrupted = false;
        while (true) {
            List<Integer> ready = ready(ctx, arms);
            if (ready.isEmpty()) {
                if (await(ctx, arms)) {
                    interrupted = true;
                }
                continue;
            }
            int choice = ready.get(source.nextInt(ready.size()));
            if (choice < 0) {
                if (interrupted) {
                    Thread.currentThread().interrupt();
                }
                return;
            }
            Arm arm = arms[choice];
            if (!arm.ticker.take()) {
                continue;
            }
            arm.handler.run();
        }
    }

    private static List<Integer> ready(Ctx ctx, Arm[] arms) {
        List<Integer> ready = new ArrayList<>();
        for (int i = 0; i < arms.length; i++) {
            if (arms[i].ticker.poll()) {
                ready.add(i);
            }
        }
        if (ctx.isDone()) {
            ready.add(-1);
        }
        return ready;
    }

    /** @return true when the wait observed an interrupt */
    private static boolean await(Ctx ctx, Arm[] arms) {
        Thread self = Thread.currentThread();
        Runnable wake = () -> LockSupport.unpark(self);
        ctx.addListener(wake);
        for (Arm arm : arms) {
            arm.ticker.addWaiter(self);
        }
        try {
            if (!ready(ctx, arms).isEmpty()) {
                return false;
            }
            LockSupport.park();
            return Thread.interrupted();
        } finally {
            ctx.removeListener(wake);
            for (Arm arm : arms) {
                arm.ticker.removeWaiter(self);
            }
        }
    }

    public static final class Arm {
        private final GoTicker ticker;
        private final Runnable handler;

        private Arm(GoTicker ticker, Runnable handler) {
            this.ticker = ticker;
            this.handler = handler;
        }
    }
}
