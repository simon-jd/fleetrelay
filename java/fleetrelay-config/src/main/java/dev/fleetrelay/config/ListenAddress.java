package dev.fleetrelay.config;

import java.io.BufferedReader;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.Map;
import java.util.Objects;

/**
 * Go's TCP listen-address parser: {@code net.SplitHostPort} plus {@code net.LookupPort("tcp", port)} plus the
 * host/zone split {@code net.Listen} applies before DNS.
 *
 * <p>An empty host is the wildcard (Go's {@code ":8080"}). A host that is not a literal IP is returned unresolved;
 * {@code net.Listen} would look it up, and that lookup is not part of the syntax. Service names ({@code :http})
 * resolve through Go's builtin table overlaid with {@code /etc/services}, which is what {@code LookupPort} returns
 * for the names the services use. An empty address is port {@code 0} on the wildcard, matching
 * {@code internetAddrList} for {@code ""}; {@code http.Server} itself rewrites an empty {@code Addr} to
 * {@code :http} before listen, and none of the FleetRelay defaults are empty.
 */
public record ListenAddress(String host, String zone, int port) {

    /** Go's builtin {@code tcp} service table ({@code net/lookup.go}), used when {@code /etc/services} has no entry. */
    private static final Map<String, Integer> BUILTIN_TCP = Map.ofEntries(
            Map.entry("ftp", 21),
            Map.entry("ftps", 990),
            Map.entry("gopher", 70),
            Map.entry("http", 80),
            Map.entry("https", 443),
            Map.entry("imap2", 143),
            Map.entry("imap3", 220),
            Map.entry("imaps", 993),
            Map.entry("pop3", 110),
            Map.entry("pop3s", 995),
            Map.entry("smtp", 25),
            Map.entry("submissions", 465),
            Map.entry("ssh", 22),
            Map.entry("telnet", 23));

    private static final Map<String, Integer> TCP_SERVICES = loadTcpServices(Path.of("/etc/services"));

    /** {@code 1<<30}. {@code parsePort} saturates here the way Go does, then {@code LookupPort} rejects it. */
    private static final long PORT_CUTOFF = 1L << 30;

    private static final long PORT_MAX_UINT32 = 0xFFFFFFFFL;

    public ListenAddress {
        Objects.requireNonNull(host, "host");
        Objects.requireNonNull(zone, "zone");
        if (port < 0 || port > 65535) {
            throw new IllegalArgumentException("port out of range: " + port);
        }
    }

    /**
     * Parses {@code address} the way {@code net.Listen("tcp", address)} parses it before resolving a hostname.
     * The exception message is Go's {@code AddrError} or {@code DNSError} text.
     */
    public static ListenAddress parse(String address) {
        Objects.requireNonNull(address, "address");
        if (address.isEmpty()) {
            return new ListenAddress("", "", 0);
        }
        HostPort split = splitHostPort(address);
        int port = lookupTcpPort(TCP_SERVICES, split.port());
        HostZone hz = splitHostZone(split.host());
        return new ListenAddress(hz.host(), hz.zone(), port);
    }

    /**
     * The address in Go's {@code JoinHostPort} form, with an IPv6 zone kept inside the brackets
     * ({@code [::1%lo0]:80}, {@code :8080}).
     */
    public String goListenForm() {
        String withZone = zone.isEmpty() ? host : host + "%" + zone;
        if (withZone.indexOf(':') >= 0) {
            return "[" + withZone + "]:" + port;
        }
        return withZone + ":" + port;
    }

    /** Package-visible so a test can point the {@code /etc/services} parser at a fixture file. */
    static Map<String, Integer> loadTcpServices(Path path) {
        Map<String, Integer> tcp = new HashMap<>(BUILTIN_TCP);
        if (!Files.isRegularFile(path)) {
            return Map.copyOf(tcp);
        }
        try (BufferedReader reader = Files.newBufferedReader(path)) {
            String line;
            while ((line = reader.readLine()) != null) {
                int hash = line.indexOf('#');
                if (hash >= 0) {
                    line = line.substring(0, hash);
                }
                String[] fields = splitFields(line);
                if (fields.length < 2) {
                    continue;
                }
                String portnet = fields[1];
                Dtoi parsed = dtoi(portnet);
                if (!parsed.ok() || parsed.n() <= 0 || parsed.i() >= portnet.length() || portnet.charAt(parsed.i()) != '/') {
                    continue;
                }
                String network = portnet.substring(parsed.i() + 1);
                if (!"tcp".equals(network)) {
                    continue;
                }
                for (int i = 0; i < fields.length; i++) {
                    if (i != 1) {
                        tcp.put(fields[i], parsed.n());
                    }
                }
            }
        } catch (IOException e) {
            throw new IllegalStateException("read " + path, e);
        }
        return Map.copyOf(tcp);
    }

    /** {@code net.LookupPort("tcp", service)} against an already loaded service table. */
    static int lookupTcpPort(Map<String, Integer> tcp, String service) {
        PortParse parsed = parsePort(service);
        int port = parsed.port();
        if (parsed.needsLookup()) {
            Integer found = tcp.get(asciiLower(service));
            if (found == null) {
                throw new IllegalArgumentException("lookup tcp/" + service + ": unknown port");
            }
            port = found;
        }
        if (port < 0 || port > 65535) {
            throw new IllegalArgumentException("address " + service + ": invalid port");
        }
        return port;
    }

