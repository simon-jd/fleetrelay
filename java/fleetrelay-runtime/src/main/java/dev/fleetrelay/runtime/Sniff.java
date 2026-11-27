package dev.fleetrelay.runtime;

/** Port of {@code net/http/sniff.go} from the Go toolchain. At most 512 bytes are examined. */
final class Sniff {

    private static final int SNIFF_LEN = 512;

    private Sniff() {}

    static String detect(byte[] data) {
        if (data == null) {
            data = new byte[0];
        }
        if (data.length > SNIFF_LEN) {
            byte[] clipped = new byte[SNIFF_LEN];
            System.arraycopy(data, 0, clipped, 0, SNIFF_LEN);
            data = clipped;
        }
        int firstNonWs = 0;
        while (firstNonWs < data.length && isWs(data[firstNonWs])) {
            firstNonWs++;
        }
        for (Sig sig : SIGNATURES) {
            String contentType = sig.match(data, firstNonWs);
            if (!contentType.isEmpty()) {
                return contentType;
            }
        }
        return "application/octet-stream";
    }

    private static boolean isWs(byte b) {
        return b == '\t' || b == '\n' || b == '\f' || b == '\r' || b == ' ';
    }

    private static boolean isTt(byte b) {
        return b == ' ' || b == '>';
    }

    private interface Sig {
        String match(byte[] data, int firstNonWs);
    }

    private record Exact(byte[] sig, String contentType) implements Sig {
        @Override
        public String match(byte[] data, int firstNonWs) {
            if (data.length < sig.length) {
                return "";
            }
            for (int i = 0; i < sig.length; i++) {
                if (data[i] != sig[i]) {
                    return "";
                }
            }
            return contentType;
        }
    }

    private record Masked(byte[] mask, byte[] pat, boolean skipWs, String contentType) implements Sig {
        @Override
        public String match(byte[] data, int firstNonWs) {
            if (skipWs) {
                byte[] sliced = new byte[data.length - firstNonWs];
                System.arraycopy(data, firstNonWs, sliced, 0, sliced.length);
                data = sliced;
            }
            if (pat.length != mask.length || data.length < pat.length) {
                return "";
            }
            for (int i = 0; i < pat.length; i++) {
                if ((data[i] & mask[i]) != pat[i]) {
                    return "";
                }
            }
            return contentType;
        }
    }

    private record Html(byte[] prefix) implements Sig {
        @Override
        public String match(byte[] data, int firstNonWs) {
            int len = data.length - firstNonWs;
            if (len < prefix.length + 1) {
                return "";
            }
            for (int i = 0; i < prefix.length; i++) {
                byte expected = prefix[i];
                byte actual = data[firstNonWs + i];
                if (expected >= 'A' && expected <= 'Z') {
                    actual &= 0xDF;
                }
                if (expected != actual) {
                    return "";
                }
            }
            if (!isTt(data[firstNonWs + prefix.length])) {
                return "";
            }
            return "text/html; charset=utf-8";
        }
    }

    private static final class Mp4 implements Sig {
        @Override
        public String match(byte[] data, int firstNonWs) {
            if (data.length < 12) {
                return "";
            }
            int boxSize = ((data[0] & 0xff) << 24) | ((data[1] & 0xff) << 16) | ((data[2] & 0xff) << 8) | (data[3] & 0xff);
            if (boxSize < 0 || data.length < boxSize || boxSize % 4 != 0) {
                return "";
            }
            if (data[4] != 'f' || data[5] != 't' || data[6] != 'y' || data[7] != 'p') {
                return "";
            }
            for (int start = 8; start < boxSize; start += 4) {
                if (start == 12) {
                    continue;
                }
                if (start + 3 <= data.length && data[start] == 'm' && data[start + 1] == 'p' && data[start + 2] == '4') {
                    return "video/mp4";
                }
            }
            return "";
        }
    }

    private static final class Text implements Sig {
        @Override
        public String match(byte[] data, int firstNonWs) {
            for (int i = firstNonWs; i < data.length; i++) {
                int b = data[i] & 0xff;
                if (b <= 0x08 || b == 0x0B || (b >= 0x0E && b <= 0x1A) || (b >= 0x1C && b <= 0x1F)) {
                    return "";
                }
            }
            return "text/plain; charset=utf-8";
        }
    }

    private static byte[] b(int... values) {
        byte[] out = new byte[values.length];
        for (int i = 0; i < values.length; i++) {
            out[i] = (byte) values[i];
        }
        return out;
    }

    private static byte[] ascii(String text) {
        return text.getBytes(java.nio.charset.StandardCharsets.US_ASCII);
    }

    private static byte[] ff(int n) {
        byte[] out = new byte[n];
        for (int i = 0; i < n; i++) {
            out[i] = (byte) 0xFF;
        }
        return out;
    }

    private static final Sig[] SIGNATURES = signatures();

