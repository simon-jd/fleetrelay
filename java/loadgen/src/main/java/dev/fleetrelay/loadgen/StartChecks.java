package dev.fleetrelay.loadgen;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;

/**
 * Client resource check before any session is dialed. The open-file soft limit must be at least {@code 2*N+1024} and
 * the ephemeral port range must be wider than N. Both figures are kept either way; a shortfall refuses the run.
 */
final class StartChecks {

    record Limits(long openFileSoft, long ephemeralLow, long ephemeralHigh) {
        long ephemeralWidth() {
            return ephemeralHigh - ephemeralLow + 1;
        }
    }

    record Decision(boolean ok, String reason, long openFileSoft, long requiredFiles, long ephemeralLow,
                     long ephemeralHigh, long sessions) {
        long ephemeralWidth() {
            return ephemeralHigh - ephemeralLow + 1;
        }
    }

    private StartChecks() {}

    static Limits readOperatingSystem() {
        try {
            // Proc files report size 0. Files.readString stops at that size and returns empty.
            String limits = readProc(Path.of("/proc/self/limits"));
            String range = readProc(Path.of("/proc/sys/net/ipv4/ip_local_port_range"));
            return parse(limits, range);
        } catch (IOException | RuntimeException e) {
            throw new IllegalStateException("cannot read open-file limit or ephemeral port range", e);
        }
    }

    /**
     * Read until EOF. Proc files report size 0, and both {@code Files.readString} and a channel stream's
     * {@code readAllBytes} stop at that size and return nothing.
     */
    static String readProc(Path path) throws IOException {
        try (InputStream in = Files.newInputStream(path)) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) >= 0) {
                out.write(buf, 0, n);
            }
            return out.toString(StandardCharsets.UTF_8);
        }
    }

    static Limits parse(String limitsText, String portRangeText) {
        Long soft = null;
        for (String line : limitsText.split("\n", -1)) {
            String trimmed = line.trim();
            if (!trimmed.startsWith("Max open files")) {
                continue;
            }
            String[] parts = trimmed.split("\\s+");
            if (parts.length < 5) {
                throw new IllegalArgumentException("unrecognised open-file limit line");
            }
            soft = parseLimit(parts[3]);
        }
        if (soft == null) {
            throw new IllegalArgumentException("open-file limit not found");
        }
        String[] ports = portRangeText.trim().split("\\s+");
        if (ports.length != 2) {
            throw new IllegalArgumentException("unrecognised ephemeral port range");
        }
        long low = Long.parseLong(ports[0]);
        long high = Long.parseLong(ports[1]);
        if (high < low) {
            throw new IllegalArgumentException("ephemeral port range is inverted");
        }
        return new Limits(soft, low, high);
    }

    static Decision evaluate(long sessions, Limits limits) {
        if (sessions < 1) {
            return new Decision(false, "session count must be >= 1", limits.openFileSoft(), 0,
                    limits.ephemeralLow(), limits.ephemeralHigh(), sessions);
        }
        long required = Math.addExact(Math.multiplyExact(sessions, 2L), 1024L);
        if (limits.openFileSoft() < required) {
            return new Decision(false, "open-file limit " + limits.openFileSoft()
                    + " is below 2*N+1024 (" + required + ")", limits.openFileSoft(), required,
                    limits.ephemeralLow(), limits.ephemeralHigh(), sessions);
        }
        long width = limits.ephemeralWidth();
        if (width <= sessions) {
            return new Decision(false, "ephemeral port range width " + width
                    + " is not wider than N (" + sessions + ")", limits.openFileSoft(), required,
                    limits.ephemeralLow(), limits.ephemeralHigh(), sessions);
        }
        return new Decision(true, null, limits.openFileSoft(), required, limits.ephemeralLow(),
                limits.ephemeralHigh(), sessions);
    }

    private static long parseLimit(String token) {
        if ("unlimited".equals(token)) {
            return Long.MAX_VALUE;
        }
        return Long.parseLong(token);
    }
}
