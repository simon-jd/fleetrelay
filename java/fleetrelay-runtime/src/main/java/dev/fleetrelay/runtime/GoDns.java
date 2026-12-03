package dev.fleetrelay.runtime;

import java.security.Security;

/**
 * Go's resolver keeps no cache. {@link #noNegativeCache()} turns off the JDK's negative lookup cache, which Go does
 * not have.
 */
public final class GoDns {

    private GoDns() {}

    /**
     * Sets {@code networkaddress.cache.negative.ttl} to {@code 0}. Go's resolver keeps no cache; the JDK keeps a
     * failed lookup for 10 s, so a name a container runtime withdraws while the container is stopped (Docker DNS
     * during a PostgreSQL restart) keeps failing for 10 s after it is back. The JDK reads the policy once
     * ({@code sun.net.InetAddressCachePolicy}, at the first name lookup of the process), so this must run before any
     * lookup. The positive cache ({@code networkaddress.cache.ttl}) stays as it is: it is not the cause.
     */
    public static void noNegativeCache() {
        Security.setProperty("networkaddress.cache.negative.ttl", "0");
    }
}
