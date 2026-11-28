package dev.fleetrelay.gateway.ws;

/**
 * Go 1.26 {@code netip.ParseAddr}, ported for the error texts that {@code net/url} puts into a bracketed host's
 * {@code invalid host: ...} error. Input strings hold one wire byte per char.
 */
final class GoNetip {

    private GoNetip() {}

    /** Null when the address parses, otherwise Go's {@code parseAddrError.Error()} text. */
    static String parseAddr(String s) {
        for (int i = 0; i < s.length(); i++) {
            switch (s.charAt(i)) {
                case '.':
                    return parseIPv4(s, 0, s.length());
                case ':':
                    return parseIPv6(s);
                case '%':
                    return err(s, "missing IPv6 address", null);
                default:
                    break;
            }
        }
        return err(s, "unable to parse IP", null);
    }

    /** {@code Addr.Is4()} for an address that parsed: only the dotted IPv4 form is a 4-byte address. */
    static boolean is4(String s) {
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == ':') {
                return false;
            }
            if (c == '.') {
                return true;
            }
        }
        return false;
    }

    private static String err(String in, String msg, String at) {
        String base = "ParseAddr(" + WsOrigin.quote(in) + "): " + msg;
        return at == null || at.isEmpty() ? base : base + " (at " + WsOrigin.quote(at) + ")";
    }

    /** {@code parseIPv4Fields(in, off, end)}. */
    private static String parseIPv4(String in, int off, int end) {
        String s = in.substring(off, end);
        int val = 0;
        int pos = 0;
        int digLen = 0;
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c >= '0' && c <= '9') {
                if (digLen == 1 && val == 0) {
                    return err(in, "IPv4 field has octet with leading zero", null);
                }
                val = val * 10 + (c - '0');
                digLen++;
                if (val > 255) {
                    return err(in, "IPv4 field has value >255", null);
                }
            } else if (c == '.') {
                if (i == 0 || i == s.length() - 1 || s.charAt(i - 1) == '.') {
                    return err(in, "IPv4 field must have at least one digit", s.substring(i));
                }
                if (pos == 3) {
                    return err(in, "IPv4 address too long", null);
                }
                pos++;
                val = 0;
                digLen = 0;
            } else {
                return err(in, "unexpected character", s.substring(i));
            }
        }
        if (pos < 3) {
            return err(in, "IPv4 address too short", null);
        }
        return null;
    }

    private static String parseIPv6(String in) {
        String s = in;
        String zone = "";
        int pct = s.indexOf('%');
        if (pct != -1) {
            zone = s.substring(pct + 1);
            s = s.substring(0, pct);
            if (zone.isEmpty()) {
                return err(in, "zone must be a non-empty string", null);
            }
        }
        int ellipsis = -1;
        if (s.length() >= 2 && s.charAt(0) == ':' && s.charAt(1) == ':') {
            ellipsis = 0;
            s = s.substring(2);
            if (s.isEmpty()) {
                return null;
            }
        }
        int i = 0;
        while (i < 16) {
            int off = 0;
            long acc = 0;
            for (; off < s.length(); off++) {
                char c = s.charAt(off);
                int h = GoScanner.hex(c);
                if (h < 0) {
                    break;
                }
                acc = (acc << 4) + h;
                if (off > 3) {
                    return err(in, "each group must have 4 or less digits", s);
                }
                if (acc > 0xFFFF) {
                    return err(in, "IPv6 field has value >=2^16", s);
                }
            }
            if (off == 0) {
                return err(in, "each colon-separated field must have at least one digit", s);
            }
            if (off < s.length() && s.charAt(off) == '.') {
                if (ellipsis < 0 && i != 12) {
                    return err(in, "embedded IPv4 address must replace the final 2 fields of the address", s);
                }
                if (i + 4 > 16) {
                    return err(in, "too many hex fields to fit an embedded IPv4 at the end of the address", s);
                }
                int end = in.length();
                if (!zone.isEmpty()) {
                    end -= zone.length() + 1;
                }
                String e = parseIPv4(in, end - s.length(), end);
                if (e != null) {
                    return e;
                }
                s = "";
                i += 4;
                break;
            }
            i += 2;
            s = s.substring(off);
            if (s.isEmpty()) {
                break;
            }
            if (s.charAt(0) != ':') {
                return err(in, "unexpected character, want colon", s);
            } else if (s.length() == 1) {
                return err(in, "colon must be followed by more characters", s);
            }
            s = s.substring(1);
            if (s.charAt(0) == ':') {
                if (ellipsis >= 0) {
                    return err(in, "multiple :: in address", s);
                }
                ellipsis = i;
                s = s.substring(1);
                if (s.isEmpty()) {
                    break;
                }
            }
        }
        if (!s.isEmpty()) {
            return err(in, "trailing garbage after address", s);
        }
        if (i < 16) {
            if (ellipsis < 0) {
                return err(in, "address string too short", null);
            }
        } else if (ellipsis >= 0) {
            return err(in, "the :: must expand to at least one field of zeros", null);
        }
        return null;
    }
}
