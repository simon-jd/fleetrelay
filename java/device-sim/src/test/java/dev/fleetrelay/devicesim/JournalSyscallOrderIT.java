package dev.fleetrelay.devicesim;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import fleetrelay.v1.Relay;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.InvalidPathException;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermission;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.EnumSet;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import java.util.function.UnaryOperator;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.Arguments;
import org.junit.jupiter.params.provider.MethodSource;

/**
 * Amendment A10 and design "JournalSyscallOrderIT": the production persist ({@link NioJournalDisk} through
 * {@link DeviceState#execute}) in a child JVM ({@link PersistProbeMain}) under
 * {@code strace -f -s 1048576 -xx -e trace=openat,write,fsync,fdatasync,rename,renameat,renameat2,close}.
 *
 * <p>Required on the relevant descriptors, in this order: one {@code openat} of {@code <dir>/.fleetrelay-journal-*}
 * with exactly {@code O_RDWR|O_CREAT|O_EXCL|O_CLOEXEC} and mode {@code 0600} returning F; the writes on F, whose
 * decoded payloads concatenate to the snapshot bytes and whose return values sum to the snapshot length; one
 * {@code fsync(F)} after the writes and no {@code fdatasync}; {@code close(F)}; one {@code rename*} from that temp
 * path to the journal path; an {@code openat} of the directory with exactly {@code O_RDONLY|O_CLOEXEC} returning D,
 * then {@code fsync(D)}. Never an {@code openat} of the journal path with {@code O_WRONLY}, {@code O_RDWR},
 * {@code O_CREAT} or {@code O_TRUNC}, and never a write on a descriptor opened on the journal path. The final file is
 * byte-equal to the expected snapshot bytes, which the test computes on its own from the deterministic probe command.
 *
 * <p>The checker itself is exercised on hand-built logs: it must accept the production shape (including split
 * {@code <unfinished ...>} / {@code resumed} lines and a retried short write) and reject each negative-control
 * mutation of the design that this test owns ({@code fsyncDir} no-op, {@code FileChannel.force(false)} or
 * {@code fdatasync}, {@code Files.write} of the final path) plus other order and flag mutations.
 *
 * <p>Runs twice in one journal directory: from an absent journal, then over the existing journal in a second process
 * with a second command at a higher sequence and epoch. A missing {@code strace} fails the test; it never skips. The
 * raw logs and a decoded summary of the persist calls are kept under {@code target/p2-8-strace/}.
 */
@Timeout(value = 5, unit = TimeUnit.MINUTES)
class JournalSyscallOrderIT {

    /** HTML-escaped by the journal writer, so the persisted bytes are not the raw id. */
    static final String DEVICE = "sim-<probe>&1";

    static final String TRACE_SET = "openat,write,fsync,fdatasync,rename,renameat,renameat2,close";

    private static final long CHILD_TIMEOUT_SECONDS = 180;

    @TempDir
    Path tmp;

    @Test
    void productionPersistSyscallOrderFromAbsentThenOverExistingJournal() throws Exception {
        Path strace = findOnPath("strace");
        assertThat(strace).as("strace must be on PATH (this test never skips)").isNotNull();

        Path dir = Files.createDirectories(tmp.resolve("journal-dir")).toRealPath();
        Path cwd = Files.createDirectories(tmp.resolve("cwd")).toRealPath();
        Path journal = dir.resolve("journal.json");
        Path evidence = TestFixtures.moduleDir().resolve("target/p2-8-strace");
        Files.createDirectories(evidence);

        // Run 1: no journal yet.
        Relay.Command c1 = PersistProbeMain.command("probe-1", 1, 1);
        CachedResult r1 = new CachedResult(1, DeviceState.SUCCEEDED_DETAIL, CommandDigest.hex(c1), 1, 1);
        Snapshot s1 = Snapshot.fresh(DEVICE).withExecution("probe-1", r1, 1, 1);
        byte[] expected1 = JournalCodec.encode(s1);
        assertThat(new String(expected1, StandardCharsets.UTF_8)).isEqualTo(
                "{\"version\":1,\"device_id\":\"sim-\\u003cprobe\\u003e\\u00261\",\"last_sequence\":1,"
                        + "\"lease_epoch\":1,\"simulated_effects\":1,\"executed\":{\"probe-1\":{\"result\":1,"
                        + "\"detail\":\"executed by deterministic simulator\",\"fingerprint\":\"" + r1.fingerprint()
                        + "\",\"sequence\":1,\"lease_epoch\":1}}}");
        assertThat(journal).doesNotExist();

        Trace t1 = traceProbe(strace, cwd, evidence.resolve("first-persist.log"), journal, "probe-1", 1, 1);
        assertThat(t1.stdout()).isEqualTo(expected1.length + "\n");
        Persist p1 = verifyPersist(t1, cwd, dir, journal, expected1);
        assertThat(p1.journalReadsBeforeTemp()).as("run 1 must not open an existing journal").isZero();
        writeSummary(evidence.resolve("first-persist.summary.txt"), t1, p1, expected1);
        verifyDisk(dir, journal, expected1, s1);

        // Run 2: a second process over the journal run 1 left, a second command with a higher sequence and epoch.
        Relay.Command c2 = PersistProbeMain.command("probe-2", 7, 2);
        CachedResult r2 = new CachedResult(1, DeviceState.SUCCEEDED_DETAIL, CommandDigest.hex(c2), 7, 2);
        Snapshot s2 = s1.withExecution("probe-2", r2, 7, 2);
        byte[] expected2 = JournalCodec.encode(s2);
        assertThat(new String(expected2, StandardCharsets.UTF_8)).isEqualTo(
                "{\"version\":1,\"device_id\":\"sim-\\u003cprobe\\u003e\\u00261\",\"last_sequence\":7,"
                        + "\"lease_epoch\":2,\"simulated_effects\":2,\"executed\":{\"probe-1\":{\"result\":1,"
                        + "\"detail\":\"executed by deterministic simulator\",\"fingerprint\":\"" + r1.fingerprint()
                        + "\",\"sequence\":1,\"lease_epoch\":1},\"probe-2\":{\"result\":1,"
                        + "\"detail\":\"executed by deterministic simulator\",\"fingerprint\":\"" + r2.fingerprint()
                        + "\",\"sequence\":7,\"lease_epoch\":2}}}");

        Trace t2 = traceProbe(strace, cwd, evidence.resolve("existing-journal.log"), journal, "probe-2", 7, 2);
        assertThat(t2.stdout()).isEqualTo(expected2.length + "\n");
        Persist p2 = verifyPersist(t2, cwd, dir, journal, expected2);
        assertThat(p2.journalReadsBeforeTemp()).as("run 2 loads the existing journal read-only").isPositive();
        assertThat(p2.tempPath()).isNotEqualTo(p1.tempPath());
        writeSummary(evidence.resolve("existing-journal.summary.txt"), t2, p2, expected2);
        verifyDisk(dir, journal, expected2, s2);
    }

