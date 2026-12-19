package dev.fleetrelay.devicesim;

import static java.nio.charset.StandardCharsets.UTF_8;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.fail;

import dev.fleetrelay.core.json.GoJson;
import java.io.ByteArrayOutputStream;
import java.nio.charset.Charset;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import java.util.function.Supplier;
import java.util.stream.Stream;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.MethodSource;
import tools.jackson.core.JacksonException;

/**
 * The Go-differential journal load table (amendments A4, A6, A11, A12; design "JournalLoadDifferentialTest").
 *
 * <p>Each row's bytes are written to {@code journal.json} in two fresh directories, one per runtime, so lock files never
 * interact. Java opens its copy with {@link DeviceState#open(String, String)}; Go opens the other with
 * {@code journalcheck open <path> <device>}, which is {@code openDeviceState} from an unmodified {@code journal.go} and
 * prints {@code json.Marshal(snapshot)} on success (exit 0) or the error on stderr (exit 1).
 *
 * <p>Checks per row:
 * <ul>
 *   <li>Java never accepts a file Go rejects.</li>
 *   <li>Verdicts are equal, except for the pinned fail-closed rows ({@link Expect#FAIL_CLOSED}), where Go must accept
 *       and Java must reject. Any other asymmetry fails.</li>
 *   <li>Go's verdict equals the row's documented expectation, so a broken Go helper cannot make the table pass.</li>
 *   <li>When both accept, {@code JournalCodec.encode(snapshot)} is byte-equal to Go's stdout, and both equal the row's
 *       canonical form when it has one.</li>
 *   <li>Java fails only with {@code JournalException} (never an NPE or another runtime exception), its message starts
 *       with {@code invalid journal; refusing execution: }, the owner lock is released (a second open gets the same
 *       error rather than {@code journal already owned}), and open writes nothing.</li>
 *   <li>When Go rejects with one of its three validation texts, Java rejects with the same full text; when Go rejects
 *       while decoding, Java does not report a validation text (rows marked {@code causeMayDiffer} are the documented
 *       exceptions, where Java's byte gate, int range or surrogate check rejects earlier).</li>
 * </ul>
 */
@Timeout(value = 120, unit = TimeUnit.SECONDS)
class JournalLoadDifferentialTest {

    private static final String PREFIX = "invalid journal; refusing execution: ";
    private static final Set<String> VALIDATION_CAUSES =
            Set.of("journal header/count mismatch", "invalid cached result", "journal fence mismatch");
    private static final int CAP = GoJson.JOURNAL_LIMIT;

    private static final String DEVICE = "dev-1";
    private static final String DETAIL = "executed by deterministic simulator";
    private static final String FP_A = "0123456789abcdef".repeat(4);
    private static final String FP_B = "fedcba9876543210".repeat(4);
    private static final String MAX_U64 = "18446744073709551615";
    private static final String TWO_POW_64 = "18446744073709551616";
    private static final String TWO_POW_63 = "9223372036854775808";
    private static final String ENTRY_A = entry("1", q(DETAIL), q(FP_A), "5", "3");
    private static final String ENTRY_A4 = entry("1", q(DETAIL), q(FP_A), "4", "2");
    private static final String ENTRY_B5 = entry("1", q(DETAIL), q(FP_B), "5", "3");
    private static final String EMPTY_CANONICAL = J.empty().text();
    private static final byte[] U_FFFD = {(byte) 0xEF, (byte) 0xBF, (byte) 0xBD};

    /** What Go does with the row and what Java must do. */
    enum Expect {
        /** Both accept, byte-equal re-marshal. */
        ACCEPT,
        /** Both reject. */
        REJECT,
        /** Pinned fail-closed deviation: Go accepts (exit 0), Java rejects. Recorded in P2-8.md. */
        FAIL_CLOSED
    }

    /**
     * One table row. {@code canonical} is the exact {@code json.Marshal} text both runtimes must produce on accept (or
     * null when only Java-equals-Go is checked); {@code goMustContain} is a byte sequence Go's output must contain on a
     * pinned row (U+FFFD for the ill-formed UTF-8 rows).
     */
    record Row(String name, String device, Expect expect, Supplier<byte[]> content, Supplier<String> canonical,
               boolean causeMayDiffer, byte[] goMustContain) {
        @Override
        public String toString() {
            return name;
        }
    }

    @TempDir
    Path tmp;

    @BeforeAll
    static void buildGoChecker() {
        assertThat(GoTool.journalcheck()).isRegularFile();
    }

    @ParameterizedTest(name = "[{index}] {0}")
    @MethodSource("rows")
    void javaAndGoAgreeOnLoad(Row row) throws Exception {
        try {
            check(row);
        } catch (AssertionError e) {
            // Surefire reports only the invocation index; name the row in the failure.
            throw new AssertionError("row \"" + row.name() + "\": " + e.getMessage(), e);
        }
    }

