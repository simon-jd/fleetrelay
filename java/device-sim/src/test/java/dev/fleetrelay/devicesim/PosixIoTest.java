package dev.fleetrelay.devicesim;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;
import static org.assertj.core.api.Assertions.catchThrowableOfType;

import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermission;
import java.util.EnumSet;
import java.util.Random;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;

/**
 * {@link PosixIo}: the FFM downcalls, errno captured per call ({@code Linker.Option.captureCallState("errno")}), and
 * Go's error texts. The errno strings were checked against Go 1.26.8 {@code syscall.Errno(n).Error()} on linux/amd64.
 *
 * <p>Bad-descriptor cases use fd -1, never a descriptor this test closed: in a multi-threaded JVM a closed number can
 * be reused at once by another thread, and a second close would hit that thread's file.
 */
@Timeout(value = 30, unit = TimeUnit.SECONDS)
class PosixIoTest {

    @TempDir
    Path tmp;

    @Test
    void ensureAmd64PassesOnThisHost() {
        assertThat(System.getProperty("os.arch")).isEqualTo("amd64");
        assertThat(System.getProperty("os.name")).isEqualTo("Linux");
        assertThatCode(PosixIo::ensureAmd64).doesNotThrowAnyException();
    }

    @Test
    void x86_64LinuxConstants() {
        assertThat(PosixIo.O_RDONLY).isZero();
        assertThat(PosixIo.O_RDWR).isEqualTo(2);
        assertThat(PosixIo.O_CREAT).isEqualTo(0100);
        assertThat(PosixIo.O_EXCL).isEqualTo(0200);
        assertThat(PosixIo.O_CLOEXEC).isEqualTo(02000000);
        assertThat(PosixIo.LOCK_EX).isEqualTo(2);
        assertThat(PosixIo.LOCK_NB).isEqualTo(4);
        assertThat(PosixIo.EAGAIN).isEqualTo(11);
        assertThat(PosixIo.EEXIST).isEqualTo(17);
    }

    @Test
    void openOfMissingFileIsGoTextAndEnoent() {
        Path missing = tmp.resolve("missing.json");
        PosixIo.PosixException e = catchThrowableOfType(PosixIo.PosixException.class,
                () -> PosixIo.open(missing.toString(), PosixIo.O_RDONLY | PosixIo.O_CLOEXEC, 0));
        assertThat(e).isNotNull();
        assertThat(e.getMessage()).isEqualTo("open " + missing + ": no such file or directory");
        assertThat(e.errno()).isEqualTo(2);
        assertThat(e.errnoText()).isEqualTo("no such file or directory");
        assertThat(missing).doesNotExist();
    }

    @Test
    void openUnderMissingDirectoryIsEnoent() {
        Path missing = tmp.resolve("no-such-dir").resolve("journal.json.lock");
        PosixIo.PosixException e = catchThrowableOfType(PosixIo.PosixException.class,
                () -> PosixIo.open(missing.toString(), PosixIo.O_RDWR | PosixIo.O_CREAT | PosixIo.O_CLOEXEC, 0600));
        assertThat(e).isNotNull();
        assertThat(e.getMessage()).isEqualTo("open " + missing + ": no such file or directory");
        assertThat(e.errno()).isEqualTo(2);
    }

    @Test
    void exclusiveCreateOfExistingFileIsEexist() throws Exception {
        Path existing = tmp.resolve("existing");
        Files.write(existing, new byte[] {1, 2, 3});
        PosixIo.PosixException e = catchThrowableOfType(PosixIo.PosixException.class,
                () -> PosixIo.open(existing.toString(),
                        PosixIo.O_RDWR | PosixIo.O_CREAT | PosixIo.O_EXCL | PosixIo.O_CLOEXEC, 0600));
        assertThat(e).isNotNull();
        assertThat(e.getMessage()).isEqualTo("open " + existing + ": file exists");
        assertThat(e.errno()).isEqualTo(PosixIo.EEXIST);
        assertThat(Files.readAllBytes(existing)).containsExactly(1, 2, 3);
    }

