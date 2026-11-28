package dev.fleetrelay.devicesim;

import java.io.PrintStream;
import java.nio.charset.StandardCharsets;

/**
 * Child-JVM probe for {@link JournalOpenEdgeTest}: {@code DeviceState.open(args[0], args[1])}. On accept writes
 * {@code JournalCodec.encode(snapshot)} to stdout and exits 0; on {@code JournalException} writes the message to stderr
 * and exits 1; anything else exits 3.
 */
public final class JournalOpenProbeMain {

    private JournalOpenProbeMain() {}

    public static void main(String[] args) {
        PrintStream err = new PrintStream(System.err, true, StandardCharsets.UTF_8);
        try (DeviceState s = DeviceState.open(args[0], args[1])) {
            System.out.write(JournalCodec.encode(s.snapshot()));
            System.out.flush();
            System.exit(0);
        } catch (DeviceState.JournalException e) {
            err.println(e.getMessage());
            System.exit(1);
        } catch (Throwable t) {
            t.printStackTrace(err);
            System.exit(3);
        }
    }
}