    /**
     * Review R0-A8-TI-1: a bare relative journal path ({@code DEVICE_JOURNAL_PATH=journal.json}). Go's
     * {@code filepath.Dir} gives {@code .}, so after the rename the working directory itself is opened
     * ({@code openat(AT_FDCWD, ".", O_RDONLY|O_CLOEXEC)}) and fsynced. Skipping that fsync for a bare path fails here.
     */
    @Test
    void bareRelativeJournalPathSyncsTheWorkingDirectory() throws Exception {
        Path strace = findOnPath("strace");
        assertThat(strace).as("strace must be on PATH (this test never skips)").isNotNull();
        Path dir = Files.createDirectories(tmp.resolve("bare")).toRealPath();
        Path journal = dir.resolve("journal.json");
        Path evidence = TestFixtures.moduleDir().resolve("target/p2-8-strace");
        Files.createDirectories(evidence);

        Relay.Command c = PersistProbeMain.command("probe-bare", 3, 1);
        CachedResult r = new CachedResult(1, DeviceState.SUCCEEDED_DETAIL, CommandDigest.hex(c), 3, 1);
        Snapshot s = Snapshot.fresh(DEVICE).withExecution("probe-bare", r, 3, 1);
        byte[] expected = JournalCodec.encode(s);

        Trace t = traceProbe(strace, dir, evidence.resolve("bare-path.log"), Path.of("journal.json"), "probe-bare",
                3, 1);
        assertThat(t.stdout()).isEqualTo(expected.length + "\n");
        Persist p = verifyPersist(t, dir, dir, journal, expected);
        List<Call> ordered = p.ordered();
        Call dirOpen = ordered.get(ordered.size() - 3);
        assertThat(dirOpen.name()).isEqualTo("openat");
        assertThat(stringArgs(dirOpen)).as("the synced directory is named \".\" (" + t.log() + ")")
                .containsExactly(".");
        Call publish = ordered.get(ordered.size() - 4);
        List<String> renamed = stringArgs(publish);
        assertThat(renamed.get(renamed.size() - 1)).as("rename target is the bare name").isEqualTo("journal.json");
        assertThat(renamed.get(0)).as("rename source").startsWith("./" + NioJournalDisk.TEMP_PREFIX);
        writeSummary(evidence.resolve("bare-path.summary.txt"), t, p, expected);
        verifyDisk(dir, journal, expected, s);
    }

    private static List<String> stringArgs(Call call) {
        return call.args().stream().filter(Arg::isString)
                .map(a -> new String(a.bytes(), StandardCharsets.UTF_8)).toList();
    }

    // ---------------------------------------------------------------------------------------------------------------
    // Checker self-test: hand-built strace logs of the good persist and of the design's negative-control mutations
    // (fsyncDir no-op, FileChannel.force(false) / fdatasync, Files.write of the final path) and of other orderings.
    // The same verifyPersist must accept the good shapes and reject every mutated one.

    private static final Path FAKE_CWD = Path.of("/fake/cwd");
    private static final Path FAKE_DIR = Path.of("/fake/dir");
    private static final Path FAKE_JOURNAL = FAKE_DIR.resolve("journal.json");
    private static final Path FAKE_TEMP = FAKE_DIR.resolve(".fleetrelay-journal-12345");
    private static final byte[] FAKE_BYTES =
            "{\"version\":1,\"device_id\":\"sim-\\u003cprobe\\u003e\\u00261\",\"executed\":{}}"
                    .getBytes(StandardCharsets.UTF_8);
    private static final int SPLIT = 20;

    /** strace -xx form of a string argument: every byte as a two-digit hex escape. */
    private static String q(byte[] bytes) {
        StringBuilder b = new StringBuilder(bytes.length * 4 + 2).append('"');
        for (byte x : bytes) {
            b.append("\\x").append(String.format("%02x", x & 0xFF));
        }
        return b.append('"').toString();
    }

    private static String q(Path p) {
        return q(p.toString().getBytes(StandardCharsets.UTF_8));
    }

    private static String write(int fd, byte[] all, int from, int to) {
        byte[] part = Arrays.copyOfRange(all, from, to);
        return "write(" + fd + ", " + q(part) + ", " + part.length + ") = " + part.length;
    }

    /** The production shape, one line per call, without the pid column; two writes to exercise concatenation. */
    private static List<String> goodLines() {
        return new ArrayList<>(List.of(
                "openat(AT_FDCWD, " + q(Path.of(FAKE_JOURNAL + ".lock")) + ", O_RDWR|O_CREAT|O_CLOEXEC, 0600) = 3",
                "openat(AT_FDCWD, " + q(FAKE_JOURNAL) + ", O_RDONLY) = -1 ENOENT (No such file or directory)",
                "openat(AT_FDCWD, " + q(FAKE_TEMP) + ", O_RDWR|O_CREAT|O_EXCL|O_CLOEXEC, 0600) = 5",
                write(5, FAKE_BYTES, 0, SPLIT),
                write(5, FAKE_BYTES, SPLIT, FAKE_BYTES.length),
                "fsync(5) = 0",
                "close(5) = 0",
                "rename(" + q(FAKE_TEMP) + ", " + q(FAKE_JOURNAL) + ") = 0",
                "openat(AT_FDCWD, " + q(FAKE_DIR) + ", O_RDONLY|O_CLOEXEC) = 5",
                "fsync(5) = 0",
                "close(5) = 0",
                "write(1, " + q("50\n".getBytes(StandardCharsets.UTF_8)) + ", 3) = 3",
                "+++ exited with 0 +++"));
    }