    @Test
    void secondOpenFileDescriptionInTheSameProcessCannotFlockUntilTheFirstIsClosed() throws Exception {
        Path lock = tmp.resolve("journal.json.lock");
        int first = PosixIo.open(lock.toString(), PosixIo.O_RDWR | PosixIo.O_CREAT | PosixIo.O_CLOEXEC, 0600);
        int second = -1;
        boolean firstOpen = true;
        try {
            PosixIo.flock(first, PosixIo.LOCK_EX | PosixIo.LOCK_NB);
            second = PosixIo.open(lock.toString(), PosixIo.O_RDWR | PosixIo.O_CREAT | PosixIo.O_CLOEXEC, 0600);
            assertThat(second).isNotEqualTo(first).isNotNegative();

            int fd = second;
            PosixIo.PosixException e = catchThrowableOfType(PosixIo.PosixException.class,
                    () -> PosixIo.flock(fd, PosixIo.LOCK_EX | PosixIo.LOCK_NB));
            assertThat(e).isNotNull();
            assertThat(e.errno()).isEqualTo(11);
            assertThat(e.errnoText()).isEqualTo("resource temporarily unavailable");
            assertThat(e.getMessage()).isEqualTo("resource temporarily unavailable");
            assertThat("journal already owned: " + e.errnoText())
                    .isEqualTo("journal already owned: resource temporarily unavailable");

            // Re-taking the lock on the owning description is fine (flock converts in place).
            assertThatCode(() -> PosixIo.flock(first, PosixIo.LOCK_EX | PosixIo.LOCK_NB)).doesNotThrowAnyException();

            // Closing the owning descriptor releases the lock.
            PosixIo.close(first, lock.toString());
            firstOpen = false;
            assertThatCode(() -> PosixIo.flock(fd, PosixIo.LOCK_EX | PosixIo.LOCK_NB)).doesNotThrowAnyException();
        } finally {
            if (firstOpen) {
                PosixIo.closeQuietly(first);
            }
            if (second >= 0) {
                PosixIo.closeQuietly(second);
            }
        }
        // The lock file stays (Go never deletes it); its mode is 0600 under any sane umask.
        assertThat(lock).exists();
        assertThat(Files.getPosixFilePermissions(lock))
                .isEqualTo(EnumSet.of(PosixFilePermission.OWNER_READ, PosixFilePermission.OWNER_WRITE));
    }

    @Test
    void writeFullyFsyncCloseRoundTripOnTheCreatingDescriptor() throws Exception {
        Path temp = tmp.resolve(NioJournalDisk.TEMP_PREFIX + "roundtrip");
        byte[] data = new byte[(1 << 20) + 7];
        new Random(42).nextBytes(data);
        int fd = PosixIo.open(temp.toString(),
                PosixIo.O_RDWR | PosixIo.O_CREAT | PosixIo.O_EXCL | PosixIo.O_CLOEXEC, 0600);
        boolean open = true;
        try {
            assertThat(Files.getPosixFilePermissions(temp))
                    .isEqualTo(EnumSet.of(PosixFilePermission.OWNER_READ, PosixFilePermission.OWNER_WRITE));
            PosixIo.writeFully(fd, data, temp.toString());
            PosixIo.fsync(fd, temp.toString());
            PosixIo.close(fd, temp.toString());
            open = false;
        } finally {
            if (open) {
                PosixIo.closeQuietly(fd);
            }
        }
        assertThat(Files.readAllBytes(temp)).isEqualTo(data);
    }

    @Test
    void writeFullyOfNoBytesLeavesAnEmptyFile() throws Exception {
        Path temp = tmp.resolve("empty");
        int fd = PosixIo.open(temp.toString(),
                PosixIo.O_RDWR | PosixIo.O_CREAT | PosixIo.O_EXCL | PosixIo.O_CLOEXEC, 0600);
        try {
            PosixIo.writeFully(fd, new byte[0], temp.toString());
            PosixIo.fsync(fd, temp.toString());
        } finally {
            PosixIo.close(fd, temp.toString());
        }
        assertThat(Files.size(temp)).isZero();
    }

    @Test
    void directoryOpensReadOnlyAndFsyncs() throws Exception {
        int fd = PosixIo.open(tmp.toString(), PosixIo.O_RDONLY | PosixIo.O_CLOEXEC, 0);
        try {
            assertThatCode(() -> PosixIo.fsync(fd, tmp.toString())).doesNotThrowAnyException();
        } finally {
            PosixIo.close(fd, tmp.toString());
        }
    }

    @Test
    void badDescriptorErrnoIsCapturedPerCallWithGoText() {
        PosixIo.PosixException close = catchThrowableOfType(PosixIo.PosixException.class,
                () -> PosixIo.close(-1, "/x/journal"));
        assertThat(close).isNotNull();
        assertThat(close.errno()).isEqualTo(9);
        assertThat(close.getMessage()).isEqualTo("close /x/journal: bad file descriptor");

        PosixIo.PosixException sync = catchThrowableOfType(PosixIo.PosixException.class,
                () -> PosixIo.fsync(-1, "/x/journal"));
        assertThat(sync).isNotNull();
        assertThat(sync.errno()).isEqualTo(9);
        assertThat(sync.getMessage()).isEqualTo("sync /x/journal: bad file descriptor");

        PosixIo.PosixException write = catchThrowableOfType(PosixIo.PosixException.class,
                () -> PosixIo.writeFully(-1, new byte[] {1}, "/x/journal"));
        assertThat(write).isNotNull();
        assertThat(write.errno()).isEqualTo(9);
        assertThat(write.getMessage()).isEqualTo("write /x/journal: bad file descriptor");

        PosixIo.PosixException flock = catchThrowableOfType(PosixIo.PosixException.class,
                () -> PosixIo.flock(-1, PosixIo.LOCK_EX | PosixIo.LOCK_NB));
        assertThat(flock).isNotNull();
        assertThat(flock.errno()).isEqualTo(9);
        assertThat(flock.getMessage()).isEqualTo("bad file descriptor");

        // Each call reports its own errno, not a stale one from the previous failure.
        PosixIo.PosixException enoent = catchThrowableOfType(PosixIo.PosixException.class,
                () -> PosixIo.open(tmp.resolve("absent").toString(), PosixIo.O_RDONLY, 0));
        assertThat(enoent).isNotNull();
        assertThat(enoent.errno()).isEqualTo(2);
        PosixIo.PosixException ebadf = catchThrowableOfType(PosixIo.PosixException.class,
                () -> PosixIo.fsync(-1, "d"));
        assertThat(ebadf).isNotNull();
        assertThat(ebadf.errno()).isEqualTo(9);
    }

