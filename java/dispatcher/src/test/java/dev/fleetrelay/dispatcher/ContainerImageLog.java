package dev.fleetrelay.dispatcher;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import org.junit.platform.engine.TestExecutionResult;
import org.junit.platform.engine.support.descriptor.ClassSource;
import org.junit.platform.launcher.TestExecutionListener;
import org.junit.platform.launcher.TestIdentifier;
import org.junit.platform.launcher.TestPlan;

/**
 * Records each running test class's containers from this JVM's Testcontainers session, so the P3-3 evidence can tie
 * a run to the PostgreSQL and Redis image IDs it used. Inert unless {@code FLEETRELAY_P3_3_IMAGE_LOG} is {@code 1}:
 * then it starts no thread, runs no command and does not touch {@code DockerClientFactory}.
 */
public final class ContainerImageLog implements TestExecutionListener {

    private static final DateTimeFormatter UTC = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'")
            .withZone(ZoneOffset.UTC);
    private static final Path FILE = Path.of("target", "it-evidence", "container-images.tsv");

    private final Object lock = new Object();
    private final Map<String, String> images = new HashMap<>();
    private final Set<String> seen = new HashSet<>();
    private volatile String current;
    private volatile boolean stop;
    private volatile Process proc;
    private Thread poller;
    private String sessionId;

    @Override
    public void executionStarted(TestIdentifier id) {
        String name = className(id);
        if (name == null) {
            return;
        }
        current = name;
        synchronized (lock) {
            if (poller == null) {
                poller = new Thread(this::loop, "container-image-log");
                poller.setDaemon(true);
                poller.start();
            }
        }
        scan();
    }

    @Override
    public void executionFinished(TestIdentifier id, TestExecutionResult result) {
        String name = className(id);
        if (name == null) {
            return;
        }
        scan();
        if (name.equals(current)) {
            current = null;
        }
    }

    @Override
    public void testPlanExecutionFinished(TestPlan plan) {
        if (!on()) {
            return;
        }
        stop = true;
        Process child = proc;
        if (child != null) {
            child.destroyForcibly();
        }
        Thread thread = poller;
        if (thread == null) {
            return;
        }
        thread.interrupt();
        try {
            thread.join(5_000);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    private static boolean on() {
        return "1".equals(System.getenv("FLEETRELAY_P3_3_IMAGE_LOG"));
    }

    private static String className(TestIdentifier id) {
        if (!on() || !(id.getSource().orElse(null) instanceof ClassSource source)) {
            return null;
        }
        String name = source.getClassName();
        int dot = name.lastIndexOf('.');
        return dot < 0 ? name : name.substring(dot + 1);
    }

    private void loop() {
        while (!stop) {
            if (current != null) {
                scan();
            }
            try {
                Thread.sleep(250);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                return;
            }
        }
    }

    private void scan() {
        String cls = current;
        if (cls == null || stop) {
            return;
        }
        String listed = docker("docker", "ps", "-q", "--no-trunc", "--filter",
                "label=org.testcontainers.sessionId=" + session());
        if (listed == null) {
            return;
        }
        for (String raw : listed.split("\n")) {
            String id = raw.trim();
            if (!id.matches("[0-9a-f]{64}")) {
                continue;
            }
            String info;
            synchronized (lock) {
                if (seen.contains(cls + "\0" + id)) {
                    continue;
                }
                info = images.get(id);
            }
            if (info == null) {
                info = inspect(id);
                synchronized (lock) {
                    images.putIfAbsent(id, info);
                    info = images.get(id);
                }
            }
            if (info.isEmpty()) {
                continue;
            }
            synchronized (lock) {
                if (!seen.add(cls + "\0" + id)) {
                    continue;
                }
            }
            write(cls, id, info);
        }
    }

    /** Tag and image id, or empty when inspect fails. A failure is cached so the command runs once. */
    private String inspect(String id) {
        String text = docker("docker", "inspect", "--type", "container", "--format",
                "{{.Config.Image}}\t{{.Image}}", id);
        if (text == null) {
            return "";
        }
        String line = text.trim();
        int tab = line.indexOf('\t');
        if (tab <= 0 || tab == line.length() - 1) {
            System.err.println("container image log: unexpected inspect output for " + id);
            return "";
        }
        return line.substring(0, tab) + "\t" + line.substring(tab + 1).trim();
    }

    private void write(String cls, String id, String tagAndImage) {
        String utc = UTC.format(Instant.now());
        String module = Path.of("").toAbsolutePath().getFileName().toString();
        String row = utc + "\t" + module + "\t" + cls + "\t" + id + "\t" + tagAndImage + "\n";
        synchronized (lock) {
            try {
                Files.createDirectories(FILE.getParent());
                if (Files.notExists(FILE)) {
                    row = "utc\tmodule\tclass\tcontainer\ttag\timage\n" + row;
                }
                Files.writeString(FILE, row, StandardCharsets.UTF_8, StandardOpenOption.CREATE,
                        StandardOpenOption.APPEND);
            } catch (Exception e) {
                System.err.println("container image log: " + e.getMessage());
            }
        }
    }

    private String session() {
        synchronized (lock) {
            if (sessionId == null) {
                sessionId = org.testcontainers.DockerClientFactory.SESSION_ID;
            }
            return sessionId;
        }
    }

    private String docker(String... args) {
        if (stop) {
            return null;
        }
        try {
            Process child = new ProcessBuilder(args).redirectErrorStream(true).start();
            proc = child;
            String text = new String(child.getInputStream().readAllBytes(), StandardCharsets.UTF_8);
            int code = child.waitFor();
            if (proc == child) {
                proc = null;
            }
            if (code != 0 && !stop) {
                System.err.println("container image log: " + String.join(" ", args) + " -> " + code);
                if (!text.isBlank()) {
                    System.err.println(text.strip());
                }
            }
            return code == 0 ? text : null;
        } catch (Exception e) {
            if (e instanceof InterruptedException) {
                Thread.currentThread().interrupt();
            } else if (!stop) {
                System.err.println("container image log: " + e.getMessage());
            }
            return null;
        }
    }
}
