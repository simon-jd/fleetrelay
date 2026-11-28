package dev.fleetrelay.devicesim;

import static org.assertj.core.api.Assertions.assertThat;

import com.google.protobuf.ListValue;
import com.google.protobuf.NullValue;
import com.google.protobuf.Struct;
import com.google.protobuf.Timestamp;
import com.google.protobuf.Value;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.runtime.Ctx;
import fleetrelay.v1.Relay;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeUnit;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;
import tools.jackson.core.JsonParser;
import tools.jackson.core.JsonToken;

/**
 * S3 (design "S3 JournalGoInteropTest", amendment A5): the Java journal and the Go journal are the same bytes.
 *
 * <ul>
 *   <li>The Go-written fixture, loaded and persisted unchanged by the production path, is byte-identical.
 *   <li>A journal Java extends with new commands is re-marshalled byte-identically by Go's {@code json.Marshal}, and
 *       Go replays every fixture row and every Java-executed command as a cached success with the same fingerprint
 *       ({@code journalcheck verify}, built beside an unmodified {@code journal.go}).
 *   <li>Java replays the Go fixture rows at another session generation as cached successes without rewriting it.
 *   <li>The writer orders {@code executed} keys by unsigned UTF-8 bytes, not by {@link String#compareTo}.
 * </ul>
 */
@Timeout(value = 5, unit = TimeUnit.MINUTES)
class JournalGoInteropTest {

    private static final String DEVICE = TestFixtures.FIXTURE_DEVICE;
    private static final long FIXTURE_LAST_SEQUENCE = Long.parseUnsignedLong("9223372036854775814");
    private static final long FIXTURE_LEASE_EPOCH = Long.parseUnsignedLong("9223372036854775809");
    private static final long FIXTURE_EFFECTS = 5;
    private static final long NEW_GENERATION = 3;

    /** U+FFFD: UTF-8 {@code EF BF BD}; UTF-16 {@code FFFD}. */
    private static final String ID_REPLACEMENT = "�";
    /** U+1F600: UTF-8 {@code F0 9F 98 80}; UTF-16 {@code D83D DE00}, which sorts before {@code FFFD}. */
    private static final String ID_EMOJI = new String(Character.toChars(0x1F600));
    private static final String ID_HTML = "id-<a>&b";
    private static final String ID_SEPARATORS = "id- -ls- -ps";
    private static final String ID_NESTED = "nested-payload";
    private static final String ID_MAX = "no-payload-max";

    @TempDir
    Path tmp;

    // ---------------------------------------------------------------------------------------------------------------
    // 1. The unchanged Go fixture round-trips byte-identically through the Java codec and the production persist.
    // ---------------------------------------------------------------------------------------------------------------

    @Test
    void unchangedGoFixturePersistsByteIdentical() throws Exception {
        byte[] fixture = TestFixtures.fixtureBytes("journal.json");
        String fixtureText = new String(fixture, StandardCharsets.UTF_8);
        // The properties this test exists for are really in the fixture.
        assertThat(fixtureText)
                .contains("9223372036854775814", "9223372036854775809", "\\u003c", "\\u003e", "\\u0026", "\\u2028")
                .doesNotContain("<", ">", "&", " ")
                .endsWith("}");

        Path journal = copyFixture(tmp);
        Path elsewhere = Files.createDirectory(tmp.resolve("fresh")).resolve("journal.json");
        try (DeviceState state = DeviceState.open(journal.toString(), DEVICE)) {
            Snapshot snapshot = state.snapshot();
            assertThat(snapshot.lastSequence()).isEqualTo(FIXTURE_LAST_SEQUENCE);
            assertThat(snapshot.leaseEpoch()).isEqualTo(FIXTURE_LEASE_EPOCH);
            assertThat(snapshot.effects()).isEqualTo(FIXTURE_EFFECTS);
            assertThat(snapshot.deviceId()).isEqualTo(DEVICE);
            assertThat(snapshot.executed()).hasSize(5);

            byte[] encoded = JournalCodec.encode(snapshot);
            assertThat(encoded).as("JournalCodec.encode of the loaded fixture").isEqualTo(fixture);

            // Over the existing file (the lock is held by this state; the persist does not take it) ...
            JournalPersist.write(NioJournalDisk.INSTANCE, journal, JournalCodec.encode(snapshot));
            // ... and to a path that did not exist, so a no-op persist cannot pass.
            JournalPersist.write(NioJournalDisk.INSTANCE, elsewhere, JournalCodec.encode(snapshot));
        }
        assertThat(Files.readAllBytes(journal)).as("persisted over the fixture").isEqualTo(fixture);
        assertThat(Files.readAllBytes(elsewhere)).as("persisted to a new path").isEqualTo(fixture);
        assertThat(tempEntries(tmp)).isEmpty();
        assertThat(tempEntries(elsewhere.getParent())).isEmpty();
        byte[] written = Files.readAllBytes(elsewhere);
        assertThat(written[written.length - 1]).as("no trailing newline").isEqualTo((byte) '}');
    }

