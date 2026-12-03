package dev.fleetrelay.runtime;

import java.net.InetAddress;
import java.net.UnknownHostException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;

/**
 * Child process for {@link GoDnsTest}. Not a test class. The JVM is started with {@code -Djdk.net.hosts.file} so
 * lookups use that file and no DNS. Args: {@code with|without|late}, the hosts file, the missing name, and for
 * {@code late} the second name.
 */
public final class GoDnsMain {

    public static void main(String[] args) throws Exception {
        String mode = args[0];
        Path hosts = Path.of(args[1]);
        String name = args[2];
        switch (mode) {
            case "with" -> {
                GoDns.noNegativeCache();
                probe(hosts, name);
            }
            case "without" -> probe(hosts, name);
            case "late" -> {
                System.out.println("prime=" + lookup(name));
                GoDns.noNegativeCache();
                probe(hosts, args[3]);
            }
            default -> throw new IllegalArgumentException(mode);
        }
    }

    /** A missing name must fail. Then the name is added and looked up again at once. */
    private static void probe(Path hosts, String name) throws Exception {
        String first = lookup(name);
        System.out.println("first=" + first);
        System.out.flush();
        if (!"UnknownHostException".equals(first)) {
            System.exit(2);
        }
        Files.writeString(hosts, "127.0.0.1 " + name + "\n", StandardOpenOption.APPEND);
        System.out.println("second=" + lookup(name));
        System.out.flush();
    }

    private static String lookup(String name) {
        try {
            return InetAddress.getByName(name).getHostAddress();
        } catch (UnknownHostException e) {
            return "UnknownHostException";
        }
    }

    private GoDnsMain() {}
}
