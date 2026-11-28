package dev.fleetrelay.core.json;

import java.util.Arrays;
import tools.jackson.core.ErrorReportConfiguration;
import tools.jackson.core.TokenStreamLocation;
import tools.jackson.core.exc.StreamReadException;
import tools.jackson.core.io.ContentReference;

/**
 * The byte gate in front of every {@link GoJson} parser. Jackson's byte bootstrapper strips a UTF-8 byte-order mark
 * and decodes UTF-16 and UTF-32, its UTF-8 decoder turns overlong forms into ASCII and refuses other ill-formed bytes,
 * and it keeps an escaped unpaired surrogate. Go's {@code encoding/json} sees raw bytes: it rejects a BOM, a NUL and
 * any byte outside a string that does not belong to JSON, turns each ill-formed UTF-8 byte inside a string into
 * U+FFFD ({@code utf8.DecodeRune} reports size 1), and decodes an unpaired surrogate escape as U+FFFD.
 *
 * <p>The gate runs Go's scanner over the first JSON value exactly as {@code Decoder.readValue} does, before any
 * Jackson parser exists. A syntax error inside that value, or input that ends inside it, throws {@link Rejected} with
 * Go's error text, and so does input with no value at all (empty or only JSON whitespace): {@code json.Unmarshal}
 * reports {@code unexpected end of JSON input} and {@code Decoder.Decode} {@code EOF}, where Jackson's {@code readTree}
 * would return a missing node. What follows the first value is Go's
 * business per entry point: {@code json.Unmarshal} and the journal's second {@code Decode} reject anything but
 * whitespace, which Jackson's trailing-token check reproduces on the bytes passed on; control-api's single
 * {@code Decode} never reads it, so {@link Mode#DECODE} cuts it off.
 *
 * <p>The bytes handed on are well-formed UTF-8: every byte that does not start a valid sequence becomes
 * {@code EF BF BD}. That copy is the parser's content reference, so {@link RawJson} slices see it. The parser itself
 * reads a second copy in which each unpaired {@code \}{@code uXXXX} surrogate escape is rewritten in place to
 * {@code \}{@code uFFFD} (same length, so offsets agree), which is what Go's {@code unquote} yields for it. A
 * {@code json.RawMessage} keeps Go's raw text, so the slice keeps the original escape.
 *
 * <p>A {@code json.RawMessage} also keeps ill-formed bytes as they are, which a Java string cannot hold. When the gate
 * has substituted U+FFFD, the content reference is a {@link Substituted} that records where, and {@link RawJson}
 * refuses a raw value that spans one of those places (fail closed) instead of holding different bytes than Go.
 */
final class GoInput {

    private static final byte[] REPLACEMENT = {(byte) 0xEF, (byte) 0xBF, (byte) 0xBD};

    private GoInput() {}

    /** Which Go entry point a reader models. */
    enum Mode {
        /** {@code json.Unmarshal}: the parser sees everything; the trailing-token check rejects anything after. */
        UNMARSHAL(false, "unexpected end of JSON input", "unexpected end of JSON input"),
        /** control-api's {@code Decoder.Decode}: the parser sees the first value and nothing after it. */
        DECODE(true, "unexpected EOF", "EOF"),
        /** device-sim journal: {@code Decode}, then a second {@code Decode} that must return {@code io.EOF}. */
        JOURNAL(false, "unexpected EOF", "EOF");

        final boolean firstValueOnly;
        /** Go's text when the input ends inside the first value. */
        final String truncated;
        /** Go's text when the input holds no value ({@code io.EOF} for a Decoder). */
        final String empty;

        Mode(boolean firstValueOnly, String truncated, String empty) {
            this.firstValueOnly = firstValueOnly;
            this.truncated = truncated;
            this.empty = empty;
        }
    }

    /** A rejection by the gate, with Go's error text. A {@code JacksonException}, so callers handle it as before. */
    static final class Rejected extends StreamReadException {
        private static final long serialVersionUID = 1L;

        Rejected(String goMessage) {
            super(goMessage);
        }
    }

    /**
     * Gated input. {@code source} is the content reference (well-formed UTF-8, Go's raw escapes); {@code parse} is
     * what the parser reads (the same bytes, with unpaired surrogate escapes rewritten). Both hold {@code length}
     * bytes from index 0; they are the same array when nothing was rewritten. {@code substituted} lists, in ascending
     * order, each index of {@code source} where an {@code EF BF BD} stands for an ill-formed input byte.
     */
    record Gated(byte[] source, byte[] parse, int length, int[] substituted) {

        /** The content reference for {@code source}: a {@link Substituted} when the gate replaced any byte. */
        ContentReference contentReference(ErrorReportConfiguration errorConfig) {
            if (substituted.length == 0) {
                return ContentReference.construct(true, source, 0, length, errorConfig);
            }
            return new Substituted(source, length, substituted, errorConfig);
        }
    }

