package dev.fleetrelay.loadgen;

import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;

/** Command line of {@link Loadgen}. Every address is required; nothing listens and no host port is assumed. */
final class Config {

    List<String> gateways = List.of();
    String controlApi;
    String databaseUrl;
    String operatorToken = "dev-operator-token";
    int devices;
    double rate;
    long count;
    double durationSeconds;
    double warmupSeconds = 60;
    long timeoutMs = 10_000;
    int adapterDelayMs = 25;
    String runId;
    Path output;
    Path perCommandOut;
    Path gcLog;
    boolean idle;
    boolean restThroughput;
    int clients = 1;
    boolean restRead;
    /** Set by the self-test runner so a missing conn.csv is a failed check. */
    boolean connCsvRequired;
    /** 0 selects a default sized so the sender's hand-off does not block. */
    int submitThreads;
    /** Sessions dialled per second at start; 0 dials every session at once. */
    int connectRate = 250;

    private Config() {}

    static Config parse(String[] args) {
        Config c = new Config();
        for (int i = 0; i < args.length; i++) {
            String arg = args[i];
            if ("--help".equals(arg) || "-h".equals(arg)) {
                throw new HelpRequested();
            }
            if ("--idle".equals(arg)) {
                c.idle = true;
                continue;
            }
            if ("--rest-throughput".equals(arg)) {
                c.restThroughput = true;
                continue;
            }
            if ("--rest-read".equals(arg)) {
                c.restRead = true;
                continue;
            }
            if ("--conn-csv-required".equals(arg)) {
                c.connCsvRequired = true;
                continue;
            }
            String name = arg;
            String value = null;
            int eq = arg.indexOf('=');
            if (arg.startsWith("--") && eq > 2) {
                name = arg.substring(0, eq);
                value = arg.substring(eq + 1);
            } else if (arg.startsWith("--")) {
                if (i + 1 >= args.length) {
                    throw new IllegalArgumentException("missing value for " + arg);
                }
                value = args[++i];
            } else {
                throw new IllegalArgumentException("unrecognised argument " + arg);
            }
            switch (name) {
                case "--gateways" -> c.gateways = splitGateways(value);
                case "--control-api" -> c.controlApi = stripSlash(value);
                case "--database-url" -> c.databaseUrl = value;
                case "--operator-token" -> c.operatorToken = value;
                case "--devices" -> c.devices = parseInt(name, value);
                case "--rate" -> c.rate = parseDouble(name, value);
                case "--count" -> c.count = parseLong(name, value);
                case "--duration" -> c.durationSeconds = parseDouble(name, value);
                case "--warmup" -> c.warmupSeconds = parseDouble(name, value);
                case "--timeout-ms" -> c.timeoutMs = parseLong(name, value);
                case "--adapter-delay-ms" -> c.adapterDelayMs = parseInt(name, value);
                case "--run" -> c.runId = value;
                case "--per-command-out" -> c.perCommandOut = Path.of(value);
                case "--output" -> c.output = Path.of(value);
                case "--gc-log" -> c.gcLog = Path.of(value);
                case "--clients" -> c.clients = parseInt(name, value);
                case "--submit-threads" -> c.submitThreads = parseInt(name, value);
                case "--connect-rate" -> c.connectRate = parseInt(name, value);
                default -> throw new IllegalArgumentException("unrecognised argument " + name);
            }
        }
        c.validate();
        return c;
    }