    // ---------------------------------------------------------------------------------------------------------------
    // 2. Java extends the Go fixture; Go re-marshals it byte-equal and replays every row as cached.
    // ---------------------------------------------------------------------------------------------------------------

    @Test
    void javaExtendedJournalIsGoByteEqualAndReplaysInGo() throws Exception {
        Path journal = copyFixture(tmp);
        List<Relay.Command> commands = newCommands();
        Snapshot afterJava;
        try (DeviceState state = DeviceState.open(journal.toString(), DEVICE)) {
            long effects = FIXTURE_EFFECTS;
            for (Relay.Command c : commands) {
                DeviceState.Execution e = state.execute(Ctx.background(), DEVICE, NEW_GENERATION, c, 0);
                assertThat(e.failure()).as("failure for %s", c.getCommandId()).isNull();
                assertThat(e.fresh()).as("fresh for %s", c.getCommandId()).isTrue();
                assertThat(e.ack().getResult()).isEqualTo(Relay.AckResult.ACK_RESULT_SUCCEEDED);
                assertThat(e.ack().getDetail()).isEqualTo(DeviceState.SUCCEEDED_DETAIL);
                assertThat(e.ack().getCommandId()).isEqualTo(c.getCommandId());
                assertThat(e.ack().getDeviceId()).isEqualTo(DEVICE);
                assertThat(e.ack().getSessionGeneration()).isEqualTo(NEW_GENERATION);
                assertThat(e.ack().getDeviceSequence()).isEqualTo(c.getDeviceSequence());
                assertThat(e.ack().getLeaseEpoch()).isEqualTo(c.getLeaseEpoch());
                effects++;
                Snapshot s = state.snapshot();
                assertThat(s.effects()).isEqualTo(effects);
                assertThat(s.lastSequence()).isEqualTo(c.getDeviceSequence());
                assertThat(s.leaseEpoch()).isEqualTo(c.getLeaseEpoch());
                assertThat(s.executed().get(c.getCommandId()).fingerprint()).isEqualTo(CommandDigest.hex(c));
                assertThat(Files.readAllBytes(journal)).as("journal after %s", c.getCommandId())
                        .isEqualTo(JournalCodec.encode(s));
            }
            assertThat(state.failed()).isFalse();
            afterJava = state.snapshot();
        }
        assertThat(tempEntries(tmp)).isEmpty();
        assertThat(afterJava.effects()).isEqualTo(FIXTURE_EFFECTS + commands.size());
        assertThat(afterJava.lastSequence()).isEqualTo(-1L);
        assertThat(Long.toUnsignedString(afterJava.lastSequence())).isEqualTo("18446744073709551615");

        byte[] javaBytes = Files.readAllBytes(journal);
        String javaText = new String(javaBytes, StandardCharsets.UTF_8);
        // Go's json.Marshal spelling, independently of the Go run below.
        assertThat(javaText)
                .contains("\"last_sequence\":18446744073709551615", "\"lease_epoch\":18446744073709551615")
                .contains("\"id-\\u003ca\\u003e\\u0026b\":{")
                .contains("\"id-\\u2028-ls-\\u2029-ps\":{")
                .contains("\"" + ID_REPLACEMENT + "\":{", "\"" + ID_EMOJI + "\":{")
                .contains("\"sequence\":9223372036854775815")
                .doesNotContain("<", ">", "&", " ", " ", "-922337")
                .endsWith("}}");

        Path extra = tmp.resolve("extra.tsv");
        StringBuilder tsv = new StringBuilder();
        for (Relay.Command c : commands) {
            tsv.append(Base64.getEncoder().encodeToString(c.toByteArray())).append('\t')
                    .append(CommandDigest.hex(c)).append('\n');
        }
        Files.writeString(extra, tsv.toString(), StandardCharsets.UTF_8);
        assertThat(TestFixtures.readTsv(extra)).extracting(TestFixtures.TsvRow::command)
                .containsExactlyElementsOf(commands);

        Path journalcheck = GoTool.journalcheck();
        GoTool.Result verify = GoTool.run(Duration.ofSeconds(60), journalcheck.toString(), "verify", journal.toString(),
                TestFixtures.fixture("commands.tsv").toString(), extra.toString());
        int rows = TestFixtures.commandsTsv().size() + commands.size();
        assertThat(verify.exit()).as("journalcheck verify\nstdout:\n%s\nstderr:\n%s", verify.stdoutText(),
                verify.stderr()).isZero();
        assertThat(verify.stdoutText().lines().filter(l -> l.startsWith("replay ")).toList())
                .hasSize(rows)
                .allSatisfy(l -> assertThat(l).contains("result=ACK_RESULT_SUCCEEDED", "fresh=false", "err=<nil>",
                        "fingerprint_match=true", "effects=" + rows, "ok=true"));
        assertThat(verify.stdoutText()).contains("rows " + rows + " effects " + rows + "\n");
        assertThat(Files.readAllBytes(journal)).as("Go replay does not rewrite").isEqualTo(javaBytes);

        GoTool.Result open = runJournalcheckOpen(journalcheck, journal);
        assertThat(open.exit()).as("journalcheck open stderr: %s", open.stderr()).isZero();
        assertThat(open.stdout()).as("Go json.Marshal of the Java journal").isEqualTo(javaBytes);

        // Java reloads what it wrote, and its own encoder reproduces the file.
        try (DeviceState reopened = DeviceState.open(journal.toString(), DEVICE)) {
            assertThat(reopened.snapshot()).isEqualTo(afterJava);
            assertThat(JournalCodec.encode(reopened.snapshot())).isEqualTo(javaBytes);
        }
    }