    private static int indexOfPrefix(List<String> lines, String prefix) {
        for (int i = 0; i < lines.size(); i++) {
            if (lines.get(i).startsWith(prefix)) {
                return i;
            }
        }
        throw new IllegalArgumentException("no line starts with " + prefix);
    }

    private static UnaryOperator<List<String>> replace(String prefix, String... with) {
        return lines -> {
            int i = indexOfPrefix(lines, prefix);
            lines.remove(i);
            lines.addAll(i, List.of(with));
            return lines;
        };
    }

    private Persist checkSynthetic(List<String> lines) throws IOException {
        StringBuilder b = new StringBuilder();
        for (String l : lines) {
            b.append(l.matches("^\\d+ .*") ? l : "4242 " + l).append('\n');
        }
        Path log = tmp.resolve("synthetic-" + System.nanoTime() + ".log");
        Files.writeString(log, b.toString(), StandardCharsets.ISO_8859_1);
        Trace t = new Trace(StraceLog.parse(log), "", log);
        return verifyPersist(t, FAKE_CWD, FAKE_DIR, FAKE_JOURNAL, FAKE_BYTES);
    }

    @Test
    void checkerAcceptsTheProductionShape() throws Exception {
        Persist p = checkSynthetic(goodLines());
        assertThat(p.tempPath()).isEqualTo(FAKE_TEMP);
        assertThat(p.tempFd()).isEqualTo(5);
        assertThat(p.dirFd()).isEqualTo(5);
        assertThat(p.journalReadsBeforeTemp()).isZero();
    }

    @Test
    void checkerMergesUnfinishedAndResumedLinesPerThread() throws Exception {
        List<String> lines = goodLines();
        int open = indexOfPrefix(lines, "openat(AT_FDCWD, " + q(FAKE_TEMP));
        lines.set(open, "4242 openat(AT_FDCWD, " + q(FAKE_TEMP) + ", O_RDWR|O_CREAT|O_EXCL|O_CLOEXEC, 0600"
                + " <unfinished ...>");
        lines.add(open + 1, "4243 openat(AT_FDCWD, " + q(Path.of("/sys/x")) + ", O_RDONLY|O_CLOEXEC <unfinished ...>");
        lines.add(open + 2, "4242 <... openat resumed>)           = 5");
        lines.add(open + 3, "4243 <... openat resumed>)           = 6");
        int w = indexOfPrefix(lines, "write(5, ");
        String whole = lines.get(w);
        String head = whole.substring(0, whole.lastIndexOf(") = "));
        lines.set(w, "4242 " + head + " <unfinished ...>");
        lines.add(w + 1, "4243 close(6) = 0");
        lines.add(w + 2, "4242 <... write resumed>) = " + SPLIT);
        Persist p = checkSynthetic(lines);
        assertThat(p.tempFd()).isEqualTo(5);
    }

    @Test
    void checkerAcceptsARetriedShortWrite() throws Exception {
        // The first write returns fewer bytes than asked; the retry writes the rest. Only the returned prefix counts.
        List<String> lines = replace("write(5, ",
                "write(5, " + q(Arrays.copyOfRange(FAKE_BYTES, 0, SPLIT)) + ", " + SPLIT + ") = 7",
                write(5, FAKE_BYTES, 7, SPLIT)).apply(goodLines());
        assertThatCode(() -> checkSynthetic(lines)).doesNotThrowAnyException();
    }

