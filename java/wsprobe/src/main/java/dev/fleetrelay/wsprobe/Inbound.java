package dev.fleetrelay.wsprobe;

/**
 * One decoded server frame. Field matching follows {@code encoding/json}: case-insensitive names, the last
 * duplicate wins, unknown names are ignored, and a JSON null leaves a string empty. {@code payload} is the
 * raw JSON text, which is what wsprobe prints.
 */
final class Inbound {

    final String type;
    final String deviceId;
    final String payloadRaw;

    Inbound(String type, String deviceId, String payloadRaw) {
        this.type = type;
        this.deviceId = deviceId;
        this.payloadRaw = payloadRaw;
    }

    String stdoutLine() {
        return "ws type=" + type + " device=" + deviceId + " payload=" + payloadRaw + "\n";
    }

    static Inbound parse(String json) {
        Cursor c = new Cursor(json);
        c.skipWs();
        if (!c.eat('{')) {
            throw new ProbeFailure("invalid envelope");
        }
        String type = "";
        String device = "";
        String payload = "";
        c.skipWs();
        if (!c.eat('}')) {
            while (true) {
                c.skipWs();
                String key = c.string();
                c.skipWs();
                if (!c.eat(':')) {
                    throw new ProbeFailure("invalid envelope");
                }
                c.skipWs();
                int start = c.i;
                c.skipValue();
                String raw = json.substring(start, c.i);
                if (eq(key, "type")) {
                    type = asString(raw);
                } else if (eq(key, "device_id")) {
                    device = asString(raw);
                } else if (eq(key, "payload")) {
                    payload = raw;
                }
                c.skipWs();
                if (c.eat('}')) {
                    break;
                }
                if (!c.eat(',')) {
                    throw new ProbeFailure("invalid envelope");
                }
            }
        }
        c.rejectTrailing();
        return new Inbound(type, device, payload);
    }

    /** {@code payload.lease.lease_id}. A missing payload is Go's {@code unexpected end of JSON input}. */
    static String leaseId(String payloadRaw) {
        String lease = objectField(payloadRaw, "lease");
        if (lease == null || lease.equals("null")) {
            return "";
        }
        if (!lease.startsWith("{")) {
            throw new ProbeFailure("invalid payload");
        }
        String id = objectField(lease, "lease_id");
        if (id == null || id.equals("null")) {
            return "";
        }
        return asPayloadString(id);
    }

    static String commandId(String payloadRaw) {
        return payloadString(payloadRaw, "command_id");
    }

    static String commandStatus(String payloadRaw) {
        return payloadString(payloadRaw, "status");
    }

    private static String payloadString(String payloadRaw, String key) {
        String raw = objectField(payloadRaw, key);
        if (raw == null || raw.equals("null")) {
            return "";
        }
        return asPayloadString(raw);
    }

    /** Raw JSON of {@code key} inside an object, or null when the key is absent. */
    private static String objectField(String json, String key) {
        if (json == null || json.isEmpty()) {
            throw new ProbeFailure("unexpected end of JSON input");
        }
        if (json.equals("null")) {
            return null;
        }
        Cursor c = new Cursor(json);
        c.skipWs();
        if (!c.eat('{')) {
            throw new ProbeFailure("invalid payload");
        }
        String found = null;
        c.skipWs();
        if (c.eat('}')) {
            return null;
        }
        while (true) {
            c.skipWs();
            String name = c.string();
            c.skipWs();
            if (!c.eat(':')) {
                throw new ProbeFailure("invalid payload");
            }
            c.skipWs();
            int start = c.i;
            c.skipValue();
            if (eq(name, key)) {
                found = json.substring(start, c.i);
            }
            c.skipWs();
            if (c.eat('}')) {
                return found;
            }
            if (!c.eat(',')) {
                throw new ProbeFailure("invalid payload");
            }
        }
    }

    private static String asString(String raw) {
        if (raw.equals("null")) {
            return "";
        }
        if (!raw.startsWith("\"")) {
            throw new ProbeFailure("invalid envelope");
        }
        return decode(raw);
    }