    private void check(Row row) throws Exception {
        byte[] content = row.content().get();
        Path javaDir = Files.createDirectory(tmp.resolve("java"));
        Path goDir = Files.createDirectory(tmp.resolve("go"));
        Path javaJournal = Files.write(javaDir.resolve("journal.json"), content);
        Path goJournal = Files.write(goDir.resolve("journal.json"), content);

        GoTool.Result go = goOpen(goJournal, row.device());
        assertThat(go.exit())
                .as("journalcheck open must exit 0 (accept) or 1 (reject); stderr: %s", go.stderr())
                .isIn(0, 1);
        boolean goAccepts = go.exit() == 0;
        if (goAccepts) {
            assertThat(go.stderr()).as("Go stderr on accept").isEmpty();
        } else {
            assertThat(go.stdout()).as("Go stdout on reject").isEmpty();
            assertThat(go.stderr()).as("Go rejects at load or validation, not at the lock").startsWith(PREFIX);
        }

        JavaOutcome java = javaOpen(javaJournal, row.device());
        boolean javaAccepts = java.rejected() == null;

        assertThat(listing(javaDir)).as("open writes no file besides the lock")
                .containsExactlyInAnyOrder("journal.json", "journal.json.lock");
        assertThat(Arrays.equals(Files.readAllBytes(javaJournal), content)).as("open leaves the journal unchanged")
                .isTrue();

        if (javaAccepts && !goAccepts) {
            fail("Java accepted a journal that Go rejects (" + go.stderr().strip() + ")");
        }
        if (row.expect() == Expect.FAIL_CLOSED) {
            assertThat(goAccepts).as("pinned fail-closed row: Go accepts; stderr %s", go.stderr()).isTrue();
            assertThat(javaAccepts).as("pinned fail-closed row: Java rejects").isFalse();
            if (row.goMustContain() != null) {
                assertThat(indexOf(go.stdout(), row.goMustContain(), 0)).as("Go output %s", go.stdoutText())
                        .isNotNegative();
            }
        } else {
            assertThat(javaAccepts)
                    .as("asymmetric verdict on an unpinned row: Go %s, Java %s (%s)",
                            goAccepts ? "accepts" : "rejects: " + go.stderr().strip(),
                            javaAccepts ? "accepts" : "rejects", java.message())
                    .isEqualTo(goAccepts);
            assertThat(goAccepts).as("Go verdict for this row (stderr %s)", go.stderr().strip())
                    .isEqualTo(row.expect() == Expect.ACCEPT);
        }

        if (javaAccepts) {
            assertThat(java.failed()).as("a freshly opened state is not failed").isFalse();
            assertThat(new String(java.encoded(), UTF_8)).as("Java re-marshal equals Go json.Marshal")
                    .isEqualTo(go.stdoutText());
            assertThat(Arrays.equals(java.encoded(), go.stdout())).as("re-marshal bytes equal").isTrue();
            if (row.canonical() != null) {
                assertThat(go.stdoutText()).as("canonical json.Marshal").isEqualTo(row.canonical().get());
            }
            return;
        }

        String javaMessage = java.message();
        assertThat(javaMessage).as("Java reject message").startsWith(PREFIX);
        for (Throwable t = java.rejected().getCause(); t != null; t = t.getCause()) {
            if (t instanceof RuntimeException && !(t instanceof JacksonException)) {
                throw new AssertionError("open turned " + t + " into a JournalException; it must reject cleanly", t);
            }
        }
        JavaOutcome again = javaOpen(javaJournal, row.device());
        assertThat(again.rejected()).as("a failed open releases the owner lock, so a second open fails the same way")
                .isNotNull();
        assertThat(again.message()).isEqualTo(javaMessage);

        if (!goAccepts && !row.causeMayDiffer()) {
            String goCause = go.stderr().stripTrailing().substring(PREFIX.length());
            String javaCause = javaMessage.substring(PREFIX.length());
            if (VALIDATION_CAUSES.contains(goCause)) {
                assertThat(javaMessage).as("validation text equals Go's").isEqualTo(PREFIX + goCause);
            } else {
                assertThat(javaCause).as("Go rejects while decoding (%s); Java must not get as far as validation",
                        goCause).isNotIn(VALIDATION_CAUSES);
            }
        }
    }

    // ---------------------------------------------------------------------------------------------------------------
    // Rows