    static Stream<Arguments> mutations() {
        String tempOpen = "openat(AT_FDCWD, " + q(FAKE_TEMP);
        String rename = "rename(";
        String dirOpen = "openat(AT_FDCWD, " + q(FAKE_DIR) + ",";
        return Stream.of(
                Arguments.of("fdatasync instead of fsync on the temp fd (FileChannel.force(false))",
                        replace("fsync(5)", "fdatasync(5) = 0")),
                Arguments.of("second open of the temp plus fdatasync (FileChannel.open(temp).force(false))",
                        replace("fsync(5)", tempOpen + ", O_RDWR|O_CLOEXEC) = 6", "fdatasync(6) = 0", "close(6) = 0")),
                Arguments.of("second open of the temp plus fsync (FileChannel.open(temp).force(true))",
                        replace("fsync(5)", tempOpen + ", O_RDWR|O_CLOEXEC) = 6", "fsync(6) = 0", "close(6) = 0")),
                Arguments.of("fsyncDir no-op", (UnaryOperator<List<String>>) lines -> {
                    int i = indexOfPrefix(lines, dirOpen);
                    lines.subList(i, i + 3).clear();
                    return lines;
                }),
                Arguments.of("directory open but no directory fsync", replace(dirOpen,
                        "openat(AT_FDCWD, " + q(FAKE_DIR) + ", O_RDONLY|O_CLOEXEC) = 5", "close(5) = 0",
                        "openat(AT_FDCWD, " + q(Path.of("/elsewhere")) + ", O_RDONLY) = 5")),
                Arguments.of("directory fsync before the rename", (UnaryOperator<List<String>>) lines -> {
                    int r = indexOfPrefix(lines, rename);
                    String line = lines.remove(r);
                    lines.add(r + 3, line);
                    return lines;
                }),
                Arguments.of("directory opened with O_DIRECTORY", replace(dirOpen,
                        "openat(AT_FDCWD, " + q(FAKE_DIR) + ", O_RDONLY|O_CLOEXEC|O_DIRECTORY) = 5")),
                Arguments.of("Files.write of the final path instead of temp + rename",
                        (UnaryOperator<List<String>>) lines -> {
                            int i = indexOfPrefix(lines, tempOpen);
                            int r = indexOfPrefix(lines, rename);
                            lines.subList(i, r + 1).clear();
                            lines.addAll(i, List.of(
                                    "openat(AT_FDCWD, " + q(FAKE_JOURNAL) + ", O_WRONLY|O_CREAT|O_TRUNC|O_CLOEXEC,"
                                            + " 0666) = 5",
                                    write(5, FAKE_BYTES, 0, FAKE_BYTES.length), "fsync(5) = 0", "close(5) = 0"));
                            return lines;
                        }),
                Arguments.of("Files.write of the final path after a correct publish", replace("write(1, ",
                        "openat(AT_FDCWD, " + q(FAKE_JOURNAL) + ", O_WRONLY|O_CREAT|O_TRUNC|O_CLOEXEC, 0666) = 7",
                        write(7, FAKE_BYTES, 0, FAKE_BYTES.length), "close(7) = 0")),
                Arguments.of("journal path reopened O_RDWR and written", replace("write(1, ",
                        "openat(AT_FDCWD, " + q(FAKE_JOURNAL) + ", O_RDWR|O_CLOEXEC) = 7",
                        write(7, FAKE_BYTES, 0, 1), "close(7) = 0")),
                Arguments.of("journal path written through a read-only fd", replace("write(1, ",
                        "openat(AT_FDCWD, " + q(FAKE_JOURNAL) + ", O_RDONLY|O_CLOEXEC) = 7",
                        write(7, FAKE_BYTES, 0, 1), "close(7) = 0")),
                Arguments.of("a write lost (payload shorter than the snapshot)", (UnaryOperator<List<String>>) l -> {
                    l.remove(indexOfPrefix(l, "write(5, ") + 1);
                    return l;
                }),
                Arguments.of("payload bytes differ", replace("write(5, ",
                        write(5, "X".repeat(SPLIT).getBytes(StandardCharsets.UTF_8), 0, SPLIT))),
                Arguments.of("fsync before the last write", (UnaryOperator<List<String>>) lines -> {
                    int s = indexOfPrefix(lines, "fsync(5)");
                    String line = lines.remove(s);
                    lines.add(s - 1, line);
                    return lines;
                }),
                Arguments.of("close before fsync", (UnaryOperator<List<String>>) lines -> {
                    int s = indexOfPrefix(lines, "fsync(5)");
                    Collections.swap(lines, s, s + 1);
                    return lines;
                }),
                Arguments.of("temp created without O_EXCL", replace(tempOpen,
                        tempOpen + ", O_RDWR|O_CREAT|O_CLOEXEC, 0600) = 5")),
                Arguments.of("temp created without O_CLOEXEC", replace(tempOpen,
                        tempOpen + ", O_RDWR|O_CREAT|O_EXCL, 0600) = 5")),
                Arguments.of("temp created write-only", replace(tempOpen,
                        tempOpen + ", O_WRONLY|O_CREAT|O_EXCL|O_CLOEXEC, 0600) = 5")),
                Arguments.of("temp mode 0644", replace(tempOpen,
                        tempOpen + ", O_RDWR|O_CREAT|O_EXCL|O_CLOEXEC, 0644) = 5")),
                Arguments.of("temp outside the journal directory", (UnaryOperator<List<String>>) lines -> {
                    Path other = Path.of("/tmp/.fleetrelay-journal-12345");
                    lines.replaceAll(l -> l.replace(q(FAKE_TEMP), q(other)));
                    return lines;
                }),
                Arguments.of("no rename (copy fallback)", replace(rename,
                        "openat(AT_FDCWD, " + q(FAKE_JOURNAL) + ", O_WRONLY|O_CREAT|O_EXCL|O_CLOEXEC, 0600) = 6",
                        write(6, FAKE_BYTES, 0, FAKE_BYTES.length), "close(6) = 0")),
                Arguments.of("rename from another file", replace(rename,
                        "rename(" + q(FAKE_DIR.resolve("other")) + ", " + q(FAKE_JOURNAL) + ") = 0")),
                Arguments.of("rename that failed", replace(rename,
                        "rename(" + q(FAKE_TEMP) + ", " + q(FAKE_JOURNAL)
                                + ") = -1 EXDEV (Invalid cross-device link)")),
                Arguments.of("rename before close", (UnaryOperator<List<String>>) lines -> {
                    int c = indexOfPrefix(lines, "close(5)");
                    Collections.swap(lines, c, c + 1);
                    return lines;
                }),
                Arguments.of("fsync of the directory failed", (UnaryOperator<List<String>>) lines -> {
                    int d = indexOfPrefix(lines, dirOpen);
                    lines.set(d + 1, "fsync(5) = -1 EIO (Input/output error)");
                    return lines;
                }),
                Arguments.of("lock file not opened", (UnaryOperator<List<String>>) lines -> {
                    lines.remove(0);
                    return lines;
                }));
    }

    @ParameterizedTest(name = "{0}")
    @MethodSource("mutations")
    void checkerRejectsMutatedPersist(String name, UnaryOperator<List<String>> mutation) throws Exception {
        assertThatCode(() -> checkSynthetic(goodLines())).as("baseline").doesNotThrowAnyException();
        List<String> mutated = mutation.apply(goodLines());
        assertThat(mutated).as("the mutation changed the log").isNotEqualTo(goodLines());
        assertThatThrownBy(() -> checkSynthetic(mutated)).as(name).isInstanceOf(AssertionError.class);
    }

    // ---------------------------------------------------------------------------------------------------------------
    // Assertions over one trace.

    /** What {@link #verifyPersist} established; kept for the summary file and the cross-run checks. */
    record Persist(Path tempPath, int tempFd, int dirFd, List<Call> ordered, int journalReadsBeforeTemp) {}

