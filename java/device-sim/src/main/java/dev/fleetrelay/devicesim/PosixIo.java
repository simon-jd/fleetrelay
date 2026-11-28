package dev.fleetrelay.devicesim;

import java.lang.foreign.Arena;
import java.lang.foreign.FunctionDescriptor;
import java.lang.foreign.Linker;
import java.lang.foreign.MemoryLayout;
import java.lang.foreign.MemorySegment;
import java.lang.foreign.StructLayout;
import java.lang.foreign.SymbolLookup;
import java.lang.foreign.ValueLayout;
import java.lang.invoke.MethodHandle;
import java.lang.invoke.VarHandle;
import java.util.Map;

/**
 * {@code open(2)}, {@code flock(2)}, {@code write(2)}, {@code fsync(2)} and {@code close(2)} through
 * {@code java.lang.foreign}, so the journal lock is the same BSD lock Go's {@code syscall.Flock} takes and the temp file
 * is written, synced and closed on the one descriptor that created it.
 *
 * <p>{@code FileChannel.tryLock} is an fcntl (POSIX record) lock. On Linux an fcntl lock and a {@code flock} lock do not
 * exclude each other, so it is not used and there is no fallback to it. errno is read from each call's own captured
 * state ({@code Linker.Option.captureCallState("errno")}). The flag values are the x86-64 Linux ones and are not
 * portable: {@link #ensureAmd64()} refuses any other {@code os.arch} before the first downcall.
 */
final class PosixIo {

    static final int O_RDONLY = 0;
    static final int O_RDWR = 2;
    static final int O_CREAT = 64;
    static final int O_EXCL = 128;
    static final int O_CLOEXEC = 0x80000;
    static final int LOCK_EX = 2;
    static final int LOCK_NB = 4;

    static final int EINTR = 4;
    static final int EAGAIN = 11;
    static final int EEXIST = 17;