    static Stream<Row> rows() {
        List<Row> r = new ArrayList<>();
        J one = J.one();
        J two = J.two();

        // Valid templates and the Go fixture.
        r.add(accept("valid one-entry journal", one.text()));
        r.add(accept("valid two-entry journal", two.text()));
        r.add(new Row("Go fixture journal.json for its device", TestFixtures.FIXTURE_DEVICE, Expect.ACCEPT,
                () -> TestFixtures.fixtureBytes("journal.json"),
                () -> new String(TestFixtures.fixtureBytes("journal.json"), UTF_8), false, null));
        r.add(acceptAs("entries out of key order are re-marshalled sorted",
                two.executed(obj("cmd-b", ENTRY_B5, "cmd-a", ENTRY_A4)).text(), two.text()));
        String ffd = String.valueOf((char) 0xFFFD);
        String grin = new String(Character.toChars(0x1F600));
        r.add(accept("ids U+FFFD and U+1F600 sort by UTF-8 bytes, not UTF-16",
                two.executed(obj(ffd, ENTRY_A4, grin, ENTRY_B5)).text()));
        r.add(acceptAs("ids U+1F600 then U+FFFD in the file are re-marshalled U+FFFD first",
                two.executed(obj(grin, ENTRY_B5, ffd, ENTRY_A4)).text(),
                two.executed(obj(ffd, ENTRY_A4, grin, ENTRY_B5)).text()));
        String ls = String.valueOf((char) 0x2028);
        String ps = String.valueOf((char) 0x2029);
        r.add(acceptAs("detail with < > & U+2028 U+2029 is HTML-escaped on re-marshal",
                one.executed(obj("cmd-a", entry("1", q("<a>&b" + ls + ps), q(FP_A), "5", "3"))).text(),
                one.executed(obj("cmd-a", entry("1",
                        q(u("003c") + "a" + u("003e") + u("0026") + "b" + u("2028") + u("2029")), q(FP_A), "5", "3")))
                        .text()));
        String del = String.valueOf((char) 0x7F);
        r.add(acceptAs("escape sequences and DEL in detail re-marshal like Go",
                one.executed(obj("cmd-a", entry("1",
                        q("\\b\\f\\n\\r\\t" + u("0001") + u("001f") + "\\\"\\\\\\/" + del + "<>&" + u("00e9")
                                + u("d83d") + u("de00")), q(FP_A), "5", "3"))).text(),
                one.executed(obj("cmd-a", entry("1",
                        q("\\b\\f\\n\\r\\t" + u("0001") + u("001f") + "\\\"\\\\/" + del + u("003c") + u("003e")
                                + u("0026") + String.valueOf((char) 0xE9) + grin), q(FP_A), "5", "3"))).text()));
        r.add(acceptAs("escaped NUL inside an id is not a 0x00 byte",
                one.executed(obj("cmd" + u("0000") + "x", ENTRY_A)).text(),
                one.executed(obj("cmd" + u("0000") + "x", ENTRY_A)).text()));
        r.add(acceptAs("escaped member names and device_id",
                "{\"" + u("0076") + "ersion\":1,\"device_id\":\"dev" + u("002d") + "1\",\"last_sequence\":5,"
                        + "\"lease_epoch\":3,\"simulated_effects\":1,\"executed\":" + obj("cmd-a", ENTRY_A) + "}",
                one.text()));
        r.add(accept("upper-case hex fingerprint is accepted and kept",
                one.executed(obj("cmd-a", entry("1", q(DETAIL), q(FP_A.toUpperCase()), "5", "3"))).text()));
        r.add(acceptAs("duplicate header key, the last value wins", "{\"version\":2,\"version\":1}", EMPTY_CANONICAL));
        r.add(reject("duplicate header key, the last value is wrong",
                "{\"device_id\":\"dev-1\",\"device_id\":\"dev-2\"}"));
        r.add(acceptAs("whitespace around the value", " \t\r\n" + one.text() + " \t\r\n", one.text()));
        r.add(acceptAs("null detail keeps the empty string",
                one.executed(obj("cmd-a", entry("1", "null", q(FP_A), "5", "3"))).text(),
                one.executed(obj("cmd-a", entry("1", q(""), q(FP_A), "5", "3"))).text()));
        r.add(reject("null sequence leaves zero", one.executed(obj("cmd-a", entry("1", q(DETAIL), q(FP_A), "null",
                "3"))).text()));
        r.add(reject("null result leaves zero", one.executed(obj("cmd-a", entry("null", q(DETAIL), q(FP_A), "5",
                "3"))).text()));

        // Header and validation rules (A4).
        r.add(reject("version 2", one.version("2").text()));
        r.add(reject("version 0", one.version("0").text()));
        r.add(reject("version -1", one.version("-1").text()));
        r.add(rejectEarlier("version 4294967297 (Go int: mismatch; Java int: out of range)",
                one.version("4294967297").text()));
        r.add(reject("wrong device_id", one.device(q("dev-2")).text()));
        r.add(reject("device_id differs only in case", one.device(q("DEV-1")).text()));
        r.add(reject("device_id with a trailing space", one.device(q("dev-1 ")).text()));
        r.add(reject("executed null", J.empty().executed("null").text()));
        r.add(reject("executed object then executed null", one.extra(",\"executed\":null").text()));
        r.add(acceptAs("executed null then executed object", J.empty().executed("null").last("5").epoch("3")
                .effects("1").extra(",\"executed\":" + obj("cmd-a", ENTRY_A)).text(), one.text()));
        r.add(lazyAccept("10000 entries", () -> many(10_000)));
        r.add(lazyReject("10001 entries", () -> many(10_001)));
        r.add(reject("simulated_effects 2 for one entry", one.effects("2").text()));
        r.add(reject("simulated_effects 0 for one entry", one.effects("0").text()));
        r.add(reject("empty id", one.executed(obj("", ENTRY_A)).text()));
        r.add(reject("fingerprint of 63 hex digits", withFingerprint(FP_A.substring(1))));
        r.add(reject("fingerprint of 65 hex digits", withFingerprint(FP_A + "0")));
        r.add(reject("fingerprint of 66 hex digits (33 bytes)", withFingerprint(FP_A + "00")));
        r.add(reject("fingerprint of 64 chars with a non-hex digit", withFingerprint("g" + FP_A.substring(1))));
        r.add(reject("empty fingerprint", withFingerprint("")));
        r.add(reject("sequence 0", one.last("0").executed(obj("cmd-a", entry("1", q(DETAIL), q(FP_A), "0", "3")))
                .text()));
        r.add(reject("entry lease_epoch 0", one.epoch("0").executed(obj("cmd-a", entry("1", q(DETAIL), q(FP_A), "5",
                "0"))).text()));
        for (String result : List.of("0", "2", "3", "-1")) {
            r.add(reject("result " + result, withResult(result)));
        }
        r.add(reject("result 4294967297 overflows the Go int32 enum", withResult("4294967297")));
        r.add(reject("last_sequence above the max sequence", one.last("6").text()));
        r.add(reject("last_sequence below the max sequence", two.last("4").text()));
        r.add(reject("lease_epoch above the max epoch", one.epoch("4").text()));
        r.add(reject("lease_epoch below the max epoch", two.epoch("2").text()));
        r.add(reject("unknown top-level field", one.extra(",\"extra\":1").text()));
        r.add(reject("unknown top-level field with a null value", one.extra(",\"extra\":null").text()));
        r.add(reject("unknown field inside an entry", one.executed(obj("cmd-a",
                ENTRY_A.substring(0, ENTRY_A.length() - 1) + ",\"extra\":1}")).text()));

        // Trailing data and the 16 MiB cap.
        r.add(reject("trailing second value: {} {}", "{} {}"));
        r.add(reject("trailing second value: the valid journal twice", one.text() + one.text()));
        r.add(reject("trailing second value: null null", "null null"));
        r.add(reject("trailing garbage", one.text() + "x"));
        r.add(reject("trailing close bracket", one.text() + "]"));
        r.add(acceptAs("trailing whitespace", one.text() + " \n\t\r\n", one.text()));
        r.add(lazyReject("closing brace is the last byte inside the cap, garbage after the cap",
                () -> closingBraceAt(CAP - 1, "garbage}{".getBytes(UTF_8))));
        r.add(lazyReject("whitespace padding to the cap, garbage after the cap",
                () -> padToCap(one.text(), "not json at all".getBytes(UTF_8))));
        r.add(lazyAccept("closing brace at the exact size limit",
                () -> closingBraceAt(CAP - 1, new byte[0]), one.text()));
        r.add(lazyAccept("trailing whitespace to the exact size limit",
                () -> padToCap(one.text(), new byte[0]), one.text()));
        r.add(lazyReject("one extra space beyond the size limit", () -> padToCap(one.text(), bytes(' '))));
        r.add(lazyReject("closing brace is the first byte after the cap (value cut by the cap)",
                () -> closingBraceAt(CAP, new byte[0])));

        // uint64 grammar (A4).
        r.add(accept("sequence and last_sequence 2^64-1, canonical decimal",
                one.last(MAX_U64).executed(obj("cmd-a", entry("1", q(DETAIL), q(FP_A), MAX_U64, "3"))).text()));
        r.add(accept("every uint64 field 2^64-1 except effects", one.last(MAX_U64).epoch(MAX_U64)
                .executed(obj("cmd-a", entry("1", q(DETAIL), q(FP_A), MAX_U64, MAX_U64))).text()));
        r.add(accept("sequence 2^63 is not written as a negative number",
                one.last(TWO_POW_63).executed(obj("cmd-a", entry("1", q(DETAIL), q(FP_A), TWO_POW_63, "3"))).text()));
        r.add(reject("sequence and last_sequence 2^64",
                one.last(TWO_POW_64).executed(obj("cmd-a", entry("1", q(DETAIL), q(FP_A), TWO_POW_64, "3"))).text()));
        r.add(reject("last_sequence 2^64 on an empty journal", "{\"last_sequence\":" + TWO_POW_64 + "}"));
        r.add(reject("last_sequence -0", "{\"last_sequence\":-0}"));
        r.add(reject("last_sequence -1", "{\"last_sequence\":-1}"));
        r.add(reject("simulated_effects -0", "{\"simulated_effects\":-0}"));
        r.add(reject("last_sequence 1e3", one.last("1e3").executed(obj("cmd-a",
                entry("1", q(DETAIL), q(FP_A), "1000", "3"))).text()));
        r.add(reject("sequence 1E3", one.last("1000").executed(obj("cmd-a",
                entry("1", q(DETAIL), q(FP_A), "1E3", "3"))).text()));
        r.add(reject("sequence 5.0", one.executed(obj("cmd-a", entry("1", q(DETAIL), q(FP_A), "5.0", "3"))).text()));
        r.add(reject("last_sequence 1.0 on an empty journal", "{\"last_sequence\":1.0}"));
        r.add(reject("lease_epoch 3.0", one.epoch("3.0").text()));
        r.add(reject("leading zero 05 (invalid JSON)", one.last("05").text()));

        // Prefilled decode (A4).
        r.add(acceptAs("{} is the empty prefilled state", "{}", EMPTY_CANONICAL));
        r.add(acceptAs("null scalar headers keep the prefilled values",
                "{\"version\":null,\"device_id\":null,\"last_sequence\":null,\"lease_epoch\":null,"
                        + "\"simulated_effects\":null}", EMPTY_CANONICAL));
        r.add(acceptAs("upper- and mixed-case keys; re-marshal uses Go's lower-case names",
                "{\"VERSION\":1,\"Device_ID\":\"dev-1\",\"LAST_SEQUENCE\":5,\"Lease_Epoch\":3,\"SIMULATED_EFFECTS\":1,"
                        + "\"EXECUTED\":{\"cmd-a\":{\"RESULT\":1,\"Detail\":\"" + DETAIL + "\",\"FINGERPRINT\":\"" + FP_A
                        + "\",\"Sequence\":5,\"LEASE_EPOCH\":3}}}", one.text()));
        // Go folds field names with Unicode simple folding: U+017F (long s) is in the orbit of 's'. Java aliases it.
        r.add(acceptAs("long s (U+017F) in every field name that has an s; Go folds it to s",
                "{\"verſion\":1,\"device_id\":\"dev-1\",\"laſt_ſequence\":5,\"leaſe_epoch\":3,"
                        + "\"ſimulated_effectſ\":1,\"executed\":{\"cmd-a\":{\"reſult\":1,\"detail\":\""
                        + DETAIL + "\",\"fingerprint\":\"" + FP_A + "\",\"ſequence\":5,\"leaſe_epoch\":3}}}",
                one.text()));
        r.add(acceptAs("long s mixed with upper case and the other s positions",
                "{\"VERſION\":1,\"Device_ID\":\"dev-1\",\"LAſT_SEQUENCE\":5,\"LEAſE_EPOCH\":3,"
                        + "\"ſIMULATED_EFFECTS\":1,\"EXECUTED\":{\"cmd-a\":{\"REſULT\":1,\"Detail\":\""
                        + DETAIL + "\",\"FINGERPRINT\":\"" + FP_A + "\",\"ſEQUENCE\":5,\"Leaſe_Epoch\":3}}}",
                one.text()));
        r.add(reject("dotless i (U+0131) does not fold to i", "{\"devıce_id\":\"dev-1\"}"));
        r.add(reject("Kelvin sign (U+212A) in a name matches no field", "{\"Kersion\":1}"));
        r.add(acceptAs("two executed members with disjoint complete ids are unioned",
                two.executed(obj("cmd-a", ENTRY_A4)).extra(",\"executed\":" + obj("cmd-b", ENTRY_B5)).text(),
                two.text()));
        r.add(acceptAs("executed and EXECUTED members are unioned",
                two.executed(obj("cmd-a", ENTRY_A4)).extra(",\"EXECUTED\":" + obj("cmd-b", ENTRY_B5)).text(),
                two.text()));
        r.add(reject("empty file", ""));
        r.add(reject("whitespace-only file", " \n\t "));

        // Root token and executed duplicates (A6).
        for (String root : List.of("5", "\"x\"", "true", "false", "\"\"", "[]", "[{}]")) {
            r.add(reject("root " + root, root));
        }
        r.add(acceptAs("root null keeps the empty prefilled state", "null", EMPTY_CANONICAL));
        r.add(acceptAs("root null with surrounding whitespace", " \nnull\n ", EMPTY_CANONICAL));
        r.add(reject("duplicate id in one executed object, later value only {\"detail\":\"x\"}",
                one.executed("{\"cmd-a\":" + ENTRY_A + ",\"cmd-a\":{\"detail\":\"x\"}}").text()));
        r.add(reject("same id in two executed members, the second only {\"detail\":\"x\"}",
                one.extra(",\"executed\":{\"cmd-a\":{\"detail\":\"x\"}}").text()));
        r.add(acceptAs("duplicate id in one executed object, the later complete value replaces a partial one",
                one.executed("{\"cmd-a\":{\"detail\":\"x\"},\"cmd-a\":" + ENTRY_A + "}").text(), one.text()));
        r.add(acceptAs("same id in two executed members, the second complete replaces a partial first",
                one.executed("{\"cmd-a\":{\"detail\":\"x\"}}").extra(",\"executed\":" + obj("cmd-a", ENTRY_A))
                        .text(), one.text()));
        r.add(reject("executed {\"a\":null} with simulated_effects 0", "{\"executed\":{\"a\":null}}"));
        r.add(reject("executed {\"a\":null} with simulated_effects 1",
                "{\"simulated_effects\":1,\"executed\":{\"a\":null}}"));
        r.add(reject("executed {\"a\":{}} with simulated_effects 1",
                "{\"simulated_effects\":1,\"executed\":{\"a\":{}}}"));

        // Byte encoding gate (A11).
        String valid = one.text();
        r.add(lazyReject("UTF-8 BOM before a valid journal", () -> concat(bytes(0xEF, 0xBB, 0xBF), valid.getBytes(UTF_8))));
        r.add(lazyReject("UTF-8 BOM after leading whitespace",
                () -> concat(bytes(' ', 0xEF, 0xBB, 0xBF), valid.getBytes(UTF_8))));
        r.add(lazyReject("valid journal encoded UTF-16LE", () -> valid.getBytes(StandardCharsets.UTF_16LE)));
        r.add(lazyReject("valid journal encoded UTF-16BE", () -> valid.getBytes(StandardCharsets.UTF_16BE)));
        r.add(lazyReject("valid journal encoded UTF-16 with BOM (FE FF)", () -> valid.getBytes(StandardCharsets.UTF_16)));
        r.add(lazyReject("valid journal encoded UTF-16LE with BOM (FF FE)",
                () -> concat(bytes(0xFF, 0xFE), valid.getBytes(StandardCharsets.UTF_16LE))));
        r.add(lazyReject("valid journal encoded UTF-32BE", () -> valid.getBytes(Charset.forName("UTF-32BE"))));
        r.add(lazyReject("valid journal encoded UTF-32LE", () -> valid.getBytes(Charset.forName("UTF-32LE"))));
        r.add(lazyReject("root null encoded UTF-16BE", () -> "null".getBytes(StandardCharsets.UTF_16BE)));
        r.add(lazyReject("valid journal, whitespace, then 0x00 inside the cap",
                () -> concat(valid.getBytes(UTF_8), bytes(' ', '\n', 0x00))));
        r.add(lazyReject("0x00 before the value", () -> concat(bytes(0x00), valid.getBytes(UTF_8))));
        r.add(lazyReject("valid journal with 0x00 only after the cap", () -> padToCap(valid, bytes(0x00))));

        // Type rows, each with an otherwise valid header (A11).
        r.add(reject("\"executed\":[]", J.empty().executed("[]").text()));
        r.add(reject("\"executed\":5", J.empty().executed("5").text()));
        r.add(reject("\"executed\":\"x\"", J.empty().executed("\"x\"").text()));
        r.add(reject("\"executed\":{\"a\":[]}", J.empty().effects("1").executed("{\"a\":[]}").text()));
        r.add(reject("\"executed\":{\"a\":5}", J.empty().effects("1").executed("{\"a\":5}").text()));
        r.add(reject("\"executed\":{\"a\":\"x\"}", J.empty().effects("1").executed("{\"a\":\"x\"}").text()));
        r.add(reject("a complete entry plus \"cmd-z\":[]", one.executed("{\"cmd-a\":" + ENTRY_A + ",\"cmd-z\":[]}")
                .text()));
        r.add(reject("a complete entry plus \"cmd-z\":5", one.executed("{\"cmd-a\":" + ENTRY_A + ",\"cmd-z\":5}")
                .text()));
        r.add(reject("a complete entry plus \"cmd-z\":\"x\"",
                one.executed("{\"cmd-a\":" + ENTRY_A + ",\"cmd-z\":\"x\"}").text()));
        r.add(reject("a complete entry plus \"cmd-z\":true",
                one.executed("{\"cmd-a\":" + ENTRY_A + ",\"cmd-z\":true}").text()));
        r.add(reject("\"result\":\"ACK_RESULT_SUCCEEDED\"", withResult(q("ACK_RESULT_SUCCEEDED"))));
        r.add(reject("\"result\":\"1\"", withResult(q("1"))));
        r.add(reject("\"result\":1.0", withResult("1.0")));
        r.add(reject("\"result\":true", withResult("true")));
        r.add(reject("\"version\":\"1\"", one.version(q("1")).text()));
        r.add(reject("\"version\":1.0", one.version("1.0").text()));
        r.add(reject("\"version\":1e0", one.version("1e0").text()));
        r.add(reject("\"version\":true", one.version("true").text()));
        r.add(reject("\"device_id\":5", one.device("5").text()));
        r.add(reject("\"device_id\":true", one.device("true").text()));
        r.add(reject("64-digit numeric fingerprint",
                one.executed(obj("cmd-a", entry("1", q(DETAIL), "1234567890".repeat(6) + "1234", "5", "3"))).text()));
        r.add(reject("\"detail\":5", one.executed(obj("cmd-a", entry("1", "5", q(FP_A), "5", "3"))).text()));
        r.add(reject("\"last_sequence\":\"5\"", one.last(q("5")).text()));
        r.add(reject("\"sequence\":\"5\"", one.executed(obj("cmd-a", entry("1", q(DETAIL), q(FP_A), q("5"), "3")))
                .text()));
        r.add(reject("\"simulated_effects\":\"1\"", one.effects(q("1")).text()));

        // JSON syntax the strict reader must not relax.
        r.add(reject("block comment after the value", "{}/**/"));
        r.add(reject("line comment before the value", "// c\n{}"));
        r.add(reject("single-quoted name", "{'version':1}"));
        r.add(reject("unquoted name", "{version:1}"));
        r.add(reject("trailing comma", "{\"version\":1,}"));
        r.add(reject("NaN number", "{\"last_sequence\":NaN}"));
        r.add(reject("raw TAB inside detail",
                one.executed(obj("cmd-a", entry("1", q("a\tb"), q(FP_A), "5", "3"))).text()));
        r.add(lazyReject("raw 0x01 inside detail", () -> splice(
                one.executed(obj("cmd-a", entry("1", q("a@@b"), q(FP_A), "5", "3"))).text(), bytes(0x01))));
        r.add(reject("invalid escape in detail",
                one.executed(obj("cmd-a", entry("1", q("a\\xb"), q(FP_A), "5", "3"))).text()));

        // Ill-formed UTF-8 that changes a compared value (A12): reject in both.
        r.add(lazyRejectEarlier("device_id last char as 2-byte overlong C0 B1", DEVICE,
                () -> splice(one.device(q("dev-@@")).text(), bytes(0xC0, 0xB1))));
        r.add(lazyRejectEarlier("device_id last char as 2-byte overlong C1 A1", "dev-a",
                () -> splice(one.device(q("dev-@@")).text(), bytes(0xC1, 0xA1))));
        r.add(lazyRejectEarlier("device_id last char as 3-byte overlong E0 80 B1", DEVICE,
                () -> splice(one.device(q("dev-@@")).text(), bytes(0xE0, 0x80, 0xB1))));
        r.add(lazyRejectEarlier("fingerprint hex digit a as 2-byte overlong C1 A1", DEVICE,
                () -> splice(withFingerprint(FP_A.substring(0, 10) + "@@" + FP_A.substring(11)), bytes(0xC1, 0xA1))));

        // Pinned fail-closed rows (A12): Go accepts with U+FFFD, Java rejects ill-formed UTF-8.
        r.add(failClosedDetail("detail with overlong C0 B2", bytes(0xC0, 0xB2), "x@@y"));
        r.add(failClosedDetail("detail with surrogate ED A0 80", bytes(0xED, 0xA0, 0x80), "x@@y"));
        r.add(failClosedDetail("detail with code point above U+10FFFF F4 90 80 80", bytes(0xF4, 0x90, 0x80, 0x80),
                "x@@y"));
        r.add(failClosedDetail("detail with a stray continuation 80", bytes(0x80), "x@@y"));
        r.add(failClosedDetail("detail with truncated E2 82 before the closing quote", bytes(0xE2, 0x82), "x@@"));

        // Name length (A12, optional pinned row) and its accepted boundary.
        String key50000 = "k".repeat(50_000);
        r.add(lazyAccept("executed id of 50,000 characters", () -> one.executed(obj(key50000, ENTRY_A)).text()));
        r.add(new Row("executed id of 50,001 characters (Jackson maxNameLength)", DEVICE, Expect.FAIL_CLOSED,
                () -> one.executed(obj("k".repeat(50_001), ENTRY_A)).text().getBytes(UTF_8), null, true, null));
        // Jackson's maxNameLength counts UTF-8 bytes of the name, not characters (review R0-P28-LD-1).
        String e25000 = "\u00e9".repeat(25_000);
        r.add(lazyAccept("executed id of 25,000 x U+00E9 (50,000 UTF-8 bytes)",
                () -> one.executed(obj(e25000, ENTRY_A)).text()));
        r.add(new Row("executed id of 25,001 x U+00E9 (50,002 UTF-8 bytes; the limit counts bytes)", DEVICE,
                Expect.FAIL_CLOSED, () -> one.executed(obj("\u00e9".repeat(25_001), ENTRY_A)).text().getBytes(UTF_8),
                null, true, null));
        r.add(new Row("executed id of 12,501 x U+1F600 (50,004 UTF-8 bytes)", DEVICE, Expect.FAIL_CLOSED,
                () -> one.executed(obj("\uD83D\uDE00".repeat(12_501), ENTRY_A)).text().getBytes(UTF_8), null, true,
                null));

        // Lone-surrogate escapes: parity rows since P2-11 (amendments B1-B3), which closed the A6 deviation. The core
        // gate rewrites each unpaired escape to U+FFFD before Jackson sees it, as Go's unquote does, in names and
        // values; both runtimes accept and json.Marshal writes the raw U+FFFD.
        r.add(acceptLoneSurrogate("lone low-surrogate escape in an id",
                () -> one.executed(obj("cmd" + u("dc00"), ENTRY_A)).text()));
        r.add(acceptLoneSurrogate("lone high-surrogate escape in detail",
                () -> one.executed(obj("cmd-a", entry("1", q("x" + u("d800") + "y"), q(FP_A), "5", "3"))).text()));
        r.add(acceptLoneSurrogate("reversed surrogate escapes in detail",
                () -> one.executed(obj("cmd-a", entry("1", q(u("de00") + u("d83d")), q(FP_A), "5", "3"))).text()));
        r.add(rejectEarlier("lone high-surrogate escape at the end of device_id",
                one.device(q(DEVICE + u("d800"))).text()));

        return r.stream();
    }

