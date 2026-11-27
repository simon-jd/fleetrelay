package dev.fleetrelay.runtime;

import java.util.concurrent.atomic.AtomicBoolean;
import sun.misc.Signal;
import sun.misc.SignalHandler;

/**
 * {@code signal.NotifyContext} for {@code SIGINT} and {@code SIGTERM}.
 * The handler only cancels. It does not exit the JVM. {@link Handle#stop} restores the previous handlers.
 */
public final class GoSignal {

    private static final AtomicBoolean WARNED = new AtomicBoolean();

    private GoSignal() {}

    public static Handle notifyContext(Ctx parent) {
        Handle handle = new Handle(parent.withCancel());
        handle.install();
        return handle;
    }

    /** Cause of a signal cancel. {@code err()} stays {@link Ctx#CANCELED}. */
    public static final class Received extends RuntimeException {
        public Received(String message) {
            super(message, null, false, false);
        }
    }

    public static final class Handle {
        private final Ctx ctx;
        private final AtomicBoolean fired = new AtomicBoolean();
        private final AtomicBoolean stopped = new AtomicBoolean();
        private Signal term;
        private Signal intr;
        private SignalHandler previousTerm;
        private SignalHandler previousInt;
        private boolean termIgnored;
        private boolean intIgnored;

        private Handle(Ctx ctx) {
            this.ctx = ctx;
        }

        public Ctx ctx() {
            return ctx;
        }

        /** True when {@code Signal.handle} returned {@code SIG_IGN} for TERM. */
        public boolean termIgnored() {
            return termIgnored;
        }

        /** True when {@code Signal.handle} returned {@code SIG_IGN} for INT. */
        public boolean intIgnored() {
            return intIgnored;
        }

        /** {@code SIG_DFL}, {@code SIG_IGN}, {@code null}, or {@code handler}. */
        public String previousTermLabel() {
            return label(previousTerm);
        }

        /** {@code SIG_DFL}, {@code SIG_IGN}, {@code null}, or {@code handler}. */
        public String previousIntLabel() {
            return label(previousInt);
        }

        private void install() {
            term = new Signal("TERM");
            intr = new Signal("INT");
            SignalHandler handler = this::onSignal;
            previousTerm = Signal.handle(term, handler);
            previousInt = Signal.handle(intr, handler);
            termIgnored = previousTerm == SignalHandler.SIG_IGN;
            intIgnored = previousInt == SignalHandler.SIG_IGN;
            if ((termIgnored || intIgnored) && WARNED.compareAndSet(false, true)) {
                String which = termIgnored && intIgnored ? "TERM and INT" : termIgnored ? "TERM" : "INT";
                System.err.println(
                        "GoSignal warning: inherited SIG_IGN leaves the handler unset for " + which);
            }
        }

        private static String label(SignalHandler handler) {
            if (handler == SignalHandler.SIG_IGN) {
                return "SIG_IGN";
            }
            if (handler == SignalHandler.SIG_DFL) {
                return "SIG_DFL";
            }
            if (handler == null) {
                return "null";
            }
            return "handler";
        }

        private void onSignal(Signal signal) {
            if (!fired.compareAndSet(false, true)) {
                return;
            }
            String message = "INT".equals(signal.getName())
                    ? "interrupt signal received"
                    : "terminated signal received";
            ctx.cancel(new Received(message));
        }

        /** Plain-cancels when no signal has won, then restores the previous handlers. */
        public void stop() {
            if (!stopped.compareAndSet(false, true)) {
                return;
            }
            if (ctx.err() == null) {
                ctx.cancel();
            }
            if (term != null && previousTerm != null) {
                Signal.handle(term, previousTerm);
            }
            if (intr != null && previousInt != null) {
                Signal.handle(intr, previousInt);
            }
        }
    }
}
