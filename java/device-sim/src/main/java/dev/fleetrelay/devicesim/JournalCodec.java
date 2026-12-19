package dev.fleetrelay.devicesim;

import dev.fleetrelay.core.json.GoJson;
import java.io.IOException;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.nio.CharBuffer;
import java.nio.charset.CharsetDecoder;
import java.nio.charset.CoderResult;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.Map;
import tools.jackson.core.JacksonException;
import tools.jackson.core.JsonParser;
import tools.jackson.core.JsonToken;
import tools.jackson.databind.DeserializationFeature;
import tools.jackson.databind.ObjectReader;
import tools.jackson.databind.exc.UnrecognizedPropertyException;

/**
 * Journal bytes to {@link JournalFile} and back, with Go's acceptance rules (inventory §11.1, amendments A4, A6, A11,
 * A12).
 *
 * <p>Read one byte beyond {@link GoJson#JOURNAL_LIMIT} to distinguish an exact fit from an oversized file.
 * Check size and encoding before parsing. Require an object or {@code null} and bind the object onto a
 * prefilled {@link JournalFile} with {@link GoJson#strictReader()}, which rejects unknown fields and a second value;
 * validate. Java never accepts a file Go rejects. Go accepts ill-formed UTF-8 inside a string (replacing it with
 * U+FFFD) and a lone-surrogate escape; Java rejects both, which are recorded fail-closed deviations.
 */
final class JournalCodec {

    static final int MAX_ENTRIES = 10_000;

    private JournalCodec() {}

    /** A rejected journal. The message is the cause that follows {@code invalid journal; refusing execution: }. */
    static final class InvalidJournal extends Exception {
        InvalidJournal(String message) {
            super(message, null, false, false);
        }
    }

    /** Retain at most one excess byte, even for a file with an arbitrarily long tail. */
    static byte[] readCapped(InputStream in) throws IOException {
        return in.readNBytes(GoJson.JOURNAL_LIMIT + 1);
    }

    static void requireSize(byte[] bytes) throws InvalidJournal {
        if (bytes.length > GoJson.JOURNAL_LIMIT) {
            throw new InvalidJournal("journal exceeds size limit");
        }
    }

    /** The JDK appends this to {@code strerror(ELOOP)}; Go's text has no suffix. */
    private static final String JDK_ELOOP_SUFFIX = " or unable to access attributes of symbolic link";

    /**
     * Go's {@code syscall.Errno.Error()} text for a java.nio failure: the JDK reports a failed system call only by its
     * {@code strerror} text (or, for three cases, by the exception type), which {@link PosixIo#errnoForStrerror} turns
     * back into the errno. A text that names no errno is lower-cased.
     */
    static String errnoText(IOException e) {
        // These three carry no reason string, only the path.
        if (e instanceof java.nio.file.AccessDeniedException) {
            return PosixIo.errnoText(13);
        }
        if (e instanceof java.nio.file.NoSuchFileException) {
            return PosixIo.errnoText(2);
        }
        if (e instanceof java.nio.file.FileAlreadyExistsException) {
            return PosixIo.errnoText(17);
        }
        String reason = e instanceof java.nio.file.FileSystemException fse && fse.getReason() != null
                ? fse.getReason()
                : e.getMessage();
        if (reason == null) {
            return e.getClass().getSimpleName();
        }
        String strerror = reason.endsWith(JDK_ELOOP_SUFFIX)
                ? reason.substring(0, reason.length() - JDK_ELOOP_SUFFIX.length())
                : reason;
        int errno = PosixIo.errnoForStrerror(strerror);
        return errno > 0 ? PosixIo.errnoText(errno) : reason.toLowerCase(Locale.ROOT);
    }

    /**
     * Rejects what Jackson's byte bootstrapper would silently repair and Go refuses: a leading UTF-8 BOM, any
     * {@code 0x00} (every UTF-16 or UTF-32 encoding of a journal has one), and ill-formed UTF-8 anywhere in the prefix.
     */
    static void byteGate(byte[] prefix) throws InvalidJournal {
        requireSize(prefix);
        rejectBom(prefix);
        int bad = firstBadByte(prefix);
        if (bad >= 0) {
            throw new InvalidJournal(gateText(prefix, bad));
        }
    }