    void validate() {
        if (gateways.isEmpty()) {
            throw new IllegalArgumentException("missing --gateways");
        }
        if (devices < 1) {
            throw new IllegalArgumentException("--devices must be >= 1");
        }
        if (output == null) {
            throw new IllegalArgumentException("missing --output");
        }
        if (perCommandOut != null && (idle || restThroughput)) {
            throw new IllegalArgumentException("--per-command-out requires open-loop command submissions");
        }
        if (idle && restThroughput) {
            throw new IllegalArgumentException("choose one of --idle and --rest-throughput");
        }
        if (runId == null || runId.isBlank()) {
            runId = UUID.randomUUID().toString().substring(0, 8);
        }
        if (!runId.matches("[A-Za-z0-9_-]+")) {
            throw new IllegalArgumentException("--run must match [A-Za-z0-9_-]+");
        }
        if (adapterDelayMs < 0) {
            throw new IllegalArgumentException("--adapter-delay-ms must be >= 0");
        }
        if (!(warmupSeconds >= 0) || Double.isInfinite(warmupSeconds) || warmupSeconds != Math.rint(warmupSeconds)) {
            throw new IllegalArgumentException("--warmup must be a whole number of seconds");
        }
        if (timeoutMs <= 0) {
            throw new IllegalArgumentException("--timeout-ms must be > 0");
        }
        if (connectRate < 0) {
            throw new IllegalArgumentException("--connect-rate must be >= 0");
        }
        if (submitThreads < 0) {
            throw new IllegalArgumentException("--submit-threads must be >= 0");
        }
        if (idle) {
            if (durationSeconds <= 0) {
                throw new IllegalArgumentException("--idle requires --duration > 0");
            }
            return;
        }
        if (controlApi == null || controlApi.isBlank()) {
            throw new IllegalArgumentException("missing --control-api");
        }
        if (databaseUrl == null || databaseUrl.isBlank()) {
            throw new IllegalArgumentException("missing --database-url");
        }
        if (operatorToken == null || operatorToken.isBlank()) {
            throw new IllegalArgumentException("--operator-token must not be blank");
        }
        if (restThroughput) {
            if (durationSeconds <= 0) {
                throw new IllegalArgumentException("--rest-throughput requires --duration > 0");
            }
            if (clients < 1) {
                throw new IllegalArgumentException("--clients must be >= 1");
            }
            return;
        }
        if (!(rate > 0) || Double.isInfinite(rate)) {
            throw new IllegalArgumentException("--rate must be > 0");
        }
        if (count <= 0) {
            if (!(durationSeconds > 0)) {
                throw new IllegalArgumentException("open-loop requires --count or --duration");
            }
            double product = rate * durationSeconds;
            if (product < 1 || product > Long.MAX_VALUE) {
                throw new IllegalArgumentException("rate * duration is not a positive command count");
            }
            count = (long) Math.floor(product);
        }
    }

    /** Fixed submit pool size, or 0 for one virtual thread per submitted command (the default). */
    int submitThreads() {
        return submitThreads;
    }

    String deviceId(int n) {
        return "perf-" + runId + "-" + n;
    }

    private static List<String> splitGateways(String value) {
        List<String> out = new ArrayList<>();
        for (String part : value.split(",")) {
            String addr = part.trim();
            if (addr.isEmpty()) {
                continue;
            }
            if (addr.indexOf(':') < 0) {
                throw new IllegalArgumentException("gateway address must be host:port: " + addr);
            }
            out.add(addr);
        }
        if (out.isEmpty()) {
            throw new IllegalArgumentException("--gateways is empty");
        }
        return List.copyOf(out);
    }

    private static String stripSlash(String value) {
        if (value == null) {
            return null;
        }
        while (value.endsWith("/")) {
            value = value.substring(0, value.length() - 1);
        }
        return value;
    }

    private static int parseInt(String name, String value) {
        try {
            return Integer.parseInt(value);
        } catch (NumberFormatException e) {
            throw new IllegalArgumentException(name + " is not an integer");
        }
    }

    private static long parseLong(String name, String value) {
        try {
            return Long.parseLong(value);
        } catch (NumberFormatException e) {
            throw new IllegalArgumentException(name + " is not an integer");
        }
    }

    private static double parseDouble(String name, String value) {
        try {
            return Double.parseDouble(value);
        } catch (NumberFormatException e) {
            throw new IllegalArgumentException(name + " is not a number");
        }
    }

    static final class HelpRequested extends RuntimeException {
        HelpRequested() {
            super(null, null, false, false);
        }
    }
}
