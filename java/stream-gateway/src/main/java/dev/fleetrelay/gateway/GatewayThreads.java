package dev.fleetrelay.gateway;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Objects;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.Semaphore;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Supplier;

/**
 * The gateway's thread model ({@code fleetrelay.threads}) and, in platform mode, its bounded platform pools.
 *
 * <p>Default ({@link ThreadModel#VIRTUAL}, also when the property is unset): this object holds only the mode; every
 * site keeps its virtual-thread expression and nothing here creates a thread, reads a file or builds a pool.
 *
 * <p>Platform ({@link ThreadModel#PLATFORM}): one permit budget {@code A} for session threads (one platform thread per
 * Connect stream and per console writer), a fixed gRPC callback pool of {@code C} threads, one shared heartbeat
 * scheduler, one shared console watch tick scheduler and a fixed pool of watch GET threads. The sizes come from the
 * container's {@code pids.max} ({@link #budgetFrom}): fixed part {@value #FIXED_TASKS} tasks,
 * {@code F = pids.max - FIXED_TASKS}, {@code C = max(16, ceil(F / 17))}, {@code A = F - C}; at the lab's limit of 128
 * that is {@code C = 16}, {@code A = 30}. A budget below the lab's need ({@code A < 9}) refuses to start. Every
 * platform thread is a daemon; the fixed pools start all their threads at construction, so a budget that does not
 * fit fails at startup, not under load. {@link #destroy()} shuts the platform-only pools down with
 * {@code shutdown()}: nothing is interrupted and nothing is awaited.
 *
 * <p>One instance per gateway context (a Spring bean), never static, so several contexts in one JVM each get their
 * own budget, as separate containers would.
 */
public final class GatewayThreads {

    /** The JVM system property that selects the thread model. */
    public static final String PROPERTY = "fleetrelay.threads";

    /** The lab's pids_limit, used whenever the container's own limit cannot be read (see {@link #budgetFrom}). */
    public static final long LAB_PIDS = 128;

    /** Baseline 40 + Tomcat 24 + heartbeat 1 + watch tick 1 + watch GETs 8 + margin 8. */
    public static final int FIXED_TASKS = 82;

    /** F when the container has no pids limit ({@code pids.max} is {@code max}), so the mode stays bounded. */
    public static final int UNLIMITED_F = 1_024;

    /** The smallest gRPC callback pool (more than the lab's 5 streams; C never goes below it). */
    public static final int MIN_CALLBACK_THREADS = 16;

    /** One callback thread per 16 session permits above the floor: C = max(16, ceil(F / 17)). */
    public static final int CALLBACK_DIVISOR = 17;

    /** The lab's need for session threads: 5 Connect streams and 4 console writers. */
    public static final int MIN_SESSION_PERMITS = 9;

    /** Platform-mode Tomcat pool: 20 held probes + 3 console + 1 health check. */
    public static final int TOMCAT_THREADS = 24;

    /** Platform-mode console watch GET pool. */
    public static final int WATCH_GET_THREADS = 8;

    private static final Supplier<ThreadModel> SYSTEM = new Reader(() -> System.getProperty(PROPERTY));

    private final ThreadModel mode;
    private final Budget budget;
    private final Semaphore permits;
    private final ScheduledThreadPoolExecutor heartbeat;
    private final ScheduledThreadPoolExecutor watchTick;
    private final ThreadPoolExecutor watchGets;

    /** C (gRPC callback threads) and A (session permits) of the platform mode. */
    public record Budget(int callbackThreads, int sessionPermits) {

        /** The budget for a container whose {@code pids.max} is {@code pidsMax}. */
        public static Budget forPids(long pidsMax) {
            return forF(pidsMax - FIXED_TASKS);
        }

        /** The budget for a container without a pids limit. */
        public static Budget unlimited() {
            return forF(UNLIMITED_F);
        }

        static Budget forF(long f) {
            long c = Math.max(MIN_CALLBACK_THREADS, ceilDiv(f, CALLBACK_DIVISOR));
            long a = f - c;
            return new Budget((int) Math.min(Integer.MAX_VALUE, c), (int) Math.max(Integer.MIN_VALUE,
                    Math.min(Integer.MAX_VALUE, a)));
        }

        private static long ceilDiv(long x, long y) {
            return x <= 0 ? 0 : (x + y - 1) / y;
        }
    }

    /** The budget at the lab's limit: C = 16, A = 30. */
    public static final Budget LAB_BUDGET = Budget.forPids(LAB_PIDS);