    private static void rejectBom(byte[] prefix) throws InvalidJournal {
        if (prefix.length >= 3 && prefix[0] == (byte) 0xEF && prefix[1] == (byte) 0xBB && prefix[2] == (byte) 0xBF) {
            throw new InvalidJournal("invalid character 'ï' looking for beginning of value");
        }
    }

    /** Offset of the first {@code 0x00} or ill-formed UTF-8 sequence, or -1. */
    static int firstBadByte(byte[] prefix) {
        int nul = -1;
        for (int i = 0; i < prefix.length; i++) {
            if (prefix[i] == 0) {
                nul = i;
                break;
            }
        }
        int utf8 = firstIllFormedUtf8(prefix);
        if (nul < 0) {
            return utf8;
        }
        return utf8 < 0 ? nul : Math.min(nul, utf8);
    }

    private static String gateText(byte[] prefix, int bad) {
        return prefix[bad] == 0 ? "invalid character '\\x00' at offset " + bad : "invalid UTF-8 at offset " + bad;
    }

    static boolean isWellFormedUtf8(byte[] bytes) {
        return firstIllFormedUtf8(bytes) < 0;
    }

    /**
     * Offset of the first ill-formed UTF-8 sequence (overlong forms, surrogates, code points above U+10FFFF, stray
     * continuation bytes, truncation), or -1. A strict {@code CharsetDecoder}; {@code utf8.Valid} in Go terms.
     */
    static int firstIllFormedUtf8(byte[] bytes) {
        CharsetDecoder decoder = StandardCharsets.UTF_8.newDecoder()
                .onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT);
        ByteBuffer in = ByteBuffer.wrap(bytes);
        CharBuffer out = CharBuffer.allocate(8192);
        while (true) {
            CoderResult r = decoder.decode(in, out, true);
            if (r.isError()) {
                return in.position();
            }
            if (r.isOverflow()) {
                out.clear();
                continue;
            }
            break;
        }
        out.clear();
        return decoder.flush(out).isError() ? bytes.length : -1;
    }

    /** Decodes {@code prefix} onto the prefilled state for {@code device}. Does not validate. */
    static JournalFile decode(byte[] prefix, String device) throws InvalidJournal {
        requireSize(prefix);
        rejectBom(prefix);
        int bad = firstBadByte(prefix);
        if (bad >= 0) {
            // Go's first Decode stops at the end of the first value, so a bad byte after it is seen only by the second
            // Decode: Go reports the first value's own error if it has one, and otherwise trailing data.
            if (firstValueEndsBefore(prefix, bad)) {
                bind(prefix, bad, device, false);
                throw new InvalidJournal("journal has trailing data");
            }
            throw new InvalidJournal(gateText(prefix, bad));
        }
        return bind(prefix, prefix.length, device, true);
    }

    /** True when the bytes before {@code end} hold one complete JSON value (anything may follow it). */
    private static boolean firstValueEndsBefore(byte[] prefix, int end) {
        try (JsonParser p = GoJson.strictReader().createParser(prefix, 0, end)) {
            JsonToken t;
            try {
                t = p.nextToken();
            } catch (JacksonException e) {
                // "nullx" before the bad byte: Go's first value is the null literal, the rest is trailing.
                return startsWithNull(prefix, end);
            }
            if (t == null) {
                return false;
            }
            if (t.isStructStart()) {
                p.skipChildren();
            }
            return true;
        } catch (JacksonException e) {
            return false;
        }
    }

    /** True when the document starts, after JSON whitespace, with the literal {@code null}. */
    private static boolean startsWithNull(byte[] prefix, int end) {
        int i = 0;
        while (i < end && (prefix[i] == ' ' || prefix[i] == '\t' || prefix[i] == '\n' || prefix[i] == '\r')) {
            i++;
        }
        return end - i >= 4 && prefix[i] == 'n' && prefix[i + 1] == 'u' && prefix[i + 2] == 'l' && prefix[i + 3] == 'l';
    }

    /** Binds the first {@code end} bytes onto the prefilled state; the byte gate has already passed them. */
    private static JournalFile bind(byte[] prefix, int end, String device, boolean surrogateCheck)
            throws InvalidJournal {
        JournalFile prefilled = JournalFile.prefilled(device);
        // Locale.ROOT: Jackson lower-cases names with the config locale, and under tr/az "devİce_id" would become
        // "device_id" and match. Go's folding never depends on a locale.
        // FAIL_ON_TRAILING_TOKENS is replaced by the explicit check below, which reports Go's literal
        // "journal has trailing data" for anything after the value (Go's second Decode not returning EOF).
        ObjectReader reader = GoJson.strictReader().with(Locale.ROOT)
                .without(DeserializationFeature.FAIL_ON_TRAILING_TOKENS);
        try (JsonParser p = reader.createParser(prefix, 0, end)) {
            JsonToken first;
            try {
                first = p.nextToken();
            } catch (JacksonException e) {
                // "nullx", "null5": Go's scanner ends the literal at the next byte, so the rest is trailing data.
                if (startsWithNull(prefix, end)) {
                    throw new InvalidJournal("journal has trailing data");
                }
                throw e;
            }
            if (first == null) {
                throw new InvalidJournal("EOF");
            }
            if (first == JsonToken.VALUE_NULL) {
                // Go: null into a struct is a no-op. Then the trailing-data check.
                requireEnd(p);
                return prefilled;
            }
            if (first != JsonToken.START_OBJECT) {
                // withValueToUpdate would hand back the prefilled state for a scalar root.
                throw new InvalidJournal("json: cannot unmarshal " + first + " into Go value of type main.journalSnapshot");
            }
            reader.forType(JournalFile.class).withValueToUpdate(prefilled).readValue(p);
            requireEnd(p);
            if (surrogateCheck) {
                rejectUnpairedSurrogates(prefilled);
            }
            return prefilled;
        } catch (UnrecognizedPropertyException e) {
            // DisallowUnknownFields: Go's "json: unknown field %q".
            throw new InvalidJournal("json: unknown field " + goQuote(e.getPropertyName()));
        } catch (JacksonException e) {
            throw new InvalidJournal(e.getOriginalMessage());
        }
    }

    /** Go's second {@code Decode}: anything but EOF after the value, valid JSON or not, is trailing data. */
    private static void requireEnd(JsonParser p) throws InvalidJournal {
        JsonToken next;
        try {
            next = p.nextToken();
        } catch (JacksonException e) {
            throw new InvalidJournal("journal has trailing data");
        }
        if (next != null) {
            throw new InvalidJournal("journal has trailing data");
        }
    }

    /** {@code strconv.Quote}: printable runes as is, the rest escaped. */
    static String goQuote(String s) {
        StringBuilder b = new StringBuilder(s.length() + 2).append('"');
        s.codePoints().forEach(cp -> {
            switch (cp) {
                case '"' -> b.append("\\\"");
                case '\\' -> b.append("\\\\");
                case 7 -> b.append("\\a");
                case '\b' -> b.append("\\b");
                case '\f' -> b.append("\\f");
                case '\n' -> b.append("\\n");
                case '\r' -> b.append("\\r");
                case '\t' -> b.append("\\t");
                case 11 -> b.append("\\v");
                default -> {
                    if (isGoPrint(cp)) {
                        b.appendCodePoint(cp);
                    } else if (cp < 0x80) {
                        b.append(String.format("\\x%02x", cp));
                    } else if (cp <= 0xFFFF) {
                        b.append(String.format("\\u%04x", cp));
                    } else {
                        b.append(String.format("\\U%08x", cp));
                    }
                }
            }
        });
        return b.append('"').toString();
    }

    /** {@code unicode.IsPrint}: letters, marks, numbers, punctuation, symbols, and the ASCII space. */
    private static boolean isGoPrint(int cp) {
        if (cp == ' ') {
            return true;
        }
        return switch (Character.getType(cp)) {
            case Character.UPPERCASE_LETTER, Character.LOWERCASE_LETTER, Character.TITLECASE_LETTER,
                 Character.MODIFIER_LETTER, Character.OTHER_LETTER, Character.NON_SPACING_MARK,
                 Character.ENCLOSING_MARK, Character.COMBINING_SPACING_MARK, Character.DECIMAL_DIGIT_NUMBER,
                 Character.LETTER_NUMBER, Character.OTHER_NUMBER, Character.CONNECTOR_PUNCTUATION,
                 Character.DASH_PUNCTUATION, Character.START_PUNCTUATION, Character.END_PUNCTUATION,
                 Character.INITIAL_QUOTE_PUNCTUATION, Character.FINAL_QUOTE_PUNCTUATION,
                 Character.OTHER_PUNCTUATION, Character.MATH_SYMBOL, Character.CURRENCY_SYMBOL,
                 Character.MODIFIER_SYMBOL, Character.OTHER_SYMBOL -> true;
            default -> false;
        };
    }

    /**
     * Fail-closed backstop. Since P2-11, {@code GoJson}'s gate rewrites every unpaired surrogate escape to U+FFFD
     * before Jackson sees it, as Go does, and raw surrogate bytes are refused by the A12 UTF-8 gate, so a decoded
     * journal holds no unpaired surrogate and this check fires only if the core gate regresses. An unpaired surrogate
     * would make Java hold a different value than Go and re-persist it as {@code ?}; the file is refused instead.
     */
    private static void rejectUnpairedSurrogates(JournalFile f) throws InvalidJournal {
        requireNoUnpairedSurrogate(f.deviceId);
        Map<String, CachedResult> executed = f.executed();
        if (executed == null) {
            return;
        }
        for (Map.Entry<String, CachedResult> e : executed.entrySet()) {
            requireNoUnpairedSurrogate(e.getKey());
            requireNoUnpairedSurrogate(e.getValue().detail());
            requireNoUnpairedSurrogate(e.getValue().fingerprint());
        }
    }

    private static void requireNoUnpairedSurrogate(String s) throws InvalidJournal {
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (Character.isHighSurrogate(c) && i + 1 < s.length() && Character.isLowSurrogate(s.charAt(i + 1))) {
                i++;
            } else if (Character.isSurrogate(c)) {
                throw new InvalidJournal("lone surrogate escape in a string value");
            }
        }
    }

    /** {@code validateSnapshot}. Returns the Go error text, or {@code null} when the snapshot is valid. */
    static String validate(JournalFile f, String device) {
        Map<String, CachedResult> executed = f.executed();
        if (f.version != 1 || !f.deviceId.equals(device) || executed == null || executed.size() > MAX_ENTRIES
                || f.simulatedEffects != executed.size()) {
            return "journal header/count mismatch";
        }
        long maxSeq = 0;
        long maxEpoch = 0;
        for (Map.Entry<String, CachedResult> e : executed.entrySet()) {
            CachedResult r = e.getValue();
            if (e.getKey().isEmpty() || !isSha256Hex(r.fingerprint) || r.sequence == 0 || r.leaseEpoch == 0
                    || r.result != 1) {
                return "invalid cached result";
            }
            if (Long.compareUnsigned(r.sequence, maxSeq) > 0) {
                maxSeq = r.sequence;
            }
            if (Long.compareUnsigned(r.leaseEpoch, maxEpoch) > 0) {
                maxEpoch = r.leaseEpoch;
            }
        }
        if (maxSeq != f.lastSequence || maxEpoch != f.leaseEpoch) {
            return "journal fence mismatch";
        }
        return null;
    }

    /** {@code hex.DecodeString} succeeds with exactly 32 bytes: 64 hex digits, either case. */
    static boolean isSha256Hex(String s) {
        if (s.length() != 64) {
            return false;
        }
        for (int i = 0; i < 64; i++) {
            char c = s.charAt(i);
            boolean hex = (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
            if (!hex) {
                return false;
            }
        }
        return true;
    }

    /** {@code json.Marshal(snapshot)}: compact, Go field order, keys in UTF-8 byte order, no trailing newline. */
    static byte[] encode(Snapshot s) {
        JournalFile f = new JournalFile();
        f.version = s.version();
        f.deviceId = s.deviceId();
        f.lastSequence = s.lastSequence();
        f.leaseEpoch = s.leaseEpoch();
        f.simulatedEffects = s.effects();
        f.replaceExecuted(ExecutedCodec.sortedCopy(s.executed()));
        return GoJson.write(f).getBytes(StandardCharsets.UTF_8);
    }
}