    // ---------------------------------------------------------------------------------------------------------------
    // 3. Java replays the Go fixture rows at generation 7 as cached successes and does not rewrite the file.
    // ---------------------------------------------------------------------------------------------------------------

    @Test
    void goFixtureRowsReplayAsCachedAtAnotherGeneration() throws Exception {
        Path journal = copyFixture(tmp);
        byte[] before = Files.readAllBytes(journal);
        Object inode = Files.getAttribute(journal, "unix:ino");
        List<TestFixtures.TsvRow> rows = TestFixtures.commandsTsv();
        assertThat(rows).hasSize(5);
        try (DeviceState state = DeviceState.open(journal.toString(), DEVICE)) {
            Snapshot loaded = state.snapshot();
            for (TestFixtures.TsvRow row : rows) {
                Relay.Command c = row.command().toBuilder().setSessionGeneration(7).build();
                DeviceState.Execution e = state.execute(Ctx.background(), DEVICE, 7, c, 0);
                assertThat(e.failure()).as("failure for %s", c.getCommandId()).isNull();
                assertThat(e.fresh()).as("fresh for %s", c.getCommandId()).isFalse();
                assertThat(e.ack().getResult()).as("result for %s", c.getCommandId())
                        .isEqualTo(Relay.AckResult.ACK_RESULT_SUCCEEDED);
                assertThat(e.ack().getDetail()).isEqualTo(DeviceState.SUCCEEDED_DETAIL);
                assertThat(e.ack().getCommandId()).isEqualTo(c.getCommandId());
                assertThat(e.ack().getSessionGeneration()).isEqualTo(7);
                assertThat(e.ack().getDeviceId()).isEqualTo(DEVICE);
                assertThat(CommandDigest.hex(c)).isEqualTo(row.fingerprint());
                assertThat(state.snapshot().effects()).isEqualTo(FIXTURE_EFFECTS);
            }
            assertThat(state.failed()).isFalse();
            assertThat(state.snapshot()).isEqualTo(loaded);
        }
        assertThat(Files.readAllBytes(journal)).as("replay does not rewrite").isEqualTo(before);
        assertThat(Files.getAttribute(journal, "unix:ino")).as("no rename over the journal").isEqualTo(inode);
        assertThat(tempEntries(tmp)).isEmpty();
    }

    // ---------------------------------------------------------------------------------------------------------------
    // 4. executed keys are written in unsigned UTF-8 byte order (U+FFFD before U+1F600), not String.compareTo order.
    // ---------------------------------------------------------------------------------------------------------------