    /**
     * Builds the thread model for {@code mode}. In platform mode {@code budget} sizes the pools, which are created and
     * prestarted here; in the default mode {@code budget} is ignored and nothing is created.
     *
     * @throws IllegalStateException in platform mode when the budget's session permits are below the lab's need
     */
    public GatewayThreads(ThreadModel mode, Budget budget) {
        this.mode = Objects.requireNonNull(mode);
        if (mode.isVirtual()) {
            this.budget = null;
            this.permits = null;
            this.heartbeat = null;
            this.watchTick = null;
            this.watchGets = null;
            return;
        }
        Objects.requireNonNull(budget);
        if (budget.sessionPermits() < MIN_SESSION_PERMITS) {
            throw new IllegalStateException("fleetrelay.threads=platform: " + budget.sessionPermits()
                    + " session threads fit the pids limit, the lab needs " + MIN_SESSION_PERMITS);
        }
        this.budget = budget;
        this.permits = new Semaphore(budget.sessionPermits());
        this.heartbeat = scheduler("connect-heartbeat");
        this.watchTick = scheduler("ws-watch-tick");
        this.watchGets = fixedPool(WATCH_GET_THREADS, platformFactory("ws-watch-get-"));
    }

    /** The JVM's gateway thread model: the mode from {@link #mode()} and, in platform mode, the container's budget. */
    public static GatewayThreads forJvm() {
        ThreadModel mode = mode();
        if (mode.isVirtual()) {
            return new GatewayThreads(mode, null);
        }
        return new GatewayThreads(mode, budgetFrom(Path.of("/proc/self/cgroup"), Path.of("/sys/fs/cgroup")));
    }

    /** The JVM's thread model: parsed once from {@code fleetrelay.threads}, then cached. */
    public static ThreadModel mode() {
        return SYSTEM.get();
    }

    /**
     * Parses one property value: {@code null} and {@code virtual} are {@link ThreadModel#VIRTUAL}, {@code platform}
     * is {@link ThreadModel#PLATFORM}, anything else is an {@link IllegalStateException}.
     */
    public static ThreadModel parse(String value) {
        if (value == null || value.equals("virtual")) {
            return ThreadModel.VIRTUAL;
        }
        if (value.equals("platform")) {
            return ThreadModel.PLATFORM;
        }
        throw new IllegalStateException("fleetrelay.threads must be virtual or platform, got \"" + value + "\"");
    }

    /**
     * The platform budget from the cgroup files. The container's own {@code pids.max} under {@code cgroupRoot} is used
     * only when {@code procSelfCgroup} is exactly {@code 0::/} (the process is at the root of its own cgroup
     * namespace, as in a container with a private cgroup namespace): a number is used as is, {@code max} gives
     * {@link Budget#unlimited()}, anything unparsable counts as {@value #LAB_PIDS}. In every other case (a host process,
     * cgroup v1, a missing or unreadable file) the limit is {@value #LAB_PIDS}, the lab's.
     */
    public static Budget budgetFrom(Path procSelfCgroup, Path cgroupRoot) {
        List<String> lines;
        try {
            lines = Files.readAllLines(procSelfCgroup, StandardCharsets.UTF_8);
        } catch (IOException | RuntimeException e) {
            return LAB_BUDGET;
        }
        if (lines.size() != 1 || !lines.get(0).equals("0::/")) {
            return LAB_BUDGET;
        }
        String raw;
        try {
            raw = Files.readString(cgroupRoot.resolve("pids.max"), StandardCharsets.UTF_8).trim();
        } catch (IOException | RuntimeException e) {
            return LAB_BUDGET;
        }
        if (raw.equals("max")) {
            return Budget.unlimited();
        }
        try {
            long value = Long.parseLong(raw);
            return value > 0 ? Budget.forPids(value) : LAB_BUDGET;
        } catch (NumberFormatException e) {
            return LAB_BUDGET;
        }
    }

    public ThreadModel model() {
        return mode;
    }

    /** The platform budget; {@code null} in the default mode. */
    public Budget budget() {
        return budget;
    }

    /**
     * The gRPC server executor (bean {@code grpcVirtualThreadExecutor}). Default: exactly the thread-per-task virtual
     * executor named {@code grpc-vt-N}. Platform: a fixed pool of C prestarted daemon threads named
     * {@code grpc-pt-N} with an unbounded queue; {@code close()} shuts it down and waits, as the virtual executor's.
     */
    public ExecutorService newGrpcExecutor() {
        if (mode.isVirtual()) {
            return Executors.newThreadPerTaskExecutor(Thread.ofVirtual().name("grpc-vt-", 0).factory());
        }
        return fixedPool(budget.callbackThreads(), platformFactory("grpc-pt-"));
    }

    /** Platform mode only: the Tomcat request pool, {@value #TOMCAT_THREADS} prestarted daemon threads {@code http-pt-N}. */
    public ThreadPoolExecutor newTomcatPool() {
        requirePlatform();
        return fixedPool(TOMCAT_THREADS, platformFactory("http-pt-"));
    }