    private static Sig[] signatures() {
        byte[] fontMask = new byte[36];
        fontMask[34] = (byte) 0xFF;
        fontMask[35] = (byte) 0xFF;
        return new Sig[] {
            new Html(ascii("<!DOCTYPE HTML")),
            new Html(ascii("<HTML")),
            new Html(ascii("<HEAD")),
            new Html(ascii("<SCRIPT")),
            new Html(ascii("<IFRAME")),
            new Html(ascii("<H1")),
            new Html(ascii("<DIV")),
            new Html(ascii("<FONT")),
            new Html(ascii("<TABLE")),
            new Html(ascii("<A")),
            new Html(ascii("<STYLE")),
            new Html(ascii("<TITLE")),
            new Html(ascii("<B")),
            new Html(ascii("<BODY")),
            new Html(ascii("<BR")),
            new Html(ascii("<P")),
            new Html(ascii("<!--")),
            new Masked(ff(5), ascii("<?xml"), true, "text/xml; charset=utf-8"),
            new Exact(ascii("%PDF-"), "application/pdf"),
            new Exact(ascii("%!PS-Adobe-"), "application/postscript"),
            new Masked(b(0xFF, 0xFF, 0x00, 0x00), b(0xFE, 0xFF, 0x00, 0x00), false, "text/plain; charset=utf-16be"),
            new Masked(b(0xFF, 0xFF, 0x00, 0x00), b(0xFF, 0xFE, 0x00, 0x00), false, "text/plain; charset=utf-16le"),
            new Masked(b(0xFF, 0xFF, 0xFF, 0x00), b(0xEF, 0xBB, 0xBF, 0x00), false, "text/plain; charset=utf-8"),
            new Exact(b(0x00, 0x00, 0x01, 0x00), "image/x-icon"),
            new Exact(b(0x00, 0x00, 0x02, 0x00), "image/x-icon"),
            new Exact(ascii("BM"), "image/bmp"),
            new Exact(ascii("GIF87a"), "image/gif"),
            new Exact(ascii("GIF89a"), "image/gif"),
            new Masked(
                    b(0xFF, 0xFF, 0xFF, 0xFF, 0x00, 0x00, 0x00, 0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF),
                    b('R', 'I', 'F', 'F', 0, 0, 0, 0, 'W', 'E', 'B', 'P', 'V', 'P'),
                    false,
                    "image/webp"),
            new Exact(b(0x89, 'P', 'N', 'G', 0x0D, 0x0A, 0x1A, 0x0A), "image/png"),
            new Exact(b(0xFF, 0xD8, 0xFF), "image/jpeg"),
            new Masked(
                    b(0xFF, 0xFF, 0xFF, 0xFF, 0x00, 0x00, 0x00, 0x00, 0xFF, 0xFF, 0xFF, 0xFF),
                    b('F', 'O', 'R', 'M', 0, 0, 0, 0, 'A', 'I', 'F', 'F'),
                    false,
                    "audio/aiff"),
            new Masked(ff(3), ascii("ID3"), false, "audio/mpeg"),
            new Masked(ff(5), b('O', 'g', 'g', 'S', 0x00), false, "application/ogg"),
            new Masked(ff(8), b('M', 'T', 'h', 'd', 0x00, 0x00, 0x00, 0x06), false, "audio/midi"),
            new Masked(
                    b(0xFF, 0xFF, 0xFF, 0xFF, 0x00, 0x00, 0x00, 0x00, 0xFF, 0xFF, 0xFF, 0xFF),
                    b('R', 'I', 'F', 'F', 0, 0, 0, 0, 'A', 'V', 'I', ' '),
                    false,
                    "video/avi"),
            new Masked(
                    b(0xFF, 0xFF, 0xFF, 0xFF, 0x00, 0x00, 0x00, 0x00, 0xFF, 0xFF, 0xFF, 0xFF),
                    b('R', 'I', 'F', 'F', 0, 0, 0, 0, 'W', 'A', 'V', 'E'),
                    false,
                    "audio/wave"),
            new Mp4(),
            new Exact(b(0x1A, 0x45, 0xDF, 0xA3), "video/webm"),
            new Masked(fontMask, fontPat(), false, "application/vnd.ms-fontobject"),
            new Exact(b(0x00, 0x01, 0x00, 0x00), "font/ttf"),
            new Exact(ascii("OTTO"), "font/otf"),
            new Exact(ascii("ttcf"), "font/collection"),
            new Exact(ascii("wOFF"), "font/woff"),
            new Exact(ascii("wOF2"), "font/woff2"),
            new Exact(b(0x1F, 0x8B, 0x08), "application/x-gzip"),
            new Exact(b('P', 'K', 0x03, 0x04), "application/zip"),
            new Exact(b('R', 'a', 'r', '!', 0x1A, 0x07, 0x00), "application/x-rar-compressed"),
            new Exact(b('R', 'a', 'r', '!', 0x1A, 0x07, 0x01, 0x00), "application/x-rar-compressed"),
            new Exact(b(0x00, 0x61, 0x73, 0x6D), "application/wasm"),
            new Text()
        };
    }

    private static byte[] fontPat() {
        byte[] pat = new byte[36];
        pat[34] = 'L';
        pat[35] = 'P';
        return pat;
    }
}
