package dev.fleetrelay.devicesim;

import dev.fleetrelay.config.GoConfig;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.runtime.GoDns;
import dev.fleetrelay.runtime.GoSignal;
import org.springframework.boot.Banner;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.WebApplicationType;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import sun.misc.Signal;
import sun.misc.SignalHandler;

/**
 * Process entry of the Java device simulator. No web server and no listen port.
 *
 * <p>Exit codes (inventory §12): 1 when the journal cannot be opened, locked or validated (ERROR
 * {@code open execution journal}); 86 for {@code SIM_EXIT_AFTER_PERSIST}; 0 after SIGINT or SIGTERM. A dead gateway,
 * a bad address, a stream error and an execute error stay in the reconnect loop.
 */
@SpringBootApplication
public class DeviceSimApplication {

    public static void main(String[] args) {
        // Go resolves a name on every dial; drop the JDK's 10 s negative lookup cache before any lookup.
        GoDns.noNegativeCache();
        // signal.NotifyContext is the first thing Go's main does; a SIGTERM during the Spring start still exits 0.
        GoSignal.Handle signals = GoSignal.notifyContext(Ctx.background());
        restoreDefaultHangup();
        SpringApplication application = new SpringApplication(DeviceSimApplication.class);
        application.setWebApplicationType(WebApplicationType.NONE);
        application.setBannerMode(Banner.Mode.OFF);
        application.setLogStartupInfo(false);
        application.setRegisterShutdownHook(false);
        application.run(args).close();
        // The raw environment, decoded as UTF-8 independently of the locale; values the journal cannot use byte for
        // byte fail closed here instead of opening and locking a different file than Go would.
        ProcessEnv env = ProcessEnv.load();
        Slog log = Slog.stdout();
        String problem = env.problem(ProcessEnv.fileNameCharset());
        if (problem != null) {
            log.error("open execution journal", "error", problem);
            System.exit(1);
        }
        System.exit(run(GoConfig.of(env.values()), log, System::exit, signals));
    }

    /**
     * Go traps only SIGINT and SIGTERM, so SIGHUP keeps its default action and the process dies by the signal. The
     * JVM would instead run its shutdown sequence and exit with status 129. An inherited SIG_IGN stays ignored, as in
     * Go (the JVM does not replace an ignored shutdown signal).
     */
    static void restoreDefaultHangup() {
        try {
            Signal.handle(new Signal("HUP"), SignalHandler.SIG_DFL);
        } catch (IllegalArgumentException e) {
            // Not available on this platform; keep the JVM's handler.
        }
    }

    /** {@code main} with its own signal context. */
    static int run(GoConfig config, Slog log, Simulator.Exit exit) {
        return run(config, log, exit, GoSignal.notifyContext(Ctx.background()));
    }

    /** {@code main} after the Spring context: journal, then the reconnect loop until {@code signals} fires. */
    static int run(GoConfig config, Slog log, Simulator.Exit exit, GoSignal.Handle signals) {
        try {
            String device = config.str("DEVICE_ID", "vacuum-floor-2");
            DeviceState state;
            try {
                state = DeviceState.open(config.optional("DEVICE_JOURNAL_PATH"), device);
            } catch (DeviceState.JournalException e) {
                log.error("open execution journal", "error", e.getMessage());
                return 1;
            }
            // No shutdown hook closes the lock: a hook runs while other threads may still persist (SIGHUP, exit 86),
            // and releasing the flock then would let a new owner load a stale snapshot. As with Go's os.Exit, the
            // kernel drops the flock when the process is gone.
            try {
                Simulator.production(config, state, log, exit).run(signals.ctx());
                return 0;
            } finally {
                state.close();
            }
        } finally {
            signals.stop();
        }
    }
}