    /**
     * Go's {@code syscall.Errno.Error()} strings for linux/amd64, all 130 of them, copied from
     * {@code GOROOT/src/syscall/zerrors_linux_amd64.go} (go1.26.8). {@code PosixIoTest} compares this map with that
     * file. An errno outside it prints as {@code errno N}, as Go prints it.
     */
    private static final Map<Integer, String> ERRNO_TEXT = Map.ofEntries(
            Map.entry(1, "operation not permitted"),
            Map.entry(2, "no such file or directory"),
            Map.entry(3, "no such process"),
            Map.entry(4, "interrupted system call"),
            Map.entry(5, "input/output error"),
            Map.entry(6, "no such device or address"),
            Map.entry(7, "argument list too long"),
            Map.entry(8, "exec format error"),
            Map.entry(9, "bad file descriptor"),
            Map.entry(10, "no child processes"),
            Map.entry(11, "resource temporarily unavailable"),
            Map.entry(12, "cannot allocate memory"),
            Map.entry(13, "permission denied"),
            Map.entry(14, "bad address"),
            Map.entry(15, "block device required"),
            Map.entry(16, "device or resource busy"),
            Map.entry(17, "file exists"),
            Map.entry(18, "invalid cross-device link"),
            Map.entry(19, "no such device"),
            Map.entry(20, "not a directory"),
            Map.entry(21, "is a directory"),
            Map.entry(22, "invalid argument"),
            Map.entry(23, "too many open files in system"),
            Map.entry(24, "too many open files"),
            Map.entry(25, "inappropriate ioctl for device"),
            Map.entry(26, "text file busy"),
            Map.entry(27, "file too large"),
            Map.entry(28, "no space left on device"),
            Map.entry(29, "illegal seek"),
            Map.entry(30, "read-only file system"),
            Map.entry(31, "too many links"),
            Map.entry(32, "broken pipe"),
            Map.entry(33, "numerical argument out of domain"),
            Map.entry(34, "numerical result out of range"),
            Map.entry(35, "resource deadlock avoided"),
            Map.entry(36, "file name too long"),
            Map.entry(37, "no locks available"),
            Map.entry(38, "function not implemented"),
            Map.entry(39, "directory not empty"),
            Map.entry(40, "too many levels of symbolic links"),
            Map.entry(42, "no message of desired type"),
            Map.entry(43, "identifier removed"),
            Map.entry(44, "channel number out of range"),
            Map.entry(45, "level 2 not synchronized"),
            Map.entry(46, "level 3 halted"),
            Map.entry(47, "level 3 reset"),
            Map.entry(48, "link number out of range"),
            Map.entry(49, "protocol driver not attached"),
            Map.entry(50, "no CSI structure available"),
            Map.entry(51, "level 2 halted"),
            Map.entry(52, "invalid exchange"),
            Map.entry(53, "invalid request descriptor"),
            Map.entry(54, "exchange full"),
            Map.entry(55, "no anode"),
            Map.entry(56, "invalid request code"),
            Map.entry(57, "invalid slot"),
            Map.entry(59, "bad font file format"),
            Map.entry(60, "device not a stream"),
            Map.entry(61, "no data available"),
            Map.entry(62, "timer expired"),
            Map.entry(63, "out of streams resources"),
            Map.entry(64, "machine is not on the network"),
            Map.entry(65, "package not installed"),
            Map.entry(66, "object is remote"),
            Map.entry(67, "link has been severed"),
            Map.entry(68, "advertise error"),
            Map.entry(69, "srmount error"),
            Map.entry(70, "communication error on send"),
            Map.entry(71, "protocol error"),
            Map.entry(72, "multihop attempted"),
            Map.entry(73, "RFS specific error"),
            Map.entry(74, "bad message"),
            Map.entry(75, "value too large for defined data type"),
            Map.entry(76, "name not unique on network"),
            Map.entry(77, "file descriptor in bad state"),
            Map.entry(78, "remote address changed"),
            Map.entry(79, "can not access a needed shared library"),
            Map.entry(80, "accessing a corrupted shared library"),
            Map.entry(81, ".lib section in a.out corrupted"),
            Map.entry(82, "attempting to link in too many shared libraries"),
            Map.entry(83, "cannot exec a shared library directly"),
            Map.entry(84, "invalid or incomplete multibyte or wide character"),
            Map.entry(85, "interrupted system call should be restarted"),
            Map.entry(86, "streams pipe error"),
            Map.entry(87, "too many users"),
            Map.entry(88, "socket operation on non-socket"),
            Map.entry(89, "destination address required"),
            Map.entry(90, "message too long"),
            Map.entry(91, "protocol wrong type for socket"),
            Map.entry(92, "protocol not available"),
            Map.entry(93, "protocol not supported"),
            Map.entry(94, "socket type not supported"),
            Map.entry(95, "operation not supported"),
            Map.entry(96, "protocol family not supported"),
            Map.entry(97, "address family not supported by protocol"),
            Map.entry(98, "address already in use"),
            Map.entry(99, "cannot assign requested address"),
            Map.entry(100, "network is down"),
            Map.entry(101, "network is unreachable"),
            Map.entry(102, "network dropped connection on reset"),
            Map.entry(103, "software caused connection abort"),
            Map.entry(104, "connection reset by peer"),
            Map.entry(105, "no buffer space available"),
            Map.entry(106, "transport endpoint is already connected"),
            Map.entry(107, "transport endpoint is not connected"),
            Map.entry(108, "cannot send after transport endpoint shutdown"),
            Map.entry(109, "too many references: cannot splice"),
            Map.entry(110, "connection timed out"),
            Map.entry(111, "connection refused"),
            Map.entry(112, "host is down"),
            Map.entry(113, "no route to host"),
            Map.entry(114, "operation already in progress"),
            Map.entry(115, "operation now in progress"),
            Map.entry(116, "stale file handle"),
            Map.entry(117, "structure needs cleaning"),
            Map.entry(118, "not a XENIX named type file"),
            Map.entry(119, "no XENIX semaphores available"),
            Map.entry(120, "is a named type file"),
            Map.entry(121, "remote I/O error"),
            Map.entry(122, "disk quota exceeded"),
            Map.entry(123, "no medium found"),
            Map.entry(124, "wrong medium type"),
            Map.entry(125, "operation canceled"),
            Map.entry(126, "required key not available"),
            Map.entry(127, "key has expired"),
            Map.entry(128, "key has been revoked"),
            Map.entry(129, "key was rejected by service"),
            Map.entry(130, "owner died"),
            Map.entry(131, "state not recoverable"),
            Map.entry(132, "operation not possible due to RF-kill"));

    private PosixIo() {}

    /** A failed call. {@link #getMessage()} is Go's text for the same failure. */
    static final class PosixException extends java.io.IOException {
        private final int errno;

        PosixException(String message, int errno) {
            super(message);
            this.errno = errno;
        }

        int errno() {
            return errno;
        }