    private static Persist verifyPersist(Trace t, Path cwd, Path dir, Path journal, byte[] expected) {
        FdTable fds = FdTable.build(t.calls(), cwd);
        String where = " (log " + t.log() + ")";

        // 1. Exactly one successful openat of a temp name in the journal directory; nothing else opens that name.
        List<OpenFd> temps = fds.opens().stream()
                .filter(o -> o.ok() && isTempName(o.path(), dir))
                .toList();
        assertThat(temps).as("successful openat of " + dir + "/" + NioJournalDisk.TEMP_PREFIX + "*" + where)
                .hasSize(1);
        OpenFd temp = temps.get(0);
        assertThat(temp.call().args().get(0).text()).as("temp openat dirfd" + where).isEqualTo("AT_FDCWD");
        assertThat(temp.flags()).as("temp openat flags" + where)
                .containsExactlyInAnyOrder("O_RDWR", "O_CREAT", "O_EXCL", "O_CLOEXEC");
        assertThat(temp.mode()).as("temp openat mode" + where).isEqualTo("0600");
        List<OpenFd> sameTemp = fds.opens().stream().filter(o -> temp.path().equals(o.path())).toList();
        assertThat(sameTemp).as("openat calls naming " + temp.path() + " (no second open)" + where)
                .containsExactly(temp);
        List<Call> otherTempOpens = fds.opens().stream()
                .filter(o -> o != temp && isTempName(o.path(), dir))
                .map(OpenFd::call)
                .filter(c -> !c.retText().contains("EEXIST"))
                .toList();
        assertThat(otherTempOpens).as("other temp openat calls (only EEXIST collisions are allowed)" + where)
                .isEmpty();
        int f = (int) temp.call().ret();

        // 2. Writes on F: payloads concatenate to the snapshot bytes; return values sum to its length.
        List<Call> writes = temp.ops("write");
        assertThat(writes).as("writes on temp fd " + f + where).isNotEmpty();
        ByteArrayOutputStream written = new ByteArrayOutputStream();
        long sum = 0;
        for (Call w : writes) {
            Arg payload = w.args().get(1);
            long count = Long.parseLong(w.args().get(2).text());
            assertThat(payload.isString()).as("write payload is a string" + where).isTrue();
            assertThat(payload.truncated()).as("write payload truncated by strace -s" + where).isFalse();
            assertThat(payload.bytes().length).as("decoded payload length equals count" + where).isEqualTo(count);
            assertThat(w.ret()).as("write return" + where).isPositive().isLessThanOrEqualTo(count);
            written.write(payload.bytes(), 0, (int) w.ret());
            sum += w.ret();
        }
        assertThat(written.toByteArray()).as("concatenated write payloads on the temp fd" + where)
                .isEqualTo(expected);
        assertThat(sum).as("sum of write return values" + where).isEqualTo(expected.length);
        int lastWrite = writes.get(writes.size() - 1).index();

        // 3. fsync(F) after the writes; never fdatasync on F.
        assertThat(temp.ops("fdatasync")).as("fdatasync on the temp fd" + where).isEmpty();
        List<Call> syncs = temp.ops("fsync");
        assertThat(syncs).as("fsync on the temp fd" + where).hasSize(1);
        Call fsyncF = syncs.get(0);
        assertThat(fsyncF.ret()).as("fsync(temp) return" + where).isZero();
        assertThat(fsyncF.index()).as("fsync(temp) after the last write" + where).isGreaterThan(lastWrite);

        // 4. close(F) after the fsync.
        Call closeF = temp.close();
        assertThat(closeF).as("close of the temp fd" + where).isNotNull();
        assertThat(closeF.ret()).as("close(temp) return" + where).isZero();
        assertThat(closeF.index()).as("close(temp) after fsync(temp)" + where).isGreaterThan(fsyncF.index());

        // 5. Exactly one rename* onto the journal path, from the temp path, after close(F).
        List<Rename> renames = Rename.all(t.calls(), cwd);
        List<Rename> intoJournal = renames.stream().filter(r -> journal.equals(r.to())).toList();
        assertThat(intoJournal).as("rename* calls onto " + journal + where).hasSize(1);
        Rename publish = intoJournal.get(0);
        assertThat(publish.from()).as("rename source" + where).isEqualTo(temp.path());
        assertThat(publish.call().ret()).as("rename return" + where).isZero();
        assertThat(publish.call().index()).as("rename after close(temp)" + where).isGreaterThan(closeF.index());
        assertThat(renames.stream().filter(r -> temp.path().equals(r.from())).toList())
                .as("rename* calls moving the temp" + where).containsExactly(publish);

        // 6. openat(dir, O_RDONLY|O_CLOEXEC) after the rename, then fsync(D), then close(D).
        List<OpenFd> dirOpens = fds.opens().stream()
                .filter(o -> o.ok() && dir.equals(o.path()) && o.call().index() > publish.call().index())
                .toList();
        List<OpenFd> synced = dirOpens.stream().filter(o -> !o.ops("fsync").isEmpty()).toList();
        assertThat(synced).as("directory openat followed by fsync after the rename" + where).hasSize(1);
        OpenFd d = synced.get(0);
        assertThat(d.flags()).as("directory openat flags (os.Open: no O_CREAT, no O_DIRECTORY)" + where)
                .containsExactlyInAnyOrder("O_RDONLY", "O_CLOEXEC");
        assertThat(d.mode()).as("directory openat has no mode argument" + where).isNull();
        assertThat(d.ops("fsync")).as("fsync calls on the directory fd" + where).hasSize(1);
        Call fsyncD = d.ops("fsync").get(0);
        assertThat(fsyncD.ret()).as("fsync(dir) return" + where).isZero();
        assertThat(d.ops("fdatasync")).as("fdatasync on the directory fd" + where).isEmpty();
        assertThat(d.ops("write")).as("writes on the directory fd" + where).isEmpty();
        assertThat(d.close()).as("close of the directory fd" + where).isNotNull();
        assertThat(d.close().index()).as("close(dir) after fsync(dir)" + where).isGreaterThan(fsyncD.index());
        for (OpenFd o : dirOpens) {
            assertThat(o.flags()).as("no directory openat creates" + where).doesNotContain("O_CREAT");
        }

        // 7. The journal path is never opened for writing and never written.
        List<OpenFd> journalOpens = fds.opens().stream().filter(o -> journal.equals(o.path())).toList();
        for (OpenFd o : journalOpens) {
            assertThat(o.flags()).as("openat of the journal path " + o.call().line() + where)
                    .doesNotContain("O_WRONLY", "O_RDWR", "O_CREAT", "O_TRUNC");
            assertThat(o.ops("write")).as("writes on a journal-path fd" + where).isEmpty();
            assertThat(o.ops("fsync")).as("fsync on a journal-path fd" + where).isEmpty();
            assertThat(o.ops("fdatasync")).as("fdatasync on a journal-path fd" + where).isEmpty();
        }
        int journalReadsBeforeTemp = (int) journalOpens.stream()
                .filter(o -> o.ok() && o.call().index() < temp.call().index())
                .count();

        // 8. No fdatasync anywhere in the persist window or on any persist file.
        List<Call> windowDatasync = t.calls().stream()
                .filter(c -> c.name().equals("fdatasync"))
                .filter(c -> c.index() >= temp.call().index() && c.index() <= d.close().index())
                .toList();
        assertThat(windowDatasync).as("fdatasync between the temp openat and close(dir)" + where).isEmpty();

        // 9. The owner lock file: opened O_RDWR|O_CREAT|O_CLOEXEC 0600 before the persist, never written.
        Path lock = journal.resolveSibling(journal.getFileName() + ".lock");
        List<OpenFd> lockOpens = fds.opens().stream().filter(o -> o.ok() && lock.equals(o.path())).toList();
        assertThat(lockOpens).as("openat of the owner lock file" + where).hasSize(1);
        assertThat(lockOpens.get(0).flags()).as("lock openat flags" + where)
                .containsExactlyInAnyOrder("O_RDWR", "O_CREAT", "O_CLOEXEC");
        assertThat(lockOpens.get(0).mode()).as("lock openat mode" + where).isEqualTo("0600");
        assertThat(lockOpens.get(0).call().index()).as("lock opened before the temp" + where)
                .isLessThan(temp.call().index());
        assertThat(lockOpens.get(0).ops("write")).as("writes on the lock fd" + where).isEmpty();

        List<Call> ordered = new ArrayList<>();
        ordered.add(temp.call());
        ordered.addAll(writes);
        ordered.add(fsyncF);
        ordered.add(closeF);
        ordered.add(publish.call());
        ordered.add(d.call());
        ordered.add(fsyncD);
        ordered.add(d.close());
        return new Persist(temp.path(), f, (int) d.call().ret(), ordered, journalReadsBeforeTemp);
    }

