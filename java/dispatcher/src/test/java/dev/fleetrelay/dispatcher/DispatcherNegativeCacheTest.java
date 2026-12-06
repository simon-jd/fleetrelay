package dev.fleetrelay.dispatcher;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

class DispatcherNegativeCacheTest {

    @Test
    void effectivePolicyAfterPeerLookup(@TempDir Path dir) throws Exception {
        Path hosts = Files.writeString(dir.resolve("hosts-解析"), "127.0.0.1 cache-peer.invalid\n");
        Path log = dir.resolve("child.log");
        try (ServerSocket listener = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
            listener.setSoTimeout(30_000);
            String peer = "cache-peer.invalid:" + listener.getLocalPort();
            ProcessBuilder builder = new ProcessBuilder(
                    Path.of(System.getProperty("java.home"), "bin", "java").toString(),
                    "-Djdk.net.hosts.file=" + hosts, "--add-exports", "java.base/sun.net=ALL-UNNAMED",
                    "-cp", System.getProperty("java.class.path"), DispatcherNegativeCacheTest.class.getName());
            builder.environment().clear();
            builder.environment().put("LC_ALL", "C.UTF-8");
            builder.environment().put("DATABASE_URL", "postgres://probe:probe@" + peer + "/probe?sslmode=disable");
            builder.environment().put("METRICS_ADDR", "127.0.0.1:0");
            Process child = builder.redirectErrorStream(true).redirectOutput(log.toFile()).start();
            try (Socket connection = listener.accept()) {
                // The service resolved the hosts-file name and connected. Hold its handshake here.
                child.getOutputStream().write(1);
                child.getOutputStream().flush();
                assertTrue(child.waitFor(10, TimeUnit.SECONDS), "child did not report its policy");
                String output = Files.readString(log);
                assertEquals(0, child.exitValue(), output);
                String policy = output.lines().filter(line -> line.startsWith("negative=")).findFirst().orElse("");
                assertEquals("negative=0", policy, output);
            } catch (SocketTimeoutException timeout) {
                throw new AssertionError("No connection from the service:\n" + Files.readString(log), timeout);
            } finally {
                child.destroyForcibly().waitFor();
            }
        }
    }

    /** Child entry. The parent signals only after accepting the service's connection. */
    public static void main(String[] args) throws Exception {
        Thread.ofPlatform().start(() -> DispatcherApplication.main(args));
        if (System.in.read() == 1) {
            Object policy = Class.forName("sun.net.InetAddressCachePolicy").getMethod("getNegative").invoke(null);
            System.out.println("negative=" + policy);
            System.out.flush();
            Runtime.getRuntime().halt(0);
        }
    }
}
