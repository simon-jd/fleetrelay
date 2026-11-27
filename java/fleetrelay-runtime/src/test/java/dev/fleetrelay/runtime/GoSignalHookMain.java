package dev.fleetrelay.runtime;

import java.util.concurrent.CountDownLatch;
import java.util.concurrent.locks.LockSupport;

/**
 * Child process for {@link GoSignalHookTest}. Not a test class.
 * A signal cancels the context. Main joins the worker, runs release, and returns.
 */
public final class GoSignalHookMain {

    public static void main(String[] args) throws Exception {
        GoSignal.Handle handle = GoSignal.notifyContext(Ctx.background());
        System.out.println("previous TERM " + handle.previousTermLabel());
        System.out.println("previous INT " + handle.previousIntLabel());
        if (handle.termIgnored()) {
            System.out.println("inherited ignore TERM");
        }
        if (handle.intIgnored()) {
            System.out.println("inherited ignore INT");
        }
        if (handle.termIgnored() || handle.intIgnored()) {
            System.out.flush();
            return;
        }
        StringBuilder log = new StringBuilder();
        WorkerGroup group = WorkerGroup.start(handle.ctx(), () -> log.append("release\n"));
        CountDownLatch entered = new CountDownLatch(1);
        group.worker("w", () -> {
            Thread self = Thread.currentThread();
            group.ctx().addListener(() -> LockSupport.unpark(self));
            entered.countDown();
            while (group.ctx().err() == null) {
                LockSupport.park();
                Thread.interrupted();
            }
            long end = System.nanoTime() + 300_000_000L;
            while (System.nanoTime() < end) {
                LockSupport.parkNanos(Math.max(1, end - System.nanoTime()));
                Thread.interrupted();
            }
            log.append(group.ctx().cause().getMessage()).append('\n');
            log.append("worker-exit\n");
        });
        entered.await();
        System.out.println("ready");
        System.out.flush();
        Thread self = Thread.currentThread();
        group.ctx().addListener(() -> LockSupport.unpark(self));
        while (group.ctx().err() == null) {
            LockSupport.park();
            Thread.interrupted();
        }
        group.shutdown();
        handle.stop();
        System.out.print(log);
        System.out.flush();
    }

    private GoSignalHookMain() {}
}