    /** The file left behind: the snapshot bytes, mode 0600, no temp leftovers, and it reloads to the same snapshot. */
    private static void verifyDisk(Path dir, Path journal, byte[] expected, Snapshot snapshot) throws Exception {
        assertThat(Files.readAllBytes(journal)).as("final journal bytes").isEqualTo(expected);
        assertThat(Files.getPosixFilePermissions(journal)).as("journal mode (the temp's 0600 survives the rename)")
                .isEqualTo(EnumSet.of(PosixFilePermission.OWNER_READ, PosixFilePermission.OWNER_WRITE));
        try (Stream<Path> entries = Files.list(dir)) {
            assertThat(entries.map(p -> p.getFileName().toString()).sorted().toList())
                    .as("journal directory entries").containsExactly("journal.json", "journal.json.lock");
        }
        try (DeviceState reopened = DeviceState.open(journal.toString(), DEVICE)) {
            assertThat(reopened.snapshot()).isEqualTo(snapshot);
            assertThat(JournalCodec.encode(reopened.snapshot())).isEqualTo(expected);
        }
    }

    private static boolean isTempName(Path p, Path dir) {
        if (p == null || !dir.equals(p.getParent())) {
            return false;
        }
        String name = p.getFileName().toString();
        return name.startsWith(NioJournalDisk.TEMP_PREFIX) && name.length() > NioJournalDisk.TEMP_PREFIX.length();
    }

    // ---------------------------------------------------------------------------------------------------------------
    // Running the probe.

    /** One traced probe run: the parsed calls, its stdout, and where the log is kept. */
    record Trace(List<Call> calls, String stdout, Path log) {}

    private static Trace traceProbe(Path strace, Path cwd, Path log, Path journal, String id, long sequence,
                                    long epoch) throws Exception {
        Files.deleteIfExists(log);
        List<String> cmd = new ArrayList<>(List.of(strace.toString(), "-f", "-s", "1048576", "-xx",
                "-e", "trace=" + TRACE_SET, "-o", log.toString()));
        cmd.addAll(GoTool.javaCommand(PersistProbeMain.class.getName(), journal.toString(), DEVICE, id,
                Long.toUnsignedString(sequence), Long.toUnsignedString(epoch)));
        ProcessBuilder pb = new ProcessBuilder(cmd).directory(cwd.toFile());
        Process p = pb.start();
        try {
            p.getOutputStream().close();
            CompletableFuture<byte[]> out = GoTool.drain(p.getInputStream());
            CompletableFuture<byte[]> err = GoTool.drain(p.getErrorStream());
            boolean done = p.waitFor(CHILD_TIMEOUT_SECONDS, TimeUnit.SECONDS);
            assertThat(done).as("strace + probe finished within " + CHILD_TIMEOUT_SECONDS + " s").isTrue();
            String stdout = new String(out.get(30, TimeUnit.SECONDS), StandardCharsets.UTF_8);
            String stderr = new String(err.get(30, TimeUnit.SECONDS), StandardCharsets.UTF_8);
            assertThat(p.exitValue()).as("probe exit under strace; stderr:\n" + stderr).isZero();
            assertThat(log).as("strace log").isRegularFile();
            return new Trace(StraceLog.parse(log), stdout, log);
        } finally {
            // strace detaches (does not kill) its tracee when it dies, so kill the child JVM first.
            p.descendants().forEach(ProcessHandle::destroyForcibly);
            p.destroyForcibly();
            p.waitFor(10, TimeUnit.SECONDS);
        }
    }

    private static Path findOnPath(String name) {
        String path = System.getenv("PATH");
        if (path == null) {
            return null;
        }
        for (String entry : path.split(":")) {
            if (entry.isEmpty()) {
                continue;
            }
            Path candidate = Path.of(entry, name);
            if (Files.isRegularFile(candidate) && Files.isExecutable(candidate)) {
                return candidate;
            }
        }
        return null;
    }