        /** {@code syscall.Errno.Error()} alone, without the operation and path. */
        String errnoText() {
            return PosixIo.errnoText(errno);
        }
    }

    /** Linux {@code syscall.Errno.Error()}; an unlisted errno is {@code errno N}, as Go prints it. */
    static String errnoText(int errno) {
        String text = ERRNO_TEXT.get(errno);
        return text != null ? text : "errno " + errno;
    }

    /**
     * The errno whose libc {@code strerror} text is {@code text}, or -1. java.nio reports a failed system call by that
     * text only, so this is how its errors get Go's errno strings. The map is built once from {@code strerror(1..133)}
     * in this process, so it uses the same locale as the JDK's own messages.
     */
    static int errnoForStrerror(String text) {
        Integer errno = Strerror.BY_TEXT.get(text);
        return errno != null ? errno : -1;
    }

    /** libc {@code strerror(errno)}, or {@code null} off linux/amd64. */
    static String strerror(int errno) {
        return Strerror.text(errno);
    }

    private static final class Strerror {
        static final Map<String, Integer> BY_TEXT = build();

        private static Map<String, Integer> build() {
            java.util.HashMap<String, Integer> byText = new java.util.HashMap<>();
            for (int errno = 1; errno <= 133; errno++) {
                String text = text(errno);
                if (text != null) {
                    byText.putIfAbsent(text, errno);
                }
            }
            return Map.copyOf(byText);
        }

        static String text(int errno) {
            try {
                ensureAmd64();
                MemorySegment p = (MemorySegment) Native.STRERROR.invokeExact(errno);
                return p.reinterpret(4096).getString(0);
            } catch (Throwable t) {
                return null;
            }
        }
    }

    /**
     * Refuses to run on anything but x86-64 Linux. The open flags above are that ABI's values; another architecture
     * would need its own set, and guessing them is how a lock silently stops excluding anyone.
     */
    static void ensureAmd64() throws PosixException {
        String arch = System.getProperty("os.arch", "");
        String os = System.getProperty("os.name", "");
        if (!"amd64".equals(arch) || !"Linux".equals(os)) {
            throw new PosixException("unsupported platform " + os + "/" + arch + ": the journal needs linux/amd64", 0);
        }
    }

    /** {@code open(path, flags, mode)}; returns the descriptor. The error text is Go's {@code open <path>: <errno>}. */
    static int open(String path, int flags, int mode) throws PosixException {
        ensureAmd64();
        try (Arena arena = Arena.ofConfined()) {
            MemorySegment capture = arena.allocate(Native.CAPTURE);
            MemorySegment cPath = arena.allocateFrom(path);
            int fd = (int) Native.OPEN.invokeExact(capture, cPath, flags, mode);
            if (fd < 0) {
                int errno = errno(capture);
                throw new PosixException("open " + path + ": " + errnoText(errno), errno);
            }
            return fd;
        } catch (PosixException e) {
            throw e;
        } catch (Throwable t) {
            throw rethrow(t);
        }
    }

    /** {@code flock(fd, operation)}. The message is the bare errno text, which Go wraps as {@code journal already owned}. */
    static void flock(int fd, int operation) throws PosixException {
        ensureAmd64();
        try (Arena arena = Arena.ofConfined()) {
            MemorySegment capture = arena.allocate(Native.CAPTURE);
            int r = (int) Native.FLOCK.invokeExact(capture, fd, operation);
            if (r != 0) {
                int errno = errno(capture);
                throw new PosixException(errnoText(errno), errno);
            }
        } catch (PosixException e) {
            throw e;
        } catch (Throwable t) {
            throw rethrow(t);
        }
    }

    /** Writes every byte of {@code data} to {@code fd}, retrying short writes. {@code EINTR} is not retried. */
    static void writeFully(int fd, byte[] data, String name) throws PosixException {
        ensureAmd64();
        try (Arena arena = Arena.ofConfined()) {
            MemorySegment capture = arena.allocate(Native.CAPTURE);
            MemorySegment buf = arena.allocate(Math.max(1, data.length));
            MemorySegment.copy(data, 0, buf, ValueLayout.JAVA_BYTE, 0, data.length);
            long off = 0;
            while (off < data.length) {
                long n = (long) Native.WRITE.invokeExact(capture, fd, buf.asSlice(off), (long) data.length - off);
                if (n < 0) {
                    int errno = errno(capture);
                    throw new PosixException("write " + name + ": " + errnoText(errno), errno);
                }
                if (n == 0) {
                    throw new PosixException("write " + name + ": short write", 0);
                }
                off += n;
            }
        } catch (PosixException e) {
            throw e;
        } catch (Throwable t) {
            throw rethrow(t);
        }
    }

