package dev.fleetrelay.controlapi;

import dev.fleetrelay.config.ListenAddress;
import dev.fleetrelay.core.Presence;
import dev.fleetrelay.core.Store;
import java.time.Clock;
import java.time.Duration;
import java.util.Objects;

/**
 * Everything {@code main.go} builds before {@code http.ListenAndServe}. Tests build their own and start the same
 * Spring configuration through {@link ControlApiApplication#start(Wiring)}.
 *
 * @param presenceOrNull {@code null} means always online (Go's nil presence, contract AM1)
 */
public record Wiring(Store store, Presence presenceOrNull, ReadyCheck ready, Tokens tokens, ListenAddress listen,
        Duration leaseTtl, Clock clock) {

    public Wiring {
        Objects.requireNonNull(store, "store");
        Objects.requireNonNull(tokens, "tokens");
        Objects.requireNonNull(listen, "listen");
        leaseTtl = leaseTtl == null ? Duration.ofSeconds(30) : leaseTtl;
        clock = clock == null ? Clock.systemUTC() : clock;
    }

    public Wiring(Store store, Presence presenceOrNull, ReadyCheck ready, Tokens tokens, ListenAddress listen) {
        this(store, presenceOrNull, ready, tokens, listen, Duration.ofSeconds(30), Clock.systemUTC());
    }

    /** {@code controlhttp.Server.Ready}: a {@code nil} func means always ready. */
    @FunctionalInterface
    public interface ReadyCheck {
        void check() throws Exception;
    }

    /**
     * Shared and dev tokens as the raw bytes Go compares ({@code os.Getenv} returns the environment bytes unchanged).
     * An empty token never matches (Go checks {@code != ""} first).
     */
    public record Tokens(byte[] internal, byte[] operator, byte[] viewer) {
        public Tokens {
            internal = internal == null ? new byte[0] : internal.clone();
            operator = operator == null ? new byte[0] : operator.clone();
            viewer = viewer == null ? new byte[0] : viewer.clone();
        }

        /** Tokens given as Java strings, which are UTF-8 encoded. */
        public Tokens(String internal, String operator, String viewer) {
            this(utf8(internal), utf8(operator), utf8(viewer));
        }

        private static byte[] utf8(String s) {
            return s == null ? null : s.getBytes(java.nio.charset.StandardCharsets.UTF_8);
        }
    }
}