    private static void writeSummary(Path file, Trace t, Persist p, byte[] expected) throws IOException {
        StringBuilder b = new StringBuilder();
        b.append("# strace -f -s 1048576 -xx -e trace=").append(TRACE_SET).append('\n');
        b.append("# log: ").append(t.log().getFileName()).append(", ").append(t.calls().size()).append(" calls\n");
        b.append("# temp: ").append(p.tempPath()).append(" fd ").append(p.tempFd())
                .append("; dir fd ").append(p.dirFd()).append('\n');
        b.append("# snapshot: ").append(expected.length).append(" bytes\n");
        for (Call c : p.ordered()) {
            b.append(c.decoded()).append('\n');
        }
        Files.writeString(file, b.toString(), StandardCharsets.UTF_8);
    }

    // ---------------------------------------------------------------------------------------------------------------
    // strace log model and parser.

    /** One syscall argument: raw text, and for a quoted string its decoded bytes and whether strace cut it. */
    record Arg(String text, boolean isString, byte[] bytes, boolean truncated) {
        String decodedText() {
            if (!isString) {
                return text;
            }
            return '"' + new String(bytes, StandardCharsets.UTF_8) + '"' + (truncated ? "..." : "");
        }
    }

    /**
     * One completed syscall. {@code index} is the log line on which it completed (the resumed line for a split call),
     * which orders calls by completion as strace observed them.
     */
    record Call(int index, long tid, String name, List<Arg> args, long ret, String retText, String line) {
        boolean ok() {
            return ret >= 0;
        }

        String decoded() {
            StringBuilder b = new StringBuilder();
            b.append(tid).append(' ').append(name).append('(');
            for (int i = 0; i < args.size(); i++) {
                if (i > 0) {
                    b.append(", ");
                }
                b.append(args.get(i).decodedText());
            }
            return b.append(") = ").append(retText).toString();
        }
    }

    /** Parses an {@code strace -f -xx -o} log, merging unfinished calls with their resumed halves per thread. */
    static final class StraceLog {
        private static final Pattern PREFIX = Pattern.compile("^(\\d+)\\s+(.*)$");
        private static final Pattern RESUMED = Pattern.compile("^<\\.\\.\\. ([a-z0-9_]+) resumed>(.*)$");
        private static final String UNFINISHED = "<unfinished ...>";
        private static final Pattern RET = Pattern.compile("^=\\s+(-?\\d+|\\?)(.*)$");

        private StraceLog() {}

        record Pending(String name, String head) {}

        static List<Call> parse(Path log) throws IOException {
            List<String> lines = Files.readAllLines(log, StandardCharsets.ISO_8859_1);
            Map<Long, Pending> pending = new HashMap<>();
            List<Call> calls = new ArrayList<>();
            for (int i = 0; i < lines.size(); i++) {
                String raw = lines.get(i);
                Matcher m = PREFIX.matcher(raw);
                if (!m.matches()) {
                    continue;
                }
                long tid = Long.parseLong(m.group(1));
                String rest = m.group(2);
                if (rest.startsWith("+++") || rest.startsWith("---")) {
                    continue;
                }
                Matcher resumed = RESUMED.matcher(rest);
                String text;
                if (resumed.matches()) {
                    Pending p = pending.remove(tid);
                    if (p == null || !p.name().equals(resumed.group(1))) {
                        throw new IllegalStateException("resumed without a matching unfinished call at line "
                                + (i + 1) + ": " + raw);
                    }
                    text = p.head() + resumed.group(2);
                } else if (rest.endsWith(UNFINISHED)) {
                    String head = rest.substring(0, rest.length() - UNFINISHED.length());
                    if (head.endsWith(" ")) {
                        head = head.substring(0, head.length() - 1);
                    }
                    int paren = head.indexOf('(');
                    if (paren <= 0) {
                        throw new IllegalStateException("unparsable unfinished call at line " + (i + 1) + ": " + raw);
                    }
                    pending.put(tid, new Pending(head.substring(0, paren), head));
                    continue;
                } else {
                    text = rest;
                }
                Call c = parseCall(i + 1, tid, text);
                if (c != null) {
                    calls.add(c);
                }
            }
            return calls;
        }

        /** {@code name(args) = ret[ errno (text)]}; null for a call that never returned ({@code = ?}). */
        static Call parseCall(int index, long tid, String text) {
            int paren = text.indexOf('(');
            if (paren <= 0) {
                throw new IllegalStateException("unparsable call at line " + index + ": " + text);
            }
            String name = text.substring(0, paren);
            List<Arg> args = new ArrayList<>();
            int i = paren + 1;
            StringBuilder plain = new StringBuilder();
            int depth = 0;
            boolean argStarted = false;
            Arg stringArg = null;
            while (true) {
                if (i >= text.length()) {
                    throw new IllegalStateException("unterminated argument list at line " + index + ": " + text);
                }
                char ch = text.charAt(i);
                if (ch == '"' && depth == 0 && stringArg == null && plain.toString().isBlank()) {
                    ByteArrayOutputStream bytes = new ByteArrayOutputStream();
                    i = readString(text, i + 1, bytes, index);
                    boolean truncated = text.startsWith("...", i);
                    if (truncated) {
                        i += 3;
                    }
                    stringArg = new Arg("<string>", true, bytes.toByteArray(), truncated);
                    argStarted = true;
                    continue;
                }
                if (depth == 0 && (ch == ',' || ch == ')')) {
                    if (argStarted || !plain.toString().isBlank()) {
                        if (stringArg != null && !plain.toString().isBlank()) {
                            throw new IllegalStateException("text after a string argument at line " + index + ": "
                                    + text);
                        }
                        args.add(stringArg != null ? stringArg : new Arg(plain.toString().trim(), false, null, false));
                    }
                    plain.setLength(0);
                    stringArg = null;
                    argStarted = false;
                    i++;
                    if (ch == ')') {
                        break;
                    }
                    continue;
                }
                if (ch == '{' || ch == '[') {
                    depth++;
                } else if (ch == '}' || ch == ']') {
                    depth--;
                }
                plain.append(ch);
                argStarted = true;
                i++;
            }
            String tail = text.substring(i).trim();
            Matcher r = RET.matcher(tail);
            if (!r.matches()) {
                throw new IllegalStateException("no return value at line " + index + ": " + text);
            }
            if (r.group(1).equals("?")) {
                return null;
            }
            String retText = (r.group(1) + r.group(2)).trim();
            return new Call(index, tid, name, List.copyOf(args), Long.parseLong(r.group(1)), retText, text);
        }