    @Test
    void closeQuietlySwallowsTheError() {
        assertThatCode(() -> PosixIo.closeQuietly(-1)).doesNotThrowAnyException();
    }

    @ParameterizedTest(name = "errno {0} = {1}")
    @CsvSource(delimiter = '|', value = {
        "1|operation not permitted",
        "2|no such file or directory",
        "4|interrupted system call",
        "5|input/output error",
        "9|bad file descriptor",
        "11|resource temporarily unavailable",
        "13|permission denied",
        "17|file exists",
        "20|not a directory",
        "21|is a directory",
        "22|invalid argument",
        "24|too many open files",
        "28|no space left on device",
        "30|read-only file system",
        "36|file name too long",
        "37|no locks available",
        "40|too many levels of symbolic links",
        "122|disk quota exceeded",
    })
    void listedErrnoTextIsGoSyscallErrnoError(int errno, String text) {
        assertThat(PosixIo.errnoText(errno)).isEqualTo(text);
        assertThat(new PosixIo.PosixException("x", errno).errnoText()).isEqualTo(text);
    }

    @ParameterizedTest(name = "errno {0}")
    @ValueSource(ints = {0, 134, 200, 4095, 9999})
    void unlistedErrnoTextIsErrnoN(int errno) {
        // Go prints "errno N" for these as well: 0 has an empty table entry, and 134 and up are past Linux's table.
        assertThat(PosixIo.errnoText(errno)).isEqualTo("errno " + errno);
    }

    /**
     * Review R1-PP-1: every errno text equals Go's {@code syscall.Errno.Error()} on linux/amd64, read from this host's
     * GOROOT ({@code src/syscall/zerrors_linux_amd64.go}). Go prints {@code errno N} where its table has no entry.
     */
    @Test
    void everyErrnoTextEqualsGosLinuxTable() throws Exception {
        GoTool.Result goroot = GoTool.run(java.time.Duration.ofMinutes(1), "go", "env", "GOROOT");
        assertThat(goroot.exit()).isZero();
        java.nio.file.Path zerrors = java.nio.file.Path.of(goroot.stdoutText().strip(),
                "src/syscall/zerrors_linux_amd64.go");
        String src = java.nio.file.Files.readString(zerrors);
        String block = src.substring(src.indexOf("var errors = [...]string{"));
        block = block.substring(0, block.indexOf("\n}"));
        java.util.Map<Integer, String> go = new java.util.HashMap<>();
        java.util.regex.Matcher m = java.util.regex.Pattern.compile("(?m)^\\s*(\\d+):\\s*\"([^\"]*)\",").matcher(block);
        while (m.find()) {
            go.put(Integer.parseInt(m.group(1)), m.group(2));
        }
        assertThat(go).as("entries parsed from " + zerrors).hasSize(130).containsEntry(27, "file too large");
        for (int errno = 0; errno <= 140; errno++) {
            String expected = go.getOrDefault(errno, "errno " + errno);
            assertThat(PosixIo.errnoText(errno)).as("errno %d", errno).isEqualTo(expected);
        }
    }

    /**
     * Review R2-ERRNO-NIO: java.nio reports a failed call by its strerror text; JournalCodec.errnoText turns every
     * such text back into Go's errno string, including the JDK's ELOOP suffix and the reason-less exception types.
     */
    @Test
    void javaNioErrorsGetGosErrnoText() {
        for (int errno = 1; errno <= 133; errno++) {
            String strerror = PosixIo.strerror(errno);
            assertThat(strerror).as("strerror(%d)", errno).isNotNull();
            assertThat(JournalCodec.errnoText(new java.nio.file.FileSystemException("f", null, strerror)))
                    .as("errno %d (%s)", errno, strerror).isEqualTo(PosixIo.errnoText(errno));
            assertThat(JournalCodec.errnoText(new java.io.IOException(strerror))).isEqualTo(PosixIo.errnoText(errno));
        }
        assertThat(JournalCodec.errnoText(new java.nio.file.FileSystemException("f", null,
                PosixIo.strerror(40) + " or unable to access attributes of symbolic link")))
                .isEqualTo("too many levels of symbolic links");
        assertThat(JournalCodec.errnoText(new java.nio.file.AccessDeniedException("f"))).isEqualTo("permission denied");
        assertThat(JournalCodec.errnoText(new java.nio.file.NoSuchFileException("f")))
                .isEqualTo("no such file or directory");
        assertThat(JournalCodec.errnoText(new java.nio.file.FileAlreadyExistsException("f"))).isEqualTo("file exists");
    }
}