    /** A gated byte source in which some {@code EF BF BD} sequences replace ill-formed input bytes. */
    static final class Substituted extends ContentReference {
        private static final long serialVersionUID = 1L;
        private final int[] positions;

        Substituted(byte[] source, int length, int[] positions, ErrorReportConfiguration errorConfig) {
            super(true, source, 0, length, errorConfig);
            this.positions = positions;
        }

        /** True when a substituted byte starts inside {@code [from, to)}. */
        boolean anyIn(long from, long to) {
            int i = Arrays.binarySearch(positions, (int) Math.min(from, Integer.MAX_VALUE));
            if (i >= 0) {
                return from < to;
            }
            int next = -i - 1;
            return next < positions.length && positions[next] < to;
        }
    }

    /**
     * True when the source between two locations of a gated parser held an ill-formed byte that the gate replaced.
     * {@code json.RawMessage} would keep that byte; a Java string cannot.
     */
    static boolean substitutedBetween(TokenStreamLocation start, TokenStreamLocation end) {
        if (!(start.contentReference() instanceof Substituted s)) {
            return false;
        }
        long a = start.getByteOffset() >= 0 ? start.getByteOffset() : start.getCharOffset();
        long b = end.getByteOffset() >= 0 ? end.getByteOffset() : end.getCharOffset();
        return s.anyIn(a, b);
    }

    /** Gates {@code data[off, off+len)}; the caller has already applied any byte cap. */
    static Gated gate(byte[] data, int off, int len, Mode mode) {
        int end = off + len;
        int valueEnd = firstValueEnd(data, off, end, mode);
        int keep = mode.firstValueOnly ? valueEnd : end;
        Sanitized clean = sanitize(data, off, valueEnd, keep);
        byte[] source = clean.bytes();
        // Every reader, the journal's included: Go's unquote is the same for Unmarshal and Decoder.
        byte[] rewritten = rewriteLoneSurrogates(source, clean.valueEnd());
        byte[] parse = rewritten == null ? source : rewritten;
        return new Gated(source, parse, clean.length(), clean.substituted());
    }

    private static byte[] copyIfNeeded(byte[] data, int off, int len) {
        if (off == 0 && len == data.length) {
            return data;
        }
        return Arrays.copyOfRange(data, off, off + len);
    }

    /**
     * {@code Decoder.readValue} over {@code data[off, end)}: the index just past the first value. Throws
     * {@link Rejected} on a syntax error inside the first value, when the input ends inside it, and when it holds no
     * value at all.
     */
    static int firstValueEnd(byte[] data, int off, int end, Mode mode) {
        GoJson.Scanner scan = new GoJson.Scanner();
        boolean nonSpace = false;
        for (int i = off; i < end; i++) {
            int op = scan.step(data[i] & 0xff);
            if (op == GoJson.Scanner.SCAN_END) {
                // The value ended before this byte. Like Go's Decoder, a bad byte here is not this value's error.
                return i;
            }
            if (scan.failed()) {
                throw new Rejected(scan.error());
            }
            if ((op == GoJson.Scanner.SCAN_END_OBJECT || op == GoJson.Scanner.SCAN_END_ARRAY) && scan.atTopEnd()) {
                return i + 1;
            }
            if (op != GoJson.Scanner.SCAN_SKIP_SPACE) {
                nonSpace = true;
            }
        }
        // End of input: Go steps one invented space to finish a number or literal.
        int op = scan.step(' ');
        if (op == GoJson.Scanner.SCAN_END) {
            return end;
        }
        if (!nonSpace) {
            throw new Rejected(mode.empty);
        }
        if (mode == Mode.UNMARSHAL && scan.failed()) {
            // checkValid's scan.eof(): the invented space's own error wins over the generic text.
            throw new Rejected(scan.error());
        }
        throw new Rejected(mode.truncated);
    }

    /** Sanitized bytes; {@code valueEnd} is the first value's end in the new array. */
    private record Sanitized(byte[] bytes, int length, int valueEnd, int[] substituted) {}

    private static final int[] NONE = new int[0];

