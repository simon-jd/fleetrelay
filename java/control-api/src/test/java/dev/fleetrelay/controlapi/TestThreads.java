package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.store.StoreThreads;
import dev.fleetrelay.store.ThreadModel;
import java.util.List;

/**
 * The thread model in tests. Child JVMs get {@code -Dfleetrelay.threads} only when this test JVM has it (the
 * {@code platform-threads} Failsafe execution), so the default execution starts them exactly as before. A
 * {@code -Dfleetrelay.threads} a test passes itself (in {@code FLEETRELAY_JAVA_OPTS}) comes later on the command line
 * and wins.
 */
final class TestThreads {

    private TestThreads() {}

    /** {@code -Dfleetrelay.threads=<value>} for a child JVM, or nothing when this JVM has no such property. */
    static List<String> childJvmArgs() {
        String value = System.getProperty(StoreThreads.PROPERTY);
        return value == null ? List.of() : List.of("-D" + StoreThreads.PROPERTY + "=" + value);
    }

    /** {@link #childJvmArgs()} as a launcher-script fragment: empty, or the option followed by one space. */
    static String childJvmOptions() {
        List<String> args = childJvmArgs();
        return args.isEmpty() ? "" : String.join(" ", args) + " ";
    }

    /** The guard of every {@code *PlatformIT}: a run that lost the property must fail, not count as evidence. */
    static void requirePlatform() {
        assertThat(System.getProperty(StoreThreads.PROPERTY)).as(StoreThreads.PROPERTY).isEqualTo("platform");
        assertThat(StoreThreads.mode()).isEqualTo(ThreadModel.PLATFORM);
    }
}