        /** Reads a quoted strace string starting after its opening quote; returns the index after the closing one. */
        private static int readString(String text, int i, ByteArrayOutputStream out, int index) {
            while (i < text.length()) {
                char ch = text.charAt(i);
                if (ch == '"') {
                    return i + 1;
                }
                if (ch != '\\') {
                    out.write(ch & 0xFF);
                    i++;
                    continue;
                }
                if (i + 1 >= text.length()) {
                    break;
                }
                char e = text.charAt(i + 1);
                switch (e) {
                    case 'x' -> {
                        out.write(Integer.parseInt(text.substring(i + 2, i + 4), 16));
                        i += 4;
                    }
                    case 'n' -> {
                        out.write('\n');
                        i += 2;
                    }
                    case 't' -> {
                        out.write('\t');
                        i += 2;
                    }
                    case 'r' -> {
                        out.write('\r');
                        i += 2;
                    }
                    case 'v' -> {
                        out.write(0x0b);
                        i += 2;
                    }
                    case 'f' -> {
                        out.write(0x0c);
                        i += 2;
                    }
                    case '"', '\\' -> {
                        out.write(e);
                        i += 2;
                    }
                    default -> {
                        if (e >= '0' && e <= '7') {
                            int end = i + 1;
                            while (end < text.length() && end < i + 4 && text.charAt(end) >= '0'
                                    && text.charAt(end) <= '7') {
                                end++;
                            }
                            out.write(Integer.parseInt(text.substring(i + 1, end), 8));
                            i = end;
                        } else {
                            throw new IllegalStateException("unknown escape \\" + e + " at line " + index);
                        }
                    }
                }
            }
            throw new IllegalStateException("unterminated string at line " + index + ": " + text);
        }
    }

    /** One successful or failed {@code openat}, and for a successful one what happened on its fd until close. */
    static final class OpenFd {
        private final Call call;
        private final Path path;
        private final Set<String> flags;
        private final String mode;
        private final List<Call> ops = new ArrayList<>();
        private Call close;

        OpenFd(Call call, Path path) {
            this.call = call;
            this.path = path;
            this.flags = new HashSet<>(Arrays.asList(call.args().get(2).text().split("\\|")));
            this.mode = call.args().size() > 3 ? call.args().get(3).text() : null;
        }

        Call call() {
            return call;
        }

        Path path() {
            return path;
        }

        Set<String> flags() {
            return flags;
        }

        String mode() {
            return mode;
        }

        boolean ok() {
            return call.ok();
        }

        Call close() {
            return close;
        }

        List<Call> ops(String name) {
            return ops.stream().filter(c -> c.name().equals(name)).toList();
        }

        @Override
        public String toString() {
            return call.decoded();
        }
    }

    /**
     * Descriptor lifetimes, process-wide (all threads share the table): an fd belongs to the {@code openat} that
     * returned it until the {@code close} of that number. Writes and syncs in that window are attributed to it.
     */
    record FdTable(List<OpenFd> opens) {
        static final String AT_FDCWD = "AT_FDCWD";

        static FdTable build(List<Call> calls, Path cwd) {
            List<OpenFd> opens = new ArrayList<>();
            Map<Integer, OpenFd> live = new HashMap<>();
            for (Call c : calls) {
                switch (c.name()) {
                    case "openat" -> {
                        Path p = resolve(c.args().get(0).text(), c.args().get(1), cwd, live);
                        OpenFd o = new OpenFd(c, p);
                        opens.add(o);
                        if (c.ok()) {
                            live.put((int) c.ret(), o);
                        }
                    }
                    case "close" -> {
                        OpenFd o = live.remove(fd(c));
                        if (o != null) {
                            o.close = c;
                        }
                    }
                    case "write", "fsync", "fdatasync" -> {
                        OpenFd o = live.get(fd(c));
                        if (o != null) {
                            o.ops.add(c);
                        }
                    }
                    default -> {
                        // rename* are read from the call list directly.
                    }
                }
            }
            return new FdTable(List.copyOf(opens));
        }

        static int fd(Call c) {
            return Integer.parseInt(c.args().get(0).text());
        }

        /** The path an {@code *at} call names: absolute as is, else against the cwd or the dirfd's path. */
        static Path resolve(String dirfd, Arg name, Path cwd, Map<Integer, OpenFd> live) {
            if (!name.isString() || name.truncated()) {
                return null;
            }
            Path p;
            try {
                p = Path.of(new String(name.bytes(), StandardCharsets.UTF_8));
            } catch (InvalidPathException e) {
                return null;
            }
            if (p.isAbsolute()) {
                return p.normalize();
            }
            if (AT_FDCWD.equals(dirfd)) {
                return cwd.resolve(p).normalize();
            }
            OpenFd base = live.get(Integer.parseInt(dirfd));
            return base != null && base.path() != null ? base.path().resolve(p).normalize() : null;
        }
    }

    /** A {@code rename}, {@code renameat} or {@code renameat2}, with both paths resolved. */
    record Rename(Call call, Path from, Path to) {
        static List<Rename> all(List<Call> calls, Path cwd) {
            Map<Integer, OpenFd> none = Map.of();
            List<Rename> out = new ArrayList<>();
            for (Call c : calls) {
                switch (c.name()) {
                    case "rename" -> out.add(new Rename(c,
                            FdTable.resolve(FdTable.AT_FDCWD, c.args().get(0), cwd, none),
                            FdTable.resolve(FdTable.AT_FDCWD, c.args().get(1), cwd, none)));
                    case "renameat", "renameat2" -> out.add(new Rename(c,
                            FdTable.resolve(c.args().get(0).text(), c.args().get(1), cwd, none),
                            FdTable.resolve(c.args().get(2).text(), c.args().get(3), cwd, none)));
                    default -> {
                        // not a rename
                    }
                }
            }
            return out;
        }
    }
}
