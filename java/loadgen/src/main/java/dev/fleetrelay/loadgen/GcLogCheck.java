package dev.fleetrelay.loadgen;

import java.nio.file.Path;
import java.util.List;

/**
 * {@code --gc-log} is accepted only when this JVM was started with {@code -Xlog:gc*:file=<path>} or
 * {@code -Xlog:gc:file=<path>} for that same file. The argument list is the JVM's input arguments.
 */
final class GcLogCheck {

    private GcLogCheck() {}

    /**
     * Null when logging is not requested or an input argument writes GC events to {@code gcLog}. Otherwise the
     * reason the loadgen refuses to start.
     */
    static String refusal(Path gcLog, List<String> inputArguments) {
        if (gcLog == null) {
            return null;
        }
        Path expected = gcLog.toAbsolutePath().normalize();
        String raw = gcLog.toString();
        List<String> args = inputArguments == null ? List.of() : inputArguments;
        for (String arg : args) {
            String file = xlogFile(arg);
            if (file == null || file.isEmpty()) {
                continue;
            }
            Path given = Path.of(file).toAbsolutePath().normalize();
            if (file.equals(raw) || file.equals(expected.toString()) || given.equals(expected)) {
                return null;
            }
        }
        return "JVM arguments do not include -Xlog:gc*:file=" + raw + " or -Xlog:gc:file=" + raw;
    }

    /** Path inside {@code -Xlog:gc*:file=} or {@code -Xlog:gc:file=}, without a trailing decorator. */
    static String xlogFile(String arg) {
        if (arg == null) {
            return null;
        }
        String rest;
        if (arg.startsWith("-Xlog:gc*:file=")) {
            rest = arg.substring("-Xlog:gc*:file=".length());
        } else if (arg.startsWith("-Xlog:gc:file=")) {
            rest = arg.substring("-Xlog:gc:file=".length());
        } else {
            return null;
        }
        int colon = rest.indexOf(':');
        return colon >= 0 ? rest.substring(0, colon) : rest;
    }
}