    // ---------------------------------------------------------------------------------------------------------------
    // Row factories

    private static Row accept(String name, String canonicalInput) {
        return acceptAs(name, canonicalInput, canonicalInput);
    }

    private static Row acceptAs(String name, String input, String canonical) {
        return new Row(name, DEVICE, Expect.ACCEPT, () -> input.getBytes(UTF_8), () -> canonical, false, null);
    }

    private static Row lazyAccept(String name, Supplier<String> canonicalInput) {
        return new Row(name, DEVICE, Expect.ACCEPT, () -> canonicalInput.get().getBytes(UTF_8), canonicalInput, false,
                null);
    }

    private static Row lazyAccept(String name, Supplier<byte[]> content, String canonical) {
        return new Row(name, DEVICE, Expect.ACCEPT, content, () -> canonical, false, null);
    }

    private static Row reject(String name, String input) {
        return new Row(name, DEVICE, Expect.REJECT, () -> input.getBytes(UTF_8), null, false, null);
    }

    private static Row rejectEarlier(String name, String input) {
        return new Row(name, DEVICE, Expect.REJECT, () -> input.getBytes(UTF_8), null, true, null);
    }

    private static Row lazyReject(String name, Supplier<?> content) {
        return new Row(name, DEVICE, Expect.REJECT, bytesOf(content), null, false, null);
    }