    /**
     * An unstarted session thread (a Connect stream's loop or a console writer). Default: exactly
     * {@code Thread.ofVirtual().name(name).unstarted(body)}. Platform: takes one permit of the budget A, or throws
     * {@link ThreadLimitException} when none is left; the permit is released exactly once, when the body ends or when
     * {@link SessionThread#start()} fails.
     */
    public SessionThread sessionThread(String name, Runnable body) {
        if (mode.isVirtual()) {
            return new SessionThread(Thread.ofVirtual().name(name).unstarted(body), null);
        }
        if (!permits.tryAcquire()) {
            throw new ThreadLimitException("session thread limit reached");
        }
        AtomicBoolean released = new AtomicBoolean();
        Runnable release = () -> {
            if (released.compareAndSet(false, true)) {
                permits.release();
            }
        };
        Thread thread;
        try {
            thread = Thread.ofPlatform().daemon().name(name).unstarted(() -> {
                try {
                    body.run();
                } finally {
                    release.run();
                }
            });
        } catch (Throwable failure) {
            release.run();
            throw new ThreadLimitException("session thread could not be created", failure);
        }
        return new SessionThread(thread, release);
    }

    /** Session permits left (platform mode); {@code -1} in the default mode. */
    public int availableSessionPermits() {
        return permits == null ? -1 : permits.availablePermits();
    }

    /** Platform mode only: the heartbeat scheduler shared by every Connect stream ({@code connect-heartbeat}). */
    public ScheduledExecutorService heartbeat() {
        requirePlatform();
        return heartbeat;
    }

    /** Platform mode only: the tick scheduler shared by every console watcher ({@code ws-watch-tick}). */
    public ScheduledExecutorService watchTick() {
        requirePlatform();
        return watchTick;
    }

    /** Platform mode only: the pool that runs console watchers' GETs ({@code ws-watch-get-N}). */
    public ExecutorService watchGets() {
        requirePlatform();
        return watchGets;
    }

    /**
     * Bean destroy method. Platform mode: {@code shutdown()} on the heartbeat scheduler, the watch tick scheduler and
     * the watch GET pool (pending ticks and steps are dropped, running GETs complete, nothing is interrupted, nothing
     * is awaited). Default mode: nothing.
     */
    public void destroy() {
        if (mode.isVirtual()) {
            return;
        }
        heartbeat.shutdown();
        watchTick.shutdown();
        watchGets.shutdown();
    }

    private void requirePlatform() {
        if (mode.isVirtual()) {
            throw new IllegalStateException("platform thread pools exist only with fleetrelay.threads=platform");
        }
    }

    private static ThreadFactory platformFactory(String prefix) {
        return Thread.ofPlatform().daemon().name(prefix, 0).factory();
    }

    private static ThreadPoolExecutor fixedPool(int size, ThreadFactory factory) {
        ThreadPoolExecutor pool = new ThreadPoolExecutor(size, size, 0L, TimeUnit.MILLISECONDS,
                new LinkedBlockingQueue<>(), factory);
        pool.prestartAllCoreThreads();
        return pool;
    }

    private static ScheduledThreadPoolExecutor scheduler(String name) {
        ScheduledThreadPoolExecutor scheduler = new ScheduledThreadPoolExecutor(1,
                Thread.ofPlatform().daemon().name(name).factory());
        scheduler.setExecuteExistingDelayedTasksAfterShutdownPolicy(false);
        scheduler.setContinueExistingPeriodicTasksAfterShutdownPolicy(false);
        scheduler.setRemoveOnCancelPolicy(true);
        scheduler.prestartAllCoreThreads();
        return scheduler;
    }

    /** An unstarted session thread and, in platform mode, the release of its permit. */
    public static final class SessionThread {
        private final Thread thread;
        private final Runnable release;

        SessionThread(Thread thread, Runnable release) {
            this.thread = thread;
            this.release = release;
        }

        public Thread thread() {
            return thread;
        }

        /**
         * Starts the thread. Default mode: {@code thread.start()} as before. Platform mode: when the start fails
         * (including {@code OutOfMemoryError: unable to create native thread}) the permit is released and a
         * {@link ThreadLimitException} is thrown.
         */
        public void start() {
            if (release == null) {
                thread.start();
                return;
            }
            try {
                thread.start();
            } catch (Throwable failure) {
                release.run();
                throw new ThreadLimitException("session thread could not be started", failure);
            }
        }
    }

    /** Parses its source on the first successful call and caches the result; an invalid value is never cached. */
    static final class Reader implements Supplier<ThreadModel> {
        private final Supplier<String> source;
        private volatile ThreadModel cached;

        Reader(Supplier<String> source) {
            this.source = Objects.requireNonNull(source);
        }

        @Override
        public ThreadModel get() {
            ThreadModel model = cached;
            if (model == null) {
                synchronized (this) {
                    model = cached;
                    if (model == null) {
                        model = parse(source.get());
                        cached = model;
                    }
                }
            }
            return model;
        }
    }
}