    /** {@code fsync(fd)}; Go's {@code (*os.File).Sync} is {@code fsync}, not {@code fdatasync}. */
    static void fsync(int fd, String name) throws PosixException {
        ensureAmd64();
        try (Arena arena = Arena.ofConfined()) {
            MemorySegment capture = arena.allocate(Native.CAPTURE);
            int r = (int) Native.FSYNC.invokeExact(capture, fd);
            if (r != 0) {
                int errno = errno(capture);
                throw new PosixException("sync " + name + ": " + errnoText(errno), errno);
            }
        } catch (PosixException e) {
            throw e;
        } catch (Throwable t) {
            throw rethrow(t);
        }
    }

    /** {@code close(fd)}. Linux releases the descriptor even when close reports an error, so it is never retried. */
    static void close(int fd, String name) throws PosixException {
        ensureAmd64();
        try (Arena arena = Arena.ofConfined()) {
            MemorySegment capture = arena.allocate(Native.CAPTURE);
            int r = (int) Native.CLOSE.invokeExact(capture, fd);
            if (r != 0) {
                int errno = errno(capture);
                throw new PosixException("close " + name + ": " + errnoText(errno), errno);
            }
        } catch (PosixException e) {
            throw e;
        } catch (Throwable t) {
            throw rethrow(t);
        }
    }

    static void closeQuietly(int fd) {
        try {
            close(fd, "");
        } catch (PosixException ignored) {
            // Same as a deferred Close whose error Go discards.
        }
    }

    private static int errno(MemorySegment capture) {
        return (int) Native.ERRNO.get(capture, 0L);
    }

    private static RuntimeException rethrow(Throwable t) {
        if (t instanceof RuntimeException r) {
            throw r;
        }
        if (t instanceof Error e) {
            throw e;
        }
        throw new IllegalStateException(t);
    }

    /** Bound on first use, after {@link #ensureAmd64()} has passed. A missing symbol fails class initialisation. */
    private static final class Native {
        static final StructLayout CAPTURE = Linker.Option.captureStateLayout();
        static final VarHandle ERRNO = CAPTURE.varHandle(MemoryLayout.PathElement.groupElement("errno"));
        static final MethodHandle OPEN;
        static final MethodHandle FLOCK;
        static final MethodHandle WRITE;
        static final MethodHandle FSYNC;
        static final MethodHandle CLOSE;
        static final MethodHandle STRERROR;

        static {
            Linker linker = Linker.nativeLinker();
            SymbolLookup libc = linker.defaultLookup();
            Linker.Option errno = Linker.Option.captureCallState("errno");
            OPEN = linker.downcallHandle(find(libc, "open"),
                    FunctionDescriptor.of(ValueLayout.JAVA_INT, ValueLayout.ADDRESS, ValueLayout.JAVA_INT,
                            ValueLayout.JAVA_INT),
                    Linker.Option.firstVariadicArg(2), errno);
            FLOCK = linker.downcallHandle(find(libc, "flock"),
                    FunctionDescriptor.of(ValueLayout.JAVA_INT, ValueLayout.JAVA_INT, ValueLayout.JAVA_INT), errno);
            WRITE = linker.downcallHandle(find(libc, "write"),
                    FunctionDescriptor.of(ValueLayout.JAVA_LONG, ValueLayout.JAVA_INT, ValueLayout.ADDRESS,
                            ValueLayout.JAVA_LONG), errno);
            FSYNC = linker.downcallHandle(find(libc, "fsync"),
                    FunctionDescriptor.of(ValueLayout.JAVA_INT, ValueLayout.JAVA_INT), errno);
            CLOSE = linker.downcallHandle(find(libc, "close"),
                    FunctionDescriptor.of(ValueLayout.JAVA_INT, ValueLayout.JAVA_INT), errno);
            STRERROR = linker.downcallHandle(find(libc, "strerror"),
                    FunctionDescriptor.of(ValueLayout.ADDRESS, ValueLayout.JAVA_INT));
        }

        private static MemorySegment find(SymbolLookup lookup, String name) {
            return lookup.find(name).orElseThrow(() -> new UnsatisfiedLinkError("libc symbol not found: " + name));
        }
    }
}
