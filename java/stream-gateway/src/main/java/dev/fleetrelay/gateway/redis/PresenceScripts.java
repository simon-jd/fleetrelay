package dev.fleetrelay.gateway.redis;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;

/** Byte-identical copies of the Lua scripts in {@code cmd/stream-gateway/main.go}. */
public final class PresenceScripts {

    /**
     * Leading newline, no trailing newline. The indented lines are two spaces, matching the Go raw string.
     */
    public static final String REFRESH = "\n"
            + "local current = redis.call('GET', KEYS[1])\n"
            + "if current == ARGV[1] then\n"
            + "  redis.call('PEXPIRE', KEYS[1], ARGV[2])\n"
            + "  return 1\n"
            + "end\n"
            + "if not current then\n"
            + "  redis.call('SET', KEYS[1], ARGV[1], 'PX', ARGV[2], 'NX')\n"
            + "  return 1\n"
            + "end\n"
            + "return -1";

    public static final String DELETE =
            "if redis.call('GET',KEYS[1])==ARGV[1] then return redis.call('DEL',KEYS[1]) else return 0 end";

    private PresenceScripts() {}

    public static String sha1Hex(String script) {
        try {
            byte[] digest = MessageDigest.getInstance("SHA-1").digest(script.getBytes(StandardCharsets.UTF_8));
            StringBuilder hex = new StringBuilder(digest.length * 2);
            for (byte b : digest) {
                hex.append(Character.forDigit((b >> 4) & 0xf, 16));
                hex.append(Character.forDigit(b & 0xf, 16));
            }
            return hex.toString();
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException("SHA-1", e);
        }
    }
}