    @Test
    void executedKeysAreWrittenInUtf8ByteOrder() throws Exception {
        assertThat(ID_EMOJI.compareTo(ID_REPLACEMENT)).as("UTF-16 order puts U+1F600 first").isNegative();
        assertThat(Arrays.compareUnsigned(ID_REPLACEMENT.getBytes(StandardCharsets.UTF_8),
                ID_EMOJI.getBytes(StandardCharsets.UTF_8))).as("UTF-8 order puts U+FFFD first").isNegative();

        Path journal = copyFixture(tmp);
        long seq = FIXTURE_LAST_SEQUENCE;
        try (DeviceState state = DeviceState.open(journal.toString(), DEVICE)) {
            // The emoji is executed first, so neither insertion order nor UTF-16 order yields the expected bytes.
            for (String id : List.of(ID_EMOJI, ID_REPLACEMENT, "￿", "é", "~")) {
                seq++;
                Relay.Command c = command(id, seq, FIXTURE_LEASE_EPOCH, null);
                DeviceState.Execution e = state.execute(Ctx.background(), DEVICE, NEW_GENERATION, c, 0);
                assertThat(e.failure()).isNull();
                assertThat(e.fresh()).isTrue();
            }
        }
        byte[] bytes = Files.readAllBytes(journal);
        int replacement = indexOf(bytes, keyToken(ID_REPLACEMENT));
        int emoji = indexOf(bytes, keyToken(ID_EMOJI));
        assertThat(replacement).as("U+FFFD key present").isNotNegative();
        assertThat(emoji).as("U+1F600 key present").isNotNegative();
        assertThat(replacement).as("U+FFFD key precedes U+1F600 key").isLessThan(emoji);

        List<String> keys = executedKeys(bytes);
        assertThat(keys).hasSize(10);
        List<String> utf8Sorted = new ArrayList<>(keys);
        utf8Sorted.sort((a, b) -> Arrays.compareUnsigned(a.getBytes(StandardCharsets.UTF_8),
                b.getBytes(StandardCharsets.UTF_8)));
        List<String> utf16Sorted = new ArrayList<>(keys);
        utf16Sorted.sort(String::compareTo);
        assertThat(keys).as("written key order").containsExactlyElementsOf(utf8Sorted);
        assertThat(utf16Sorted).as("the ids discriminate the two orders").isNotEqualTo(utf8Sorted);
    }

    // ---------------------------------------------------------------------------------------------------------------
    // helpers
    // ---------------------------------------------------------------------------------------------------------------

    private static Path copyFixture(Path dir) throws IOException {
        Path journal = dir.resolve("journal.json");
        Files.write(journal, TestFixtures.fixtureBytes("journal.json"));
        return journal;
    }

    private static List<Path> tempEntries(Path dir) throws IOException {
        try (Stream<Path> s = Files.list(dir)) {
            return s.filter(p -> p.getFileName().toString().startsWith(NioJournalDisk.TEMP_PREFIX)).toList();
        }
    }

    /**
     * New commands above the fixture's fences: sequences from {@code 2^63+7} up to {@code 2^64-1}, epochs from the
     * fixture's {@code 2^63+1} up to {@code 2^64-1}, generation 3, with ids and payloads that stress the encoders.
     */
    private static List<Relay.Command> newCommands() {
        long s = FIXTURE_LAST_SEQUENCE;
        long e = FIXTURE_LEASE_EPOCH;
        Struct html = Struct.newBuilder()
                .putFields("<tag>", Value.newBuilder().setStringValue("a<b>&c d ").build())
                .putFields("", Value.newBuilder().setStringValue("empty key").build())
                .putFields("zero", Value.newBuilder().setNumberValue(0.0).build())
                .putFields("negzero", Value.newBuilder().setNumberValue(-0.0).build())
                .putFields("f", Value.newBuilder().setBoolValue(false).build())
                .build();
        Struct inner = Struct.newBuilder()
                .putFields("deepest", Value.newBuilder().setListValue(ListValue.newBuilder()
                        .addValues(Value.newBuilder().setNullValue(NullValue.NULL_VALUE))
                        .addValues(Value.newBuilder().setBoolValue(true))
                        .addValues(Value.newBuilder().setStringValue(ID_EMOJI + ID_REPLACEMENT))
                        .addValues(Value.getDefaultInstance())
                        .addValues(Value.newBuilder().setStructValue(Struct.getDefaultInstance()))
                        .addValues(Value.newBuilder().setListValue(ListValue.getDefaultInstance())))
                        .build())
                .putFields("é", Value.newBuilder().setNumberValue(Double.NaN).build())
                .putFields("inf", Value.newBuilder().setNumberValue(Double.NEGATIVE_INFINITY).build())
                .build();
        Struct nested = Struct.newBuilder()
                .putFields("deep", Value.newBuilder().setStructValue(Struct.newBuilder()
                        .putFields("deeper", Value.newBuilder().setStructValue(inner).build())
                        .putFields("n", Value.newBuilder().setNumberValue(1e300).build()))
                        .build())
                .putFields("list", Value.newBuilder().setListValue(ListValue.newBuilder()
                        .addValues(Value.newBuilder().setNumberValue(-1.5))
                        .addValues(Value.newBuilder().setStructValue(html))).build())
                .putFields(ID_EMOJI, Value.newBuilder().setStringValue("emoji key").build())
                .build();
        return List.of(
                command(ID_REPLACEMENT, s + 1, e, nested),
                command(ID_EMOJI, s + 2, e + 1, html),
                command(ID_HTML, s + 3, e + 1, Struct.getDefaultInstance()),
                command(ID_SEPARATORS, s + 10, e + 2, nested),
                command(ID_NESTED, -2L, e + 2, Struct.newBuilder()
                        .putFields("wrap", Value.newBuilder().setListValue(ListValue.newBuilder()
                                .addValues(Value.newBuilder().setStructValue(nested))
                                .addValues(Value.newBuilder().setStructValue(inner)))
                                .build())
                        .build()),
                command(ID_MAX, -1L, -1L, null));
    }

