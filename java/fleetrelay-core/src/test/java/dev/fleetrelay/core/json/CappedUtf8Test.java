package dev.fleetrelay.core.json;

import static org.assertj.core.api.Assertions.assertThat;

import java.io.FilterReader;
import java.io.IOException;
import java.io.Reader;
import java.io.StringReader;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import org.junit.jupiter.api.Test;

/** Reader-versus-String UTF-8 parity. No Go fixture: both sides are Java. */
class CappedUtf8Test {

    /** ASCII, 2-byte, 3-byte, a surrogate pair, a lone high surrogate, a lone low surrogate. */
    private static final String S = "a\u00e9\u2028\ud83d\ude00b\uD800c\uDC00d";

    @Test
    void matchesStringBytesForEveryLimit() throws Exception {
        check(new StringReader(S));
    }

    @Test
    void matchesStringBytesWhenReadsReturnOneChar() throws Exception {
        check(new AtMost(new StringReader(S), 1));
    }

    @Test
    void matchesStringBytesWhenReadsReturnThreeChars() throws Exception {
        check(new AtMost(new StringReader(S), 3));
    }

    private static void check(Reader r) throws Exception {
        byte[] full = S.getBytes(StandardCharsets.UTF_8);
        for (int limit = 1; limit <= full.length + 2; limit++) {
            byte[] got = CappedUtf8.encode(r, limit);
            assertThat(got).as("bytes %s", limit).isEqualTo(Arrays.copyOf(full, Math.min(limit, full.length)));
            assertThat(readRest(r)).as("rest %s", limit).isEqualTo(S.substring(consumedChars(limit, full.length)));
            r = reopen(r);
        }
    }

    /** The first call receives a fresh reader. Later limits need a reader of the same kind, rewound. */
    private static Reader reopen(Reader previous) {
        if (previous instanceof AtMost atMost) {
            return new AtMost(new StringReader(S), atMost.max);
        }
        return new StringReader(S);
    }

    private static int consumedChars(int limit, int fullLength) {
        if (limit >= fullLength) {
            return S.length();
        }
        int bytes = 0;
        int i = 0;
        while (i < S.length()) {
            int cp = S.codePointAt(i);
            bytes += String.valueOf(Character.toChars(cp)).getBytes(StandardCharsets.UTF_8).length;
            i += Character.charCount(cp);
            if (bytes >= limit) {
                return i;
            }
        }
        return S.length();
    }

    private static String readRest(Reader r) throws IOException {
        StringBuilder sb = new StringBuilder();
        char[] buf = new char[32];
        int n;
        while ((n = r.read(buf)) >= 0) {
            if (n > 0) {
                sb.append(buf, 0, n);
            }
        }
        return sb.toString();
    }

    /** Returns at most {@code max} chars from each {@link #read(char[], int, int)} call. */
    private static final class AtMost extends FilterReader {
        private final int max;

        AtMost(Reader in, int max) {
            super(in);
            this.max = max;
        }

        @Override
        public int read(char[] cbuf, int off, int len) throws IOException {
            if (len > max) {
                len = max;
            }
            return super.read(cbuf, off, len);
        }
    }
}