    /**
     * Copies {@code data[off, keep)} and replaces each byte that does not start a valid UTF-8 sequence (within
     * {@code keep}) with U+FFFD. Inside the first value such bytes can only sit in strings, because the scanner has
     * accepted it. After it they stay non-whitespace, so the trailing-token check still rejects them.
     */
    private static Sanitized sanitize(byte[] data, int off, int valueEnd, int keep) {
        int firstBad = -1;
        for (int i = off; i < keep; ) {
            int n = runeSize(data, i, keep);
            if (n == 0) {
                firstBad = i;
                break;
            }
            i += n;
        }
        if (firstBad < 0) {
            byte[] bytes = copyIfNeeded(data, off, keep - off);
            return new Sanitized(bytes, keep - off, valueEnd - off, NONE);
        }
        byte[] out = new byte[(keep - off) + 16];
        int w = firstBad - off;
        System.arraycopy(data, off, out, 0, w);
        int mappedValueEnd = valueEnd <= firstBad ? valueEnd - off : -1;
        int[] marks = new int[8];
        int count = 0;
        int i = firstBad;
        while (i < keep) {
            if (i == valueEnd) {
                mappedValueEnd = w;
            }
            int n = runeSize(data, i, keep);
            if (out.length - w < 4) {
                out = Arrays.copyOf(out, out.length * 2 + 4);
            }
            if (n == 0) {
                if (count == marks.length) {
                    marks = Arrays.copyOf(marks, count * 2);
                }
                marks[count++] = w;
                out[w++] = REPLACEMENT[0];
                out[w++] = REPLACEMENT[1];
                out[w++] = REPLACEMENT[2];
                i++;
            } else {
                System.arraycopy(data, i, out, w, n);
                w += n;
                i += n;
            }
        }
        if (mappedValueEnd < 0) {
            mappedValueEnd = w;
        }
        return new Sanitized(w == out.length ? out : Arrays.copyOf(out, w), w, mappedValueEnd,
                Arrays.copyOf(marks, count));
    }

    /**
     * Size of the valid UTF-8 sequence at {@code b[i]}, or 0 where Go's {@code utf8.DecodeRune} returns
     * {@code (RuneError, 1)}: C0, C1, F5-FF, a stray continuation, an overlong form, a surrogate (ED A0-BF), a code
     * point above U+10FFFF, or a sequence cut short by {@code end}.
     */
    static int runeSize(byte[] b, int i, int end) {
        int b0 = b[i] & 0xFF;
        if (b0 < 0x80) {
            return 1;
        }
        int need;
        int lo = 0x80;
        int hi = 0xBF;
        if (b0 >= 0xC2 && b0 <= 0xDF) {
            need = 2;
        } else if (b0 == 0xE0) {
            need = 3;
            lo = 0xA0;
        } else if ((b0 >= 0xE1 && b0 <= 0xEC) || b0 == 0xEE || b0 == 0xEF) {
            need = 3;
        } else if (b0 == 0xED) {
            need = 3;
            hi = 0x9F;
        } else if (b0 == 0xF0) {
            need = 4;
            lo = 0x90;
        } else if (b0 >= 0xF1 && b0 <= 0xF3) {
            need = 4;
        } else if (b0 == 0xF4) {
            need = 4;
            hi = 0x8F;
        } else {
            return 0;
        }
        if (i + need > end) {
            return 0;
        }
        int b1 = b[i + 1] & 0xFF;
        if (b1 < lo || b1 > hi) {
            return 0;
        }
        for (int k = 2; k < need; k++) {
            int bk = b[i + k] & 0xFF;
            if (bk < 0x80 || bk > 0xBF) {
                return 0;
            }
        }
        return need;
    }

    /**
     * Go's {@code unquote} for surrogate escapes inside the scanner-checked first value {@code b[0, valueEnd)}: a high
     * surrogate escape followed directly by a low surrogate escape is a pair; any other surrogate escape becomes
     * U+FFFD and the next escape is examined on its own. Returns a rewritten copy, or {@code null} when there is no
     * unpaired surrogate escape.
     */
    static byte[] rewriteLoneSurrogates(byte[] b, int valueEnd) {
        byte[] out = null;
        int i = 0;
        while (i < valueEnd) {
            if (b[i] != '"') {
                i++;
                continue;
            }
            i++;
            while (b[i] != '"') {
                if (b[i] != '\\') {
                    i++;
                    continue;
                }
                if (b[i + 1] != 'u') {
                    i += 2;
                    continue;
                }
                int cp = hex4(b, i + 2);
                if (cp >= 0xD800 && cp <= 0xDBFF && b[i + 6] == '\\' && b[i + 7] == 'u') {
                    int low = hex4(b, i + 8);
                    if (low >= 0xDC00 && low <= 0xDFFF) {
                        i += 12;
                        continue;
                    }
                }
                if (cp >= 0xD800 && cp <= 0xDFFF) {
                    if (out == null) {
                        out = b.clone();
                    }
                    out[i + 2] = 'F';
                    out[i + 3] = 'F';
                    out[i + 4] = 'F';
                    out[i + 5] = 'D';
                }
                i += 6;
            }
            i++;
        }
        return out;
    }

    private static int hex4(byte[] b, int i) {
        int v = 0;
        for (int k = 0; k < 4; k++) {
            int c = b[i + k];
            int d;
            if (c >= '0' && c <= '9') {
                d = c - '0';
            } else if (c >= 'a' && c <= 'f') {
                d = c - 'a' + 10;
            } else if (c >= 'A' && c <= 'F') {
                d = c - 'A' + 10;
            } else {
                return -1;
            }
            v = (v << 4) | d;
        }
        return v;
    }
}