    /** A valid command at generation 3 that expires in an hour; {@code payload} {@code null} leaves it unset. */
    private static Relay.Command command(String id, long sequence, long epoch, Struct payload) {
        Instant expires = Instant.now().plusSeconds(3600);
        Relay.Command.Builder b = Relay.Command.newBuilder()
                .setCommandId(id)
                .setIdempotencyKey(payload == null ? "" : "idem-" + id)
                .setCommandType(payload == null ? "QUERY_STATE" : "START_TASK")
                .setDeviceSequence(sequence)
                .setLeaseEpoch(epoch)
                .setSessionGeneration(NEW_GENERATION)
                .setExpiresAt(Timestamp.newBuilder().setSeconds(expires.getEpochSecond()).setNanos(123_456_789));
        if (payload != null) {
            b.setPayload(payload);
        }
        return b.build();
    }

    /**
     * {@code journalcheck open <journal> <fixture device>}. The device has a raw U+2028, so it goes through
     * {@code printf} octal escapes instead of relying on the JVM's argv encoding.
     */
    private static GoTool.Result runJournalcheckOpen(Path journalcheck, Path journal) {
        byte[] device = DEVICE.getBytes(StandardCharsets.UTF_8);
        StringBuilder octal = new StringBuilder();
        for (byte b : device) {
            int v = b & 0xFF;
            if (v >= 0x20 && v < 0x7F && v != '\\' && v != '%') {
                octal.append((char) v);
            } else {
                octal.append('\\').append(String.format("%03o", v));
            }
        }
        return GoTool.run(null, Duration.ofSeconds(60), Map.of(), null, "/bin/sh", "-c",
                "exec \"$0\" open \"$1\" \"$(printf \"$2\")\"", journalcheck.toString(), journal.toString(),
                octal.toString());
    }

    /** The bytes of {@code "id":} as {@code json.Marshal} writes a key that needs no escaping. */
    private static byte[] keyToken(String id) {
        return ("\"" + id + "\":").getBytes(StandardCharsets.UTF_8);
    }

    private static int indexOf(byte[] haystack, byte[] needle) {
        outer:
        for (int i = 0; i + needle.length <= haystack.length; i++) {
            for (int j = 0; j < needle.length; j++) {
                if (haystack[i + j] != needle[j]) {
                    continue outer;
                }
            }
            return i;
        }
        return -1;
    }

    /** The {@code executed} member names in the order they appear in the file (a streaming read, no map). */
    private static List<String> executedKeys(byte[] journal) {
        List<String> keys = new ArrayList<>();
        try (JsonParser p = GoJson.mapper().createParser(journal)) {
            assertThat(p.nextToken()).isEqualTo(JsonToken.START_OBJECT);
            while (p.nextToken() == JsonToken.PROPERTY_NAME) {
                String name = p.currentName();
                JsonToken value = p.nextToken();
                if (!name.equals("executed")) {
                    p.skipChildren();
                    continue;
                }
                assertThat(value).isEqualTo(JsonToken.START_OBJECT);
                while (p.nextToken() == JsonToken.PROPERTY_NAME) {
                    keys.add(p.currentName());
                    p.nextToken();
                    p.skipChildren();
                }
            }
        }
        assertThat(keys).as("executed keys of %s", HexFormat.of().formatHex(journal, 0, Math.min(16, journal.length)))
                .isNotEmpty();
        return keys;
    }
}