    private static Row lazyRejectEarlier(String name, String device, Supplier<byte[]> content) {
        return new Row(name, device, Expect.REJECT, content, null, true, null);
    }

    private static Row failClosedDetail(String name, byte[] illFormed, String detailWithMarker) {
        return new Row(name, DEVICE, Expect.FAIL_CLOSED,
                () -> splice(J.one().executed(obj("cmd-a", entry("1", q(detailWithMarker), q(FP_A), "5", "3"))).text(),
                        illFormed),
                null, true, U_FFFD);
    }

    /**
     * Both accept (P2-11 amendment B3). The input bytes are {@code content}; the canonical {@code json.Marshal} text is
     * the same text with each unpaired surrogate escape replaced by raw U+FFFD.
     */
    private static Row acceptLoneSurrogate(String name, Supplier<String> content) {
        return new Row(name, DEVICE, Expect.ACCEPT, () -> content.get().getBytes(UTF_8),
                () -> replaceUnpairedSurrogateEscapes(content.get()), false, null);
    }

    /**
     * Go's {@code unquote} for surrogate escapes: a high surrogate escape followed directly by a low one is kept as a
     * pair; every other surrogate escape becomes U+FFFD. Other escapes and characters are copied.
     */
    private static String replaceUnpairedSurrogateEscapes(String json) {
        StringBuilder out = new StringBuilder(json.length());
        int i = 0;
        while (i < json.length()) {
            char c = json.charAt(i);
            if (c != '\\') {
                out.append(c);
                i++;
                continue;
            }
            if (json.charAt(i + 1) != 'u') {
                out.append(json, i, i + 2);
                i += 2;
                continue;
            }
            int cp = Integer.parseInt(json.substring(i + 2, i + 6), 16);
            boolean high = cp >= 0xD800 && cp <= 0xDBFF;
            if (high && json.startsWith("\\" + "u", i + 6)) {
                int low = Integer.parseInt(json.substring(i + 8, i + 12), 16);
                if (low >= 0xDC00 && low <= 0xDFFF) {
                    out.append(json, i, i + 12);
                    i += 12;
                    continue;
                }
            }
            if (cp >= 0xD800 && cp <= 0xDFFF) {
                out.append((char) 0xFFFD);
            } else {
                out.append(json, i, i + 6);
            }
            i += 6;
        }
        return out.toString();
    }