    private static HostPort splitHostPort(String hostport) {
        final String missingPort = "missing port in address";
        final String tooManyColons = "too many colons in address";
        int colon = hostport.lastIndexOf(':');
        if (colon < 0) {
            throw addr(hostport, missingPort);
        }
        String host;
        int bracketFrom = 0;
        int closeFrom = 0;
        if (hostport.charAt(0) == '[') {
            int end = hostport.indexOf(']');
            if (end < 0) {
                throw addr(hostport, "missing ']' in address");
            }
            if (end + 1 == hostport.length()) {
                throw addr(hostport, missingPort);
            } else if (end + 1 != colon) {
                if (hostport.charAt(end + 1) == ':') {
                    throw addr(hostport, tooManyColons);
                }
                throw addr(hostport, missingPort);
            }
            host = hostport.substring(1, end);
            bracketFrom = 1;
            closeFrom = end + 1;
        } else {
            host = hostport.substring(0, colon);
            if (host.indexOf(':') >= 0) {
                throw addr(hostport, tooManyColons);
            }
        }
        if (hostport.indexOf('[', bracketFrom) >= 0) {
            throw addr(hostport, "unexpected '[' in address");
        }
        if (hostport.indexOf(']', closeFrom) >= 0) {
            throw addr(hostport, "unexpected ']' in address");
        }
        return new HostPort(host, hostport.substring(colon + 1));
    }

    /** Go {@code splitHostZone}: the zone starts after the last {@code %} when that {@code %} is not at index 0. */
    private static HostZone splitHostZone(String host) {
        int i = host.lastIndexOf('%');
        if (i > 0) {
            return new HostZone(host.substring(0, i), host.substring(i + 1));
        }
        return new HostZone(host, "");
    }

    /**
     * Go {@code parsePort}. Empty means port 0. A non-digit makes the whole service a name lookup.
     *
     * <p>The running total is a Go {@code uint32}. {@code n*10} and {@code n+digit} wrap modulo 2^32, and a
     * multiply that wraps does not stop the scan, so a later non-digit still requests a lookup. Crossing
     * {@code 1<<30}, or an addition that wraps, saturates and stops.
     */
    private static PortParse parsePort(String service) {
        if (service.isEmpty()) {
            return new PortParse(0, false);
        }
        boolean neg = false;
        String digits = service;
        if (digits.charAt(0) == '+') {
            digits = digits.substring(1);
        } else if (digits.charAt(0) == '-') {
            neg = true;
            digits = digits.substring(1);
        }
        long n = 0;
        for (int i = 0; i < digits.length(); ) {
            char d = digits.charAt(i);
            if (d < '0' || d > '9') {
                return new PortParse(0, true);
            }
            d -= '0';
            if (Long.compareUnsigned(n, PORT_CUTOFF) >= 0) {
                n = PORT_MAX_UINT32;
                break;
            }
            // uint32 multiply wraps. Do this before the overflow test: a wrapped product stays in range
            // and the scan continues (Go src/net/port.go).
            n = (n * 10) & PORT_MAX_UINT32;
            long nn = (n + d) & PORT_MAX_UINT32;
            if (Long.compareUnsigned(nn, n) < 0 || Long.compareUnsigned(nn, PORT_MAX_UINT32) > 0) {
                n = PORT_MAX_UINT32;
                break;
            }
            n = nn;
            i++;
        }
        int port;
        if (!neg && n >= PORT_CUTOFF) {
            port = (int) (PORT_CUTOFF - 1);
        } else if (neg && n > PORT_CUTOFF) {
            port = (int) PORT_CUTOFF;
        } else {
            port = (int) n;
        }
        if (neg) {
            port = -port;
        }
        return new PortParse(port, false);
    }

    private static String asciiLower(String s) {
        StringBuilder out = new StringBuilder(s.length());
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c >= 'A' && c <= 'Z') {
                c = (char) (c + ('a' - 'A'));
            }
            out.append(c);
        }
        return out.toString();
    }

    /** Go {@code getFields}: split on space, CR, tab and LF, with no empty pieces. */
    private static String[] splitFields(String s) {
        java.util.ArrayList<String> out = new java.util.ArrayList<>();
        int i = 0;
        while (i < s.length()) {
            char c = s.charAt(i);
            if (c == ' ' || c == '\r' || c == '\t' || c == '\n') {
                i++;
                continue;
            }
            int j = i + 1;
            while (j < s.length()) {
                char d = s.charAt(j);
                if (d == ' ' || d == '\r' || d == '\t' || d == '\n') {
                    break;
                }
                j++;
            }
            out.add(s.substring(i, j));
            i = j;
        }
        return out.toArray(String[]::new);
    }

    /** Go {@code dtoi}. {@code n >= 0xFFFFFF} fails the services-file line. */
    private static Dtoi dtoi(String s) {
        final int big = 0xFFFFFF;
        int n = 0;
        int i = 0;
        for (; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c < '0' || c > '9') {
                break;
            }
            n = n * 10 + (c - '0');
            if (n >= big) {
                return new Dtoi(big, i, false);
            }
        }
        if (i == 0) {
            return new Dtoi(0, 0, false);
        }
        return new Dtoi(n, i, true);
    }

    private static IllegalArgumentException addr(String address, String why) {
        if (address.isEmpty()) {
            return new IllegalArgumentException(why);
        }
        return new IllegalArgumentException("address " + address + ": " + why);
    }

    private record HostPort(String host, String port) {}

    private record HostZone(String host, String zone) {}

    private record PortParse(int port, boolean needsLookup) {}

    private record Dtoi(int n, int i, boolean ok) {}
}