    private static String asPayloadString(String raw) {
        if (!raw.startsWith("\"")) {
            throw new ProbeFailure("invalid payload");
        }
        return decode(raw);
    }

    private static boolean eq(String key, String name) {
        return key.equalsIgnoreCase(name);
    }

    static String decode(String quoted) {
        Cursor c = new Cursor(quoted);
        return c.string();
    }

    private static final class Cursor {
        private final String s;
        private int i;

        Cursor(String s) {
            this.s = s;
        }

        void skipWs() {
            while (i < s.length()) {
                char c = s.charAt(i);
                if (c == ' ' || c == '\n' || c == '\r' || c == '\t') {
                    i++;
                } else {
                    break;
                }
            }
        }

        boolean eat(char ch) {
            if (i < s.length() && s.charAt(i) == ch) {
                i++;
                return true;
            }
            return false;
        }

        /** {@code encoding/json} allows trailing whitespace and rejects any other trailing byte. */
        void rejectTrailing() {
            skipWs();
            if (i < s.length()) {
                throw new ProbeFailure("invalid character '" + s.charAt(i) + "' after top-level value");
            }
        }

        void skipValue() {
            if (i >= s.length()) {
                throw new ProbeFailure("invalid envelope");
            }
            char c = s.charAt(i);
            if (c == '"') {
                string();
            } else if (c == '{') {
                skipContainer('{', '}');
            } else if (c == '[') {
                skipContainer('[', ']');
            } else if (s.startsWith("true", i)) {
                i += 4;
            } else if (s.startsWith("false", i)) {
                i += 5;
            } else if (s.startsWith("null", i)) {
                i += 4;
            } else if (c == '-' || (c >= '0' && c <= '9')) {
                while (i < s.length()) {
                    char n = s.charAt(i);
                    if (n == ',' || n == '}' || n == ']' || n == ' ' || n == '\n' || n == '\r' || n == '\t') {
                        break;
                    }
                    i++;
                }
            } else {
                throw new ProbeFailure("invalid envelope");
            }
        }

        private void skipContainer(char open, char close) {
            i++;
            int depth = 1;
            boolean inString = false;
            boolean escape = false;
            while (i < s.length() && depth > 0) {
                char c = s.charAt(i);
                i++;
                if (inString) {
                    if (escape) {
                        escape = false;
                    } else if (c == '\\') {
                        escape = true;
                    } else if (c == '"') {
                        inString = false;
                    }
                    continue;
                }
                if (c == '"') {
                    inString = true;
                } else if (c == open) {
                    depth++;
                } else if (c == close) {
                    depth--;
                }
            }
            if (depth != 0) {
                throw new ProbeFailure("invalid envelope");
            }
        }

        String string() {
            if (!eat('"')) {
                throw new ProbeFailure("invalid envelope");
            }
            StringBuilder sb = new StringBuilder();
            while (i < s.length()) {
                char c = s.charAt(i);
                i++;
                if (c == '"') {
                    return sb.toString();
                }
                if (c != '\\') {
                    sb.append(c);
                    continue;
                }
                if (i >= s.length()) {
                    throw new ProbeFailure("invalid envelope");
                }
                char e = s.charAt(i);
                i++;
                switch (e) {
                    case '"', '\\', '/' -> sb.append(e);
                    case 'b' -> sb.append('\b');
                    case 'f' -> sb.append('\f');
                    case 'n' -> sb.append('\n');
                    case 'r' -> sb.append('\r');
                    case 't' -> sb.append('\t');
                    case 'u' -> sb.append(hex4());
                    default -> throw new ProbeFailure("invalid envelope");
                }
            }
            throw new ProbeFailure("invalid envelope");
        }

        private char hex4() {
            if (i + 4 > s.length()) {
                throw new ProbeFailure("invalid envelope");
            }
            int cp = 0;
            for (int n = 0; n < 4; n++) {
                char h = s.charAt(i++);
                int d = Character.digit(h, 16);
                if (d < 0) {
                    throw new ProbeFailure("invalid envelope");
                }
                cp = (cp << 4) + d;
            }
            return (char) cp;
        }
    }
}