    private static Supplier<byte[]> bytesOf(Supplier<?> content) {
        return () -> {
            Object v = content.get();
            return v instanceof String s ? s.getBytes(UTF_8) : (byte[]) v;
        };
    }

    // ---------------------------------------------------------------------------------------------------------------
    // Journal text builders

    /** A journal header with raw JSON tokens; {@code extra} is spliced in before the closing brace. */
    private record J(String version, String device, String last, String epoch, String effects, String executed,
                     String extra) {

        static J empty() {
            return new J("1", q(DEVICE), "0", "0", "0", "{}", "");
        }

        /** One entry cmd-a: sequence 5, epoch 3. */
        static J one() {
            return new J("1", q(DEVICE), "5", "3", "1", obj("cmd-a", ENTRY_A), "");
        }

        /** cmd-a (sequence 4, epoch 2) and cmd-b (sequence 5, epoch 3). */
        static J two() {
            return new J("1", q(DEVICE), "5", "3", "2", obj("cmd-a", ENTRY_A4, "cmd-b", ENTRY_B5), "");
        }

        J version(String v) {
            return new J(v, device, last, epoch, effects, executed, extra);
        }

        J device(String v) {
            return new J(version, v, last, epoch, effects, executed, extra);
        }

        J last(String v) {
            return new J(version, device, v, epoch, effects, executed, extra);
        }

        J epoch(String v) {
            return new J(version, device, last, v, effects, executed, extra);
        }

        J effects(String v) {
            return new J(version, device, last, epoch, v, executed, extra);
        }

        J executed(String v) {
            return new J(version, device, last, epoch, effects, v, extra);
        }

        J extra(String v) {
            return new J(version, device, last, epoch, effects, executed, v);
        }

        String text() {
            return "{\"version\":" + version + ",\"device_id\":" + device + ",\"last_sequence\":" + last
                    + ",\"lease_epoch\":" + epoch + ",\"simulated_effects\":" + effects + ",\"executed\":" + executed
                    + extra + "}";
        }
    }

