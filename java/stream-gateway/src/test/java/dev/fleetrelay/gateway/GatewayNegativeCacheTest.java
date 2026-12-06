package dev.fleetrelay.gateway;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

class GatewayNegativeCacheTest {

    @Test
    void effectivePolicyAfterBindAddressLookup(@TempDir Path dir) throws Exception {
        Path hosts = Files.createFile(dir.resolve("hosts-解析"));
        Path log = dir.resolve("child.log");
        ProcessBuilder builder = new ProcessBuilder(
                Path.of(System.getProperty("java.home"), "bin", "java").toString(),
                "-Djdk.net.hosts.file=" + hosts, "--add-exports", "java.base/sun.net=ALL-UNNAMED",
                "-cp", System.getProperty("java.class.path"), GatewayNegativeCacheTest.class.getName());
        builder.environment().clear();
        builder.environment().put("LC_ALL", "C.UTF-8");
        builder.environment().put("HTTP_ADDR", "gateway-bind.invalid:0");
        builder.environment().put("GRPC_ADDR", "127.0.0.1:0");
        Process child = builder.redirectErrorStream(true).redirectOutput(log.toFile()).start();
        try {
            assertTrue(child.waitFor(30, TimeUnit.SECONDS), "gateway did not exit after the failed lookup");
            String output = Files.readString(log);
            assertEquals(1, child.exitValue(), output);
            assertTrue(output.lines().anyMatch(line -> line.contains("java.net.UnknownHostException")
                    && line.contains("gateway-bind.invalid") && line.contains(hosts.toString())), output);
            String policy = output.lines().filter(line -> line.startsWith("negative=")).findFirst().orElse("");
            assertEquals("negative=0", policy, output);
        } finally {
            child.destroyForcibly().waitFor();
        }
    }

    /** The failed startup exits from main. Sample the effective policy during that exit. */
    public static void main(String[] args) {
        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
            try {
                Object policy = Class.forName("sun.net.InetAddressCachePolicy").getMethod("getNegative").invoke(null);
                System.out.println("negative=" + policy);
            } catch (ReflectiveOperationException error) {
                throw new AssertionError(error);
            }
        }));
        Thread.ofPlatform().start(() -> GatewayApplication.main(args));
    }
}