    private static String entry(String result, String detail, String fingerprint, String sequence, String epoch) {
        return "{\"result\":" + result + ",\"detail\":" + detail + ",\"fingerprint\":" + fingerprint + ",\"sequence\":"
                + sequence + ",\"lease_epoch\":" + epoch + "}";
    }

    /** An object of raw (already JSON-escaped) keys and raw values. */
    private static String obj(String... keysAndValues) {
        StringBuilder sb = new StringBuilder("{");
        for (int i = 0; i < keysAndValues.length; i += 2) {
            if (i > 0) {
                sb.append(',');
            }
            sb.append(q(keysAndValues[i])).append(':').append(keysAndValues[i + 1]);
        }
        return sb.append('}').toString();
    }

    private static String q(String raw) {
        return "\"" + raw + "\"";
    }

    /** The six characters of a JSON unicode escape for {@code hex4}. */
    private static String u(String hex4) {
        return "\\" + "u" + hex4;
    }

    private static String withFingerprint(String fingerprint) {
        return J.one().executed(obj("cmd-a", entry("1", q(DETAIL), q(fingerprint), "5", "3"))).text();
    }

    private static String withResult(String result) {
        return J.one().executed(obj("cmd-a", entry(result, q(DETAIL), q(FP_A), "5", "3"))).text();
    }

    /** {@code n} valid entries c00001..: sequence i, epoch 1. Already canonical (keys sort numerically). */
    private static String many(int n) {
        StringBuilder sb = new StringBuilder(n * 160);
        sb.append("{\"version\":1,\"device_id\":\"").append(DEVICE).append("\",\"last_sequence\":").append(n)
                .append(",\"lease_epoch\":1,\"simulated_effects\":").append(n).append(",\"executed\":{");
        for (int i = 1; i <= n; i++) {
            if (i > 1) {
                sb.append(',');
            }
            sb.append(q(String.format("c%05d", i))).append(':')
                    .append(entry("1", q(DETAIL), q(FP_A), Integer.toString(i), "1"));
        }
        return sb.append("}}").toString();
    }

    /** The one-entry journal padded with spaces to exactly the cap, then {@code after} past the cap. */
    private static byte[] padToCap(String json, byte[] after) {
        byte[] value = json.getBytes(UTF_8);
        byte[] out = new byte[CAP + after.length];
        System.arraycopy(value, 0, out, 0, value.length);
        Arrays.fill(out, value.length, CAP, (byte) ' ');
        System.arraycopy(after, 0, out, CAP, after.length);
        return out;
    }

    /**
     * The one-entry journal with spaces before its final {@code '}'}, which lands at index {@code braceIndex}, then
     * {@code after}. Index {@code CAP - 1} is the last permitted byte. Index {@code CAP} is the overflow sentinel.
     */
    private static byte[] closingBraceAt(int braceIndex, byte[] after) {
        byte[] value = J.one().text().getBytes(UTF_8);
        byte[] out = new byte[braceIndex + 1 + after.length];
        System.arraycopy(value, 0, out, 0, value.length - 1);
        Arrays.fill(out, value.length - 1, braceIndex, (byte) ' ');
        out[braceIndex] = '}';
        System.arraycopy(after, 0, out, braceIndex + 1, after.length);
        return out;
    }

    /** Replaces the single {@code @@} marker in {@code text} with raw bytes. */
    private static byte[] splice(String text, byte[] replacement) {
        byte[] b = text.getBytes(UTF_8);
        byte[] marker = "@@".getBytes(UTF_8);
        int at = indexOf(b, marker, 0);
        if (at < 0 || indexOf(b, marker, at + 1) >= 0) {
            throw new IllegalArgumentException("need exactly one @@ marker: " + text);
        }
        ByteArrayOutputStream out = new ByteArrayOutputStream(b.length + replacement.length);
        out.write(b, 0, at);
        out.writeBytes(replacement);
        out.write(b, at + marker.length, b.length - at - marker.length);
        return out.toByteArray();
    }

    private static int indexOf(byte[] haystack, byte[] needle, int from) {
        outer:
        for (int i = from; i <= haystack.length - needle.length; i++) {
            for (int j = 0; j < needle.length; j++) {
                if (haystack[i + j] != needle[j]) {
                    continue outer;
                }
            }
            return i;
        }
        return -1;
    }

    private static byte[] bytes(int... values) {
        byte[] out = new byte[values.length];
        for (int i = 0; i < values.length; i++) {
            out[i] = (byte) values[i];
        }
        return out;
    }

    private static byte[] concat(byte[] a, byte[] b) {
        byte[] out = Arrays.copyOf(a, a.length + b.length);
        System.arraycopy(b, 0, out, a.length, b.length);
        return out;
    }

    // ---------------------------------------------------------------------------------------------------------------
    // The two runtimes

    /** Java's verdict: the re-marshalled snapshot on accept, or the {@code JournalException}. */
    private record JavaOutcome(byte[] encoded, boolean failed, DeviceState.JournalException rejected) {
        String message() {
            return rejected == null ? null : rejected.getMessage();
        }
    }

    private static JavaOutcome javaOpen(Path journal, String device) {
        DeviceState state;
        try {
            state = DeviceState.open(journal.toString(), device);
        } catch (DeviceState.JournalException e) {
            return new JavaOutcome(null, false, e);
        } catch (Throwable t) {
            throw new AssertionError("DeviceState.open must fail only with JournalException, but threw " + t, t);
        }
        try {
            return new JavaOutcome(JournalCodec.encode(state.snapshot()), state.failed(), null);
        } finally {
            state.close();
        }
    }

    /**
     * {@code journalcheck open <path> <device>}. The device bytes are rebuilt by {@code printf} from octal escapes so a
     * non-ASCII device id reaches Go's argv as exact UTF-8 whatever the JVM's argument encoding is.
     */
    private static GoTool.Result goOpen(Path journal, String device) throws Exception {
        StringBuilder octal = new StringBuilder();
        for (byte b : device.getBytes(UTF_8)) {
            octal.append('\\').append(String.format("%03o", b & 0xff));
        }
        // exec: the shell becomes journalcheck, so destroying the process kills the Go helper itself.
        Process p = new ProcessBuilder("/bin/sh", "-c", "exec \"$0\" open \"$1\" \"$(printf \"$2\")\"",
                GoTool.journalcheck().toString(), journal.toString(), octal.toString()).start();
        try {
            CompletableFuture<byte[]> out = GoTool.drain(p.getInputStream());
            CompletableFuture<byte[]> err = GoTool.drain(p.getErrorStream());
            p.getOutputStream().close();
            if (!p.waitFor(60, TimeUnit.SECONDS)) {
                throw new AssertionError("journalcheck open did not finish within 60 s");
            }
            return new GoTool.Result(p.exitValue(), out.join(), new String(err.join(), UTF_8));
        } finally {
            p.destroyForcibly();
        }
    }

    private static List<String> listing(Path dir) throws Exception {
        try (Stream<Path> s = Files.list(dir)) {
            return s.map(p -> p.getFileName().toString()).toList();
        }
    }
}
