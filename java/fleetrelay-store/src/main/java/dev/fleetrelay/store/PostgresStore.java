package dev.fleetrelay.store;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import com.zaxxer.hikari.pool.HikariPool;
import dev.fleetrelay.core.ControlException;
import dev.fleetrelay.core.ErrorKind;
import dev.fleetrelay.core.Store;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.json.GoTime;
import dev.fleetrelay.core.model.Ack;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandAttempt;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.core.model.CreateCommandRequest;
import dev.fleetrelay.core.model.CreateResult;
import dev.fleetrelay.core.model.DeadlineResolution;
import dev.fleetrelay.core.model.Delivery;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.core.model.PrepareResult;
import dev.fleetrelay.core.model.StateResult;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.core.model.DispatchReceipt;
import dev.fleetrelay.core.model.Lease;
import dev.fleetrelay.core.model.OutboxItem;
import dev.fleetrelay.core.model.RetryCandidate;
import java.net.Socket;
import java.sql.Connection;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.time.Duration;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Optional;
import java.util.Properties;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionException;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.function.Function;
import java.util.function.Supplier;
import javax.sql.DataSource;
import org.springframework.dao.DataAccessException;
import org.springframework.dao.DataAccessResourceFailureException;
import org.springframework.jdbc.core.RowCallbackHandler;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.TransactionException;
import org.springframework.transaction.TransactionStatus;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * {@code postgres.Store} ({@code internal/control/postgres/store.go} and {@code outbox.go}) on Spring
 * {@link JdbcClient} and HikariCP. Every statement is the Go SQL text, bound through {@link PgSql}.
 *
 * <p>Semantics kept from Go/pgx:
 *
 * <ul>
 *   <li>Transactions: {@code createAttempt} is SERIALIZABLE; every other transaction uses the server default
 *       isolation (READ COMMITTED), exactly like pgx {@code Begin}. Each Go transaction is a new one
 *       ({@code REQUIRES_NEW}); an early return without {@code Commit} rolls back. A failed commit rolls back, and a
 *       failed rollback closes the physical connection so a later autocommit restore cannot commit the work.
 *   <li>Errors: domain sentinels are {@link ControlException}; {@code mapFK} maps no rows to NOT_FOUND and anything
 *       else to {@link StoreException} ({@code "postgres: ..."}); unique violations (23505) are not mapped; where Go
 *       returns {@code pgx.ErrNoRows} raw this throws {@link NoRowsException}; other database errors propagate as
 *       Spring {@link DataAccessException}s (HTTP 500 like Go's unmapped pgx errors).
 *   <li>Cancellation: a Go cancelled context is an interrupted thread ({@link OperationCancelledException}).
 *   <li>Bounds (Go's context deadline on the connection): every public call runs under {@link StoreDeadline}, which
 *       closes the connection's TCP socket and aborts it when the call bound passes; see {@link PgBounds}.
 *   <li>Timestamps are bound truncated to microseconds (pgx); returned values carry the caller's {@code now}
 *       untruncated, as the Go structs do.
 * </ul>
 */
public final class PostgresStore implements Store, AutoCloseable {

    static final String COLS = "command_id,idempotency_key,operator_id,device_id,device_sequence,lease_id,lease_epoch,"
            + "command_type,payload,delivery_policy,expires_at,status,result_detail,created_at,updated_at";
    static final String RETRY_COLS = "c.command_id,c.idempotency_key,c.operator_id,c.device_id,c.device_sequence,"
            + "c.lease_id,c.lease_epoch,c.command_type,c.payload,c.delivery_policy,c.expires_at,c.status,"
            + "c.result_detail,c.created_at,c.updated_at";

    static final String COMMAND_CREATED_CHANNEL = "fleetrelay_command_created";

    private static final String LOCK_DEVICE = "SELECT pg_advisory_xact_lock(hashtext($1))";

    /** How long {@link #close} waits for the sockets of calls it expires to close. */
    private static final Duration CLOSE_EXPIRE_WAIT = Duration.ofSeconds(2);

    /** Runs after the pool exists and before {@link #ping}. Tests use it to fail open with an {@link Error}. */
    static volatile Runnable beforePing;

    /**
     * Closes one pool on a private virtual thread. Created before Hikari's constructor. The first {@link #close}
     * installs one future; every caller joins that future outside this monitor and keeps its interrupt flag.
     * {@code fleetrelay.store.inline-close=true} runs the cleanup on the caller instead (the inline-close control).
     */
    static final class PoolShutdown {
        final PgPhysicalDataSource physical;
        HikariDataSource pool;
        StoreDeadline deadline;
        /** Runs on the close thread, before the pool closes. Tests use it to fail cleanup. */
        static volatile Runnable onRelease;
        private CompletableFuture<Void> completion;

        PoolShutdown(PgPhysicalDataSource physical, HikariDataSource pool) {
            this.physical = physical;
            this.pool = pool;
        }

        void close() {
            boolean runHere = false;
            CompletableFuture<Void> done;
            synchronized (this) {
                if (completion == null) {
                    completion = new CompletableFuture<>();
                    runHere = Boolean.getBoolean("fleetrelay.store.inline-close");
                    if (!runHere) {
                        completion = CompletableFuture.runAsync(this::release,
                                job -> Thread.ofVirtual().name("fleetrelay-pg-close").start(job));
                    }
                }
                done = completion;
            }
            if (runHere) {
                try {
                    release();
                    done.complete(null);
                } catch (Throwable failure) {
                    done.completeExceptionally(failure);
                }
            }
            joinPreservingInterrupt(done);
        }

        private void release() {
            if (physical != null) {
                physical.stopLogins();
            }
            try {
                if (onRelease != null) {
                    onRelease.run();
                }
                if (deadline != null) {
                    deadline.fireAll(CLOSE_EXPIRE_WAIT);
                }
            } finally {
                try {
                    if (pool != null) {
                        pool.close();
                    }
                } finally {
                    if (deadline != null) {
                        deadline.close();
                    }
                }
            }
        }

        /**
         * Waits until {@code done} finishes. {@link CompletableFuture#join} clears the interrupt flag while it
         * spins, so this polls and restores the flag, including an interrupt that arrives during the wait.
         */
        private static void joinPreservingInterrupt(CompletableFuture<Void> done) {
            boolean interrupted = Thread.interrupted();
            try {
                while (!done.isDone()) {
                    try {
                        done.get(50, TimeUnit.MILLISECONDS);
                    } catch (TimeoutException waiting) {
                        if (Thread.interrupted()) {
                            interrupted = true;
                        }
                    } catch (InterruptedException waiting) {
                        interrupted = true;
                    } catch (ExecutionException finished) {
                        throw unwrap(finished.getCause());
                    }
                }
                try {
                    done.join();
                } catch (CompletionException finished) {
                    throw unwrap(finished.getCause());
                }
            } finally {
                if (interrupted) {
                    Thread.currentThread().interrupt();
                }
            }
        }

        private static RuntimeException unwrap(Throwable cause) {
            if (cause instanceof RuntimeException runtime) {
                return runtime;
            }
            if (cause instanceof Error error) {
                throw error;
            }
            return new IllegalStateException(cause);
        }
    }

    /**
     * The pool {@link #open} builds: a borrow that finds no idle connection while a creator sleeps in Hikari's
     * backoff after a failed dial first wakes that creator ({@link PgPhysicalDataSource#wakeCreators}), so once
     * PostgreSQL is back the next dial starts now, as pgxpool dials for each acquire, instead of after the rest of a
     * backoff of up to 5 s. The woken creator's task ends; Hikari queued that task for a borrow already waiting, so
     * one creator is queued in its place ({@link HikariPool#addBagItem}, whose executor runs one creator at a time
     * and discards beyond the pool size) and every waiting borrow still gets its own dial. No timeout, bound or pool
     * setting changes.
     */
    static final class WakingPool extends HikariDataSource {
        private final PgPhysicalDataSource physical;

        WakingPool(HikariConfig cfg, PgPhysicalDataSource physical) {
            super(cfg);
            this.physical = physical;
        }

        @Override
        public Connection getConnection() throws SQLException {
            wake();
            Connection connection = super.getConnection();
            // ConcurrentBag can notify creators out of order with an earlier waiter count.
            // Recheck demand after a successful handoff so an underfilled pool cannot strand
            // the last waiter. Hikari compares demand with its queue and rechecks before dialing.
            if (getHikariPoolMXBean() instanceof HikariPool pool) {
                int waiting = pool.getThreadsAwaitingConnection();
                if (waiting > 0 && pool.getTotalConnections() < getMaximumPoolSize() && !isClosed()) {
                    pool.addBagItem(waiting);
                }
            }
            return connection;
        }

        private void wake() {
            if (physical.creatorBackingOff()) {
                var pool = getHikariPoolMXBean();
                if (pool == null || pool.getIdleConnections() == 0) {
                    int ended = physical.wakeCreators();
                    if (pool instanceof HikariPool hikari) {
                        for (int i = 0; i < ended; i++) {
                            // waiting > queue size always holds, so this queues exactly one creator
                            hikari.addBagItem(Integer.MAX_VALUE);
                        }
                    }
                }
            }
        }
    }

    private final PoolShutdown shutdown;
    private final DataSource dataSource;
    private final HikariDataSource owned;
    private final PgUrl url;
    private final PgBounds bounds;
    private final StoreDeadline deadline;
    private final JdbcClient jdbc;
    private final TransactionTemplate readCommitted;
    private final TransactionTemplate serializable;
    private final boolean notifyOnCreate = Boolean.getBoolean("fleetrelay.store.notify-on-create");

    /**
     * Wrap an existing data source (which must set {@code stringtype=unspecified}); not closed by {@link #close}. No
     * store bounds (test fixtures).
     */
    PostgresStore(DataSource dataSource) {
        this(dataSource, null, null);
    }

    /** A store over {@code dataSource} without a watchdog (test fixtures that trace or fail statements). */
    PostgresStore(DataSource dataSource, HikariDataSource owned, PgUrl url) {
        this(dataSource, owned, url, null, new PoolShutdown(null, owned));
    }

    private PostgresStore(DataSource pool, HikariDataSource owned, PgUrl url, PgBounds bounds,
            PoolShutdown shutdown) {
        this.shutdown = shutdown;
        StoreDeadline deadline = shutdown.deadline;
        DataSource dataSource = deadline == null ? pool : new BoundedDataSource(pool, deadline);
        this.dataSource = pool;
        this.owned = owned;
        this.url = url;
        this.bounds = bounds;
        this.deadline = deadline;
        this.jdbc = JdbcClient.create(dataSource);
        StoreTransactionManager tm = new StoreTransactionManager(dataSource, owned);
        this.readCommitted = new TransactionTemplate(tm);
        this.readCommitted.setPropagationBehavior(TransactionDefinition.PROPAGATION_REQUIRES_NEW);
        this.serializable = new TransactionTemplate(tm);
        this.serializable.setPropagationBehavior(TransactionDefinition.PROPAGATION_REQUIRES_NEW);
        this.serializable.setIsolationLevel(TransactionDefinition.ISOLATION_SERIALIZABLE);
    }

    /**
     * {@code postgres.Open}: create the pool, ping, close the pool if the ping fails. The bounds are
     * {@link PgBounds#fromSystemProperties()}, which is {@link PgBounds#DEFAULT} unless a test sets them.
     */
    public static PostgresStore open(String databaseUrl) {
        return open(databaseUrl, PgBounds.fromSystemProperties());
    }

    /** {@code postgres.Open} with explicit bounds. */
    public static PostgresStore open(String databaseUrl, PgBounds bounds) {
        return open(databaseUrl, bounds, StoreDeadline.Mode.CLOSE_THEN_ABORT);
    }

    /**
     * Pooled connections come from {@link PgPhysicalDataSource} with the bounded driver properties; Hikari's
     * validation and connection timeouts fit inside the call bound ({@link PgBounds#validation()},
     * {@link PgBounds#connectionTimeout()}); every public call runs under the {@link StoreDeadline} watchdog when the
     * call bound is on.
     */
    static PostgresStore open(String databaseUrl, PgBounds bounds, StoreDeadline.Mode mode) {
        OperationCancelledException.check();
        PgUrl url = PgUrl.parse(databaseUrl);
        Properties driverProps = bounds.poolProperties(url);
        int loginSeconds = (int) PgBounds.ceilSeconds(bounds.effectiveLogin(url.properties()));
        PgPhysicalDataSource physical = new PgPhysicalDataSource(url.jdbcUrl(), driverProps, loginSeconds);
        HikariConfig cfg = new HikariConfig();
        cfg.setPoolName("fleetrelay-pg");
        cfg.setDataSource(physical);
        cfg.setThreadFactory(physical::poolThread);
        cfg.setMaximumPoolSize(url.maxPoolSize());
        // pgxpool accepts a negative pool_min_conns and keeps no idle connections for it; Hikari rejects a negative.
        cfg.setMinimumIdle(Math.max(0, Math.min(url.minPoolSize(), url.maxPoolSize())));
        // 0 keeps Hikari's default. A pgx duration Hikari cannot express (below its minimum, or 0) stays 0.
        if (url.maxLifetimeMs() > 0) {
            cfg.setMaxLifetime(url.maxLifetimeMs());
        }
        if (url.idleTimeoutMs() > 0) {
            cfg.setIdleTimeout(url.idleTimeoutMs());
        }
        cfg.setValidationTimeout(bounds.validation().toMillis());
        cfg.setConnectionTimeout(bounds.connectionTimeout().toMillis());
        PoolShutdown owner = new PoolShutdown(physical, null);
        try {
            HikariDataSource ds = new WakingPool(cfg, physical);
            owner.pool = ds;
            if (bounds.call().isPositive()) {
                owner.deadline = new StoreDeadline(bounds.call(), mode, new StoreDeadline.Pool() {
                    @Override
                    public Socket transportOf(Connection c) {
                        return physical.transportOf(c);
                    }

                    @Override
                    public Runnable aborter(Connection c) {
                        return StoreDeadline.pgAborter(c);
                    }

                    @Override
                    public void evict(Connection c) {
                        ds.evictConnection(c);
                    }
                });
            }
            PostgresStore store = new PostgresStore(ds, ds, url, bounds, owner);
            if (beforePing != null) {
                beforePing.run();
            }
            store.ping();
            return store;
        } catch (RuntimeException | Error failure) {
            try {
                owner.close();
            } catch (RuntimeException | Error closing) {
                failure.addSuppressed(closing);
            }
            throw failure;
        }
    }

    /** The pool itself (Hikari), without the watchdog's attach and detach. */
    public DataSource dataSource() {
        return dataSource;
    }

    /** The bounds this store was opened with; null for a store wrapped around a data source. */
    public PgBounds bounds() {
        return bounds;
    }

    /** The plain socket under a pooled connection, if the store recorded one (test visibility). */
    Socket transportOf(Connection c) {
        if (owned != null && owned.getDataSource() instanceof PgPhysicalDataSource physical) {
            return physical.transportOf(c);
        }
        return null;
    }

    StoreDeadline deadline() {
        return deadline;
    }

    /**
     * Expires every call in flight (closing its socket, so a write blocked on TLS ends), then closes the pool, then
     * stops the watchdog. Hikari's own shutdown aborts connections in use, and that abort alone would wait on a
     * blocked TLS writer's lock.
     */
    @Override
    public void close() {
        shutdown.close();
    }

    @Override
    public void ping() {
        guard(() -> jdbc.sql("SELECT 1").query(Integer.class).single());
    }

    /**
     * {@code TryDispatcherLeadership}: empty if another process holds the lock. Unlike Go (a pooled connection), the
     * lock lives on a dedicated connection outside Hikari, so pool eviction can never drop it silently.
     */
    public Optional<DispatcherLeadership> tryDispatcherLeadership() {
        OperationCancelledException.check();
        if (url == null) {
            throw new IllegalStateException("leadership needs a store opened from a URL");
        }
        return DispatcherLeadership.tryAcquire(url, bounds != null ? bounds : PgBounds.fromSystemProperties());
    }

    /** Opens an independent subscription using this store's endpoint and dedicated login bounds. */
    public CommandListener openCommandListener() throws SQLException {
        OperationCancelledException.check();
        if (url == null) {
            throw new IllegalStateException("LISTEN needs a store opened from a URL");
        }
        return PgCommandListener.open(url, bounds != null ? bounds : PgBounds.fromSystemProperties());
    }

    // ---------------------------------------------------------------- helpers

    private JdbcClient.StatementSpec q(String goSql, Object... args) {
        PgSql s = PgSql.of(goSql, args);
        return jdbc.sql(s.jdbc()).params(s.args());
    }

    /** {@code tx.Exec} of a statement that returns a row we ignore (e.g. {@code pg_advisory_xact_lock}). */
    private void execSelect(String goSql, Object... args) {
        q(goSql, args).query((RowCallbackHandler) rs -> {});
    }

    private int exec(String goSql, Object... args) {
        return q(goSql, args).update();
    }

    private boolean bool(String goSql, Object... args) {
        Boolean b = q(goSql, args).query(Boolean.class).single();
        return Boolean.TRUE.equals(b);
    }

    private <T> Optional<T> row(String goSql, RowMapper<T> mapper, Object... args) {
        return q(goSql, args).query(mapper).optional();
    }

    private <T> T inTx(TransactionTemplate template, Function<TransactionStatus, T> body) {
        return guard(() -> {
            try {
                return template.execute(body::apply);
            } catch (TransactionException e) {
                if (Thread.currentThread().isInterrupted() || interruptedCause(e)) {
                    throw e;
                }
                throw new DataAccessResourceFailureException(e.getMessage(), e);
            }
        });
    }

    /**
     * One store call: under the watchdog when the call bound is on. Cancel is an interrupt of the virtual thread
     * running the call. The flag is left set.
     */
    private <T> T guard(Supplier<T> body) {
        OperationCancelledException.check();
        try {
            return deadline == null ? body.get() : deadline.guard(body);
        } catch (RuntimeException e) {
            if (e instanceof OperationCancelledException oce) {
                Thread.currentThread().interrupt();
                throw oce;
            }
            if (Thread.currentThread().isInterrupted() || interruptedCause(e)) {
                Thread.currentThread().interrupt();
                throw new OperationCancelledException(e);
            }
            throw e;
        }
    }

    private static boolean interruptedCause(Throwable e) {
        for (Throwable c = e; c != null; c = c.getCause()) {
            if (c instanceof InterruptedException) {
                return true;
            }
        }
        return false;
    }

    private static <T> T rollback(TransactionStatus status, T value) {
        status.setRollbackOnly();
        return value;
    }

    private static Instant ts(ResultSet rs, int col) throws SQLException {
        OffsetDateTime t = rs.getObject(col, OffsetDateTime.class);
        return t == null ? null : t.toInstant();
    }

    private static CommandStatus status(String s) {
        CommandStatus st = CommandStatus.parse(s);
        if (st == null) {
            throw new IllegalStateException("unknown command status in database: " + s);
        }
        return st;
    }

    static Command scanCommand(ResultSet rs, int base) throws SQLException {
        return new Command(
                rs.getString(base),
                rs.getString(base + 1),
                rs.getString(base + 2),
                rs.getString(base + 3),
                rs.getLong(base + 4),
                rs.getString(base + 5),
                rs.getLong(base + 6),
                rs.getString(base + 7),
                rs.getString(base + 8),
                DeliveryPolicy.parse(rs.getString(base + 9)),
                GoTime.fromPostgres(ts(rs, base + 10)),
                status(rs.getString(base + 11)),
                rs.getString(base + 12),
                GoTime.fromPostgres(ts(rs, base + 13)),
                GoTime.fromPostgres(ts(rs, base + 14)));
    }

    private static final RowMapper<Command> COMMAND = (rs, n) -> scanCommand(rs, 1);

    private static final RowMapper<Lease> LEASE = (rs, n) ->
            new Lease(rs.getString(1), rs.getString(2), rs.getString(3), rs.getLong(4),
                    GoTime.fromPostgres(ts(rs, 5)), rs.getString(6));

    private Optional<Command> lockCommand(String id) {
        return row("SELECT " + COLS + " FROM commands WHERE command_id=$1 FOR UPDATE", COMMAND, id);
    }

    private void putOutbox(String kind, String aggregate, Object value, String key, Instant now) {
        String b = GoJson.write(value);
        exec("INSERT INTO outbox(aggregate_id,kind,payload,business_key,created_at,next_publish_at) "
                + "VALUES($1,$2,$3,$4,$5,$5) ON CONFLICT(business_key) DO NOTHING", aggregate, kind, b, key, now);
    }

    /** {@code mapFK}: anything that is not "no rows" becomes {@code fmt.Errorf("postgres: %w", err)}. */
    private static RuntimeException mapFK(RuntimeException e) {
        return StoreException.postgres(e);
    }

    // ---------------------------------------------------------------- Store

    @Override
    public List<Device> listDevices() {
        return guard(() -> {
            List<Device> out = q("SELECT device_id,display_name,adapter_type,capabilities,"
                            + "COALESCE(last_seen_at,'epoch'::timestamptz) FROM devices ORDER BY device_id")
                    .query((rs, n) -> new Device(rs.getString(1), rs.getString(2), rs.getString(3),
                            GoJson.readStringList(rs.getString(4)), GoTime.fromPostgres(ts(rs, 5)), "OFFLINE"))
                    .list();
            return out.isEmpty() ? null : out;
        });
    }

    @Override
    public DeviceSession registerSession(Device d, String gateway, Instant now) {
        return inTx(readCommitted, st -> {
            String capabilities = GoJson.write(d.capabilities());
            exec("INSERT INTO devices(device_id,display_name,adapter_type,capabilities,last_seen_at) VALUES($1,$2,$3,$4,$5)\n"
                    + "\t\tON CONFLICT(device_id) DO UPDATE SET display_name=excluded.display_name,"
                    + "adapter_type=excluded.adapter_type,capabilities=excluded.capabilities,"
                    + "last_seen_at=excluded.last_seen_at,version=devices.version+1",
                    d.id(), d.displayName(), d.adapterType(), capabilities, now);
            execSelect(LOCK_DEVICE, d.id());
            long generation = q("SELECT COALESCE(MAX(session_generation),0)+1 FROM device_sessions WHERE device_id=$1",
                    d.id()).query(Long.class).single();
            DeviceSession sess = new DeviceSession(UUID.randomUUID().toString(), d.id(), gateway, generation,
                    GoTime.utc(now));
            exec("INSERT INTO device_sessions(session_id,device_id,gateway_id,session_generation,started_at) "
                    + "VALUES($1,$2,$3,$4,$5)", sess.id(), d.id(), gateway, generation, now);
            putOutbox("device.session.started", d.id(), sess, "session:" + sess.id(), now);
            return sess;
        });
    }

    @Override
    public Lease acquireLease(String deviceId, String operator, Duration ttl, Instant now) {
        return inTx(readCommitted, st -> {
            execSelect(LOCK_DEVICE, deviceId);
            if (!bool("SELECT EXISTS(SELECT 1 FROM devices WHERE device_id=$1)", deviceId)) {
                throw ControlException.of(ErrorKind.NOT_FOUND);
            }
            exec("UPDATE control_leases SET status='EXPIRED' WHERE device_id=$1 AND status='ACTIVE' AND expires_at <= $2",
                    deviceId, now);
            Optional<Lease> current = row("SELECT lease_id,device_id,operator_id,lease_epoch,expires_at,status "
                    + "FROM control_leases WHERE device_id=$1 AND status='ACTIVE'", LEASE, deviceId);
            if (current.isPresent()) {
                if (!current.get().operatorId().equals(operator)) {
                    throw ControlException.of(ErrorKind.CONFLICT);
                }
                return rollback(st, current.get());
            }
            Optional<Long> epoch;
            try {
                epoch = q("INSERT INTO device_counters(device_id,next_sequence,next_lease_epoch) VALUES($1,1,2) "
                        + "ON CONFLICT(device_id) DO UPDATE SET next_lease_epoch=device_counters.next_lease_epoch+1 "
                        + "RETURNING next_lease_epoch-1", deviceId).query(Long.class).optional();
            } catch (DataAccessException e) {
                throw mapFK(e);
            }
            if (epoch.isEmpty()) {
                throw ControlException.of(ErrorKind.NOT_FOUND);
            }
            Lease l = new Lease(UUID.randomUUID().toString(), deviceId, operator, epoch.get(),
                    GoTime.utc(now.plus(ttl)), Lease.ACTIVE);
            exec("INSERT INTO control_leases(lease_id,device_id,operator_id,lease_epoch,expires_at,status) "
                    + "VALUES($1,$2,$3,$4,$5,'ACTIVE')", l.id(), l.deviceId(), l.operatorId(), l.epoch(), l.expiresAt());
            putOutbox("lease.changed", deviceId, l, "lease:" + l.id() + ":active", now);
            return l;
        });
    }

    @Override
    public Lease renewLease(String id, String operator, Duration ttl, Instant now) {
        return guard(() -> row("UPDATE control_leases SET expires_at=$3 WHERE lease_id=$1 AND operator_id=$2 AND status='ACTIVE' "
                        + "AND expires_at>$4 RETURNING lease_id,device_id,operator_id,lease_epoch,expires_at,status",
                LEASE, id, operator, now.plus(ttl), now)
                .orElseThrow(() -> ControlException.of(ErrorKind.STALE_LEASE)));
    }

    @Override
    public Lease releaseLease(String id, String operator, Instant now) {
        return guard(() -> row("UPDATE control_leases SET status='RELEASED',expires_at=$3 WHERE lease_id=$1 AND operator_id=$2 "
                        + "AND status='ACTIVE' RETURNING lease_id,device_id,operator_id,lease_epoch,expires_at,status",
                LEASE, id, operator, now)
                .orElseThrow(() -> ControlException.of(ErrorKind.STALE_LEASE)));
    }

    private record LeaseFence(long epoch, Instant expires, String status) {}

    @Override
    public CreateResult createCommand(CreateCommandRequest r, Instant now) {
        return inTx(readCommitted, st -> {
            Optional<Command> existing = row("SELECT " + COLS
                    + " FROM commands WHERE operator_id=$1 AND device_id=$2 AND idempotency_key=$3",
                    COMMAND, r.operatorId(), r.deviceId(), r.idempotencyKey());
            if (existing.isPresent()) {
                return rollback(st, new CreateResult(existing.get(), true));
            }
            LeaseFence fence;
            try {
                fence = row("SELECT lease_epoch,expires_at,status FROM control_leases WHERE lease_id=$1 AND "
                                + "device_id=$2 AND operator_id=$3 FOR UPDATE",
                        (rs, n) -> new LeaseFence(rs.getLong(1), ts(rs, 2), rs.getString(3)),
                        r.leaseId(), r.deviceId(), r.operatorId()).orElse(null);
            } catch (DataAccessException e) {
                // Go: any scan error (including an invalid uuid) is ErrStaleLease.
                fence = null;
            }
            if (fence == null || !Lease.ACTIVE.equals(fence.status()) || !fence.expires().isAfter(now)) {
                throw ControlException.of(ErrorKind.STALE_LEASE);
            }
            Optional<Boolean> capable;
            try {
                capable = q("SELECT capabilities ? $2 FROM devices WHERE device_id=$1", r.deviceId(), r.type())
                        .query(Boolean.class).optional();
            } catch (DataAccessException e) {
                throw mapFK(e);
            }
            if (capable.isEmpty()) {
                throw ControlException.of(ErrorKind.NOT_FOUND);
            }
            if (!Boolean.TRUE.equals(capable.get())) {
                throw ControlException.of(ErrorKind.INVALID);
            }
            long seq = q("UPDATE device_counters SET next_sequence=next_sequence+1 WHERE device_id=$1 "
                    + "RETURNING next_sequence-1", r.deviceId()).query(Long.class).optional()
                    .orElseThrow(NoRowsException::new);
            Command c = new Command(UUID.randomUUID().toString(), r.idempotencyKey(), r.operatorId(), r.deviceId(), seq,
                    r.leaseId(), fence.epoch(), r.type(), r.payload(), r.policy(), r.expiresAt(),
                    CommandStatus.PENDING_TRANSPORT, "", GoTime.utc(now), GoTime.utc(now));
            exec("INSERT INTO commands(command_id,operator_id,device_id,idempotency_key,device_sequence,lease_id,"
                    + "lease_epoch,command_type,payload,delivery_policy,expires_at,status,created_at,updated_at) "
                    + "VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$13)",
                    c.id(), c.operatorId(), c.deviceId(), c.idempotencyKey(), c.deviceSequence(), c.leaseId(),
                    c.leaseEpoch(), c.type(), c.payload(), r.deliveryPolicy(), c.expiresAt(), c.status(), now);
            putOutbox("command.created", c.id(), c, "command:" + c.id() + ":created", now);
            exec("INSERT INTO audit_records(actor_id,action,target_id,result) "
                    + "VALUES($1,'command.create',$2,'ACCEPTED')", c.operatorId(), c.id());
            if (notifyOnCreate) {
                execSelect("SELECT pg_notify($1, '')", COMMAND_CREATED_CHANNEL);
            }
            return new CreateResult(c, false);
        });
    }

    @Override
    public Command getCommand(String id) {
        return guard(() -> row("SELECT " + COLS + " FROM commands WHERE command_id=$1", COMMAND, id)
                .orElseThrow(() -> ControlException.of(ErrorKind.NOT_FOUND)));
    }

    @Override
    public StateResult transitionCommand(String id, CommandStatus to, String detail, Instant now) {
        return inTx(readCommitted, st -> {
            Command c = lockCommand(id).orElseThrow(NoRowsException::new);
            if (c.status() == to) {
                return rollback(st, new StateResult(c, true));
            }
            CommandStatus.validateTransition(c.status(), to);
            if (to == CommandStatus.DISPATCHED && !c.expiresAt().isAfter(now)) {
                throw ControlException.of(ErrorKind.EXPIRED);
            }
            c = c.withStatus(to, detail, now);
            exec("UPDATE commands SET status=$2,result_detail=$3,updated_at=$4 WHERE command_id=$1", id, to, detail, now);
            putOutbox("command.status", id, c, "command:" + id + ":" + to.name(), now);
            return new StateResult(c, false);
        });
    }

    private static final String ROUTE_VALID = """
            SELECT EXISTS(
            \t\tSELECT 1 FROM command_attempts a
            \t\tWHERE a.command_id=$1 AND a.target_gateway_id=$2 AND a.target_session_generation=$3
            \t\tAND a.attempt=(SELECT MAX(attempt) FROM command_attempts WHERE command_id=$1)
            \t) AND EXISTS(
            \t\tSELECT 1 FROM device_sessions s WHERE s.device_id=$4 AND s.gateway_id=$2 AND s.session_generation=$3
            \t\tAND s.session_generation=(SELECT MAX(session_generation) FROM device_sessions WHERE device_id=$4)
            \t)""";

    /** Go {@code store.go} acknowledge route: the attempt {@code WHERE} stays on the {@code SELECT 1} line. */
    private static final String ACK_ROUTE = """
            SELECT EXISTS(
            \t\tSELECT 1 FROM command_attempts a WHERE a.command_id=$1 AND a.target_gateway_id=$2 AND a.target_session_generation=$3
            \t\tAND a.attempt=(SELECT MAX(attempt) FROM command_attempts WHERE command_id=$1)
            \t) AND EXISTS(
            \t\tSELECT 1 FROM device_sessions s WHERE s.device_id=$4 AND s.gateway_id=$2 AND s.session_generation=$3
            \t\tAND s.session_generation=(SELECT MAX(session_generation) FROM device_sessions WHERE device_id=$4)
            \t)""";

    @Override
    public StateResult markDispatched(DispatchReceipt receipt, Instant now) {
        return inTx(readCommitted, st -> {
            Command c = lockCommand(receipt.commandId()).orElseThrow(() -> ControlException.of(ErrorKind.NOT_FOUND));
            if (!c.deviceId().equals(receipt.deviceId())) {
                throw ControlException.of(ErrorKind.STALE_SESSION);
            }
            // Every command mutation locks the command row before the per-device advisory lock.
            execSelect(LOCK_DEVICE, c.deviceId());
            if (c.status() == CommandStatus.DISPATCHED || c.status() == CommandStatus.SUCCEEDED
                    || c.status() == CommandStatus.FAILED) {
                return rollback(st, new StateResult(c, true));
            }
            if (c.status() != CommandStatus.PENDING_TRANSPORT) {
                throw ControlException.of(ErrorKind.INVALID_STATE);
            }
            if (!c.expiresAt().isAfter(now)) {
                throw ControlException.of(ErrorKind.EXPIRED);
            }
            if (!bool(ROUTE_VALID, c.id(), receipt.gatewayId(), receipt.sessionGeneration(), c.deviceId())) {
                throw ControlException.of(ErrorKind.STALE_SESSION);
            }
            c = c.withStatus(CommandStatus.DISPATCHED, now);
            exec("UPDATE commands SET status=$2,updated_at=$3 WHERE command_id=$1", c.id(), c.status(), now);
            putOutbox("command.status", c.id(), c, "command:" + c.id() + ":" + c.status().name(), now);
            return new StateResult(c, false);
        });
    }

    @Override
    public StateResult acknowledge(Ack ack, Instant now) {
        return inTx(readCommitted, st -> {
            Command c = lockCommand(ack.commandId()).orElseThrow(() -> ControlException.of(ErrorKind.NOT_FOUND));
            if (!c.deviceId().equals(ack.deviceId()) || c.leaseEpoch() != ack.leaseEpoch()
                    || c.deviceSequence() != ack.deviceSequence()) {
                throw ControlException.of(ErrorKind.INVALID);
            }
            execSelect(LOCK_DEVICE, c.deviceId());
            if (!bool(ACK_ROUTE, c.id(), ack.gatewayId(), ack.sessionGeneration(), c.deviceId())) {
                throw ControlException.of(ErrorKind.STALE_SESSION);
            }
            if (c.status().name().equals(ack.result())) {
                return rollback(st, new StateResult(c, true));
            }
            if (c.status() == CommandStatus.SUCCEEDED || c.status() == CommandStatus.FAILED) {
                throw ControlException.of(ErrorKind.ACK_CONFLICT);
            }
            CommandStatus result = ack.status();
            if (c.status() == CommandStatus.PENDING_TRANSPORT) {
                if (!c.expiresAt().isAfter(now)) {
                    throw ControlException.of(ErrorKind.EXPIRED);
                }
            } else if (!CommandStatus.canTransition(c.status(), result)) {
                throw ControlException.wrap(ErrorKind.INVALID_STATE, c.status() + " -> " + ack.result());
            }
            if (result == null) {
                // Go would persist an arbitrary status string; the typed model cannot (ControlService rejects it first).
                throw ControlException.of(ErrorKind.INVALID);
            }
            c = c.withStatus(result, ack.detail(), now);
            exec("UPDATE commands SET status=$2,result_detail=$3,updated_at=$4 WHERE command_id=$1",
                    c.id(), c.status(), c.resultDetail(), now);
            putOutbox("command.status", c.id(), c, "command:" + c.id() + ":" + c.status().name(), now);
            return new StateResult(c, false);
        });
    }

    @Override
    public CommandAttempt createAttempt(String id, String gateway, long generation, Instant routed, Instant deadline) {
        return guard(() -> {
            if (!deadline.isAfter(routed)) {
                throw ControlException.of(ErrorKind.INVALID);
            }
            return inTx(serializable, st -> {
            Command c = lockCommand(id).orElseThrow(() -> ControlException.of(ErrorKind.NOT_FOUND));
            execSelect(LOCK_DEVICE, c.deviceId());
            if (c.status() != CommandStatus.PENDING_TRANSPORT && c.status() != CommandStatus.DISPATCHED) {
                throw ControlException.of(ErrorKind.INVALID_STATE);
            }
            if (!c.expiresAt().isAfter(routed)) {
                throw ControlException.of(ErrorKind.EXPIRED);
            }
            if (!bool("SELECT EXISTS(SELECT 1 FROM control_leases WHERE lease_id=$1 AND device_id=$2 AND lease_epoch=$3 "
                    + "AND status='ACTIVE' AND expires_at>$4)", c.leaseId(), c.deviceId(), c.leaseEpoch(), routed)) {
                throw ControlException.of(ErrorKind.STALE_LEASE);
            }
            if (!bool("SELECT EXISTS(SELECT 1 FROM device_sessions WHERE device_id=$1 AND gateway_id=$2 AND "
                    + "session_generation=$3 AND session_generation=(SELECT MAX(session_generation) FROM "
                    + "device_sessions WHERE device_id=$1))", c.deviceId(), gateway, generation)) {
                throw ControlException.of(ErrorKind.STALE_SESSION);
            }
            if (bool("SELECT EXISTS(SELECT 1 FROM commands WHERE device_id=$1 AND device_sequence<$2 AND status NOT IN "
                    + "('SUCCEEDED','FAILED','EXPIRED','CANCELLED'))", c.deviceId(), c.deviceSequence())) {
                throw ControlException.of(ErrorKind.CONFLICT);
            }
            // Publication retries must reuse the persisted intent, not consume another device attempt.
            if (bool("SELECT EXISTS(SELECT 1 FROM outbox WHERE aggregate_id=$1::text AND kind='command.delivery' AND "
                    + "published_at IS NULL)\n\t\tOR EXISTS(SELECT 1 FROM command_attempts WHERE command_id=$1::uuid AND "
                    + "attempt_deadline>$2)", id, routed)) {
                throw ControlException.of(ErrorKind.CONFLICT);
            }
            int n = q("SELECT COALESCE(MAX(attempt),0)+1 FROM command_attempts WHERE command_id=$1", id)
                    .query(Integer.class).single();
            exec("INSERT INTO command_attempts(command_id,attempt,target_gateway_id,target_session_generation,routed_at,"
                    + "attempt_deadline) VALUES($1,$2,$3,$4,$5,$6)", id, n, gateway, generation, routed, deadline);
            CommandAttempt a = new CommandAttempt(id, n, gateway, generation, GoTime.utc(routed), GoTime.utc(deadline));
            putOutbox("command.delivery", id, new Delivery(c, a), "delivery:" + id + ":" + Integer.toUnsignedString(n),
                    routed);
            // Consuming command.created and persisting the first recoverable delivery are one commit.
            exec("UPDATE outbox SET published_at=$2 WHERE aggregate_id=$1 AND kind='command.created' AND "
                    + "published_at IS NULL", id, routed);
            return a;
            });
        });
    }

    private static final String LEASE_VALID = "SELECT EXISTS(SELECT 1 FROM control_leases WHERE lease_id=$1 AND "
            + "device_id=$2 AND lease_epoch=$3 AND status='ACTIVE' AND expires_at>$4)";

    @Override
    public PrepareResult prepareOutboxCommand(String id, Instant now) {
        return inTx(readCommitted, st -> {
            Command c = lockCommand(id).orElseThrow(() -> ControlException.of(ErrorKind.NOT_FOUND));
            if (c.status() != CommandStatus.PENDING_TRANSPORT) {
                return rollback(st, new PrepareResult(c, true));
            }
            if (bool("SELECT EXISTS(SELECT 1 FROM command_attempts WHERE command_id=$1)", id)) {
                return rollback(st, new PrepareResult(c, true));
            }
            execSelect(LOCK_DEVICE, c.deviceId());
            CommandStatus to = null;
            if (!c.expiresAt().isAfter(now)) {
                to = CommandStatus.EXPIRED;
            } else if (!bool(LEASE_VALID, c.leaseId(), c.deviceId(), c.leaseEpoch(), now)) {
                to = CommandStatus.CANCELLED;
            }
            if (to == null) {
                return rollback(st, new PrepareResult(c, false));
            }
            c = c.withStatus(to, now);
            exec("UPDATE commands SET status=$2,updated_at=$3 WHERE command_id=$1", c.id(), to, now);
            putOutbox("command.status", c.id(), c, "command:" + c.id() + ":" + to.name(), now);
            return new PrepareResult(c, true);
        });
    }

    @Override
    public List<RetryCandidate> listRetryCandidates(Instant now, int limit) {
        return guard(() -> q("SELECT " + RETRY_COLS + ",a.attempt,a.target_gateway_id,a.target_session_generation,a.routed_at,"
                        + "a.attempt_deadline,(SELECT COUNT(*) FROM command_attempts x WHERE x.command_id=c.command_id)\n"
                        + "\t\tFROM commands c JOIN LATERAL (SELECT * FROM command_attempts WHERE command_id=c.command_id "
                        + "ORDER BY attempt DESC LIMIT 1) a ON true\n"
                        + "\t\tWHERE c.status IN ('PENDING_TRANSPORT','DISPATCHED') AND a.attempt_deadline<=$1\n"
                        + "\t\tAND (c.expires_at<=$1 OR NOT EXISTS(SELECT 1 FROM outbox o WHERE "
                        + "o.business_key='delivery:'||c.command_id||':'||a.attempt AND o.published_at IS NULL))\n"
                        + "\t\tORDER BY a.attempt_deadline LIMIT $2", now, limit)
                .query((rs, n) -> {
                    Command c = scanCommand(rs, 1);
                    CommandAttempt a = new CommandAttempt(c.id(), rs.getInt(16), rs.getString(17), rs.getLong(18),
                            GoTime.fromPostgres(ts(rs, 19)), GoTime.fromPostgres(ts(rs, 20)));
                    return new RetryCandidate(c, a, (int) rs.getLong(21));
                })
                .list());
    }

    @Override
    public DeadlineResolution resolveAttemptDeadline(String id, int maxAttempts, Instant now) {
        return inTx(readCommitted, st -> {
            Command c = lockCommand(id).orElseThrow(() -> ControlException.of(ErrorKind.NOT_FOUND));
            execSelect(LOCK_DEVICE, c.deviceId());
            int attempts = (int) (long) q("SELECT COUNT(*) FROM command_attempts WHERE command_id=$1", id)
                    .query(Long.class).single();
            if (c.expiresAt().isAfter(now)) {
                boolean waiting = bool("SELECT EXISTS(SELECT 1 FROM command_attempts WHERE command_id=$1::uuid AND "
                        + "attempt_deadline>$2)\n\t\t\tOR EXISTS(SELECT 1 FROM outbox WHERE aggregate_id=$1::text AND "
                        + "kind='command.delivery' AND published_at IS NULL)", id, now);
                if (waiting) {
                    return rollback(st, new DeadlineResolution(c, false));
                }
            }
            CommandStatus to = null;
            if (c.status() == CommandStatus.PENDING_TRANSPORT && !c.expiresAt().isAfter(now)) {
                to = CommandStatus.EXPIRED;
            }
            if (c.status() == CommandStatus.DISPATCHED
                    && (!c.expiresAt().isAfter(now) || Integer.compareUnsigned(attempts, maxAttempts) >= 0)) {
                to = CommandStatus.ACK_TIMEOUT;
            }
            if (to == null) {
                return rollback(st, new DeadlineResolution(c, false));
            }
            CommandStatus.validateTransition(c.status(), to);
            c = c.withStatus(to, now);
            exec("UPDATE commands SET status=$2,updated_at=$3 WHERE command_id=$1", id, to, now);
            putOutbox("command.status", id, c, "command:" + id + ":" + to.name(), now);
            return new DeadlineResolution(c, true);
        });
    }

    @Override
    public List<OutboxItem> claimOutbox(int limit) {
        // Historical name: this is a due-work read, not a durable multi-worker claim.
        return guard(() -> q("SELECT outbox_id,aggregate_id,kind,payload,created_at,publication_failures\n"
                        + "\t\tFROM outbox WHERE published_at IS NULL AND next_publish_at <= statement_timestamp()\n"
                        + "\t\tORDER BY next_publish_at,created_at,outbox_id LIMIT $1", limit)
                .query((rs, n) -> new OutboxItem(rs.getString(1), rs.getString(2), rs.getString(3), rs.getString(4),
                        GoTime.fromPostgres(ts(rs, 5)), rs.getInt(6)))
                .list());
    }

    private record Published(String kind, String payload) {}

    @Override
    public void markOutboxPublished(String id, Instant now) {
        // Set the ACK deadline once, at confirmed publication.
        inTx(readCommitted, st -> {
            Published p = row("UPDATE outbox SET published_at=$2 WHERE outbox_id=$1 AND published_at IS NULL "
                            + "RETURNING kind,payload", (rs, n) -> new Published(rs.getString(1), rs.getString(2)), id, now)
                    .orElseThrow(() -> ControlException.of(ErrorKind.NOT_FOUND));
            if ("command.delivery".equals(p.kind())) {
                Delivery d = GoJson.read(p.payload(), Delivery.class);
                Duration window = Duration.between(
                        d.attempt().routedAt().toInstant(), d.attempt().deadline().toInstant());
                exec("UPDATE command_attempts SET attempt_deadline=$3 WHERE command_id=$1 AND attempt=$2",
                        d.command().id(), d.attempt().attempt(), now.plus(window));
            }
            return null;
        });
    }

    /**
     * {@code DeliveryCurrent}: retires obsolete intents before publication. A preflight, not a dispatch permit.
     */
    public boolean deliveryCurrent(Delivery d, Instant now) {
        return guard(() -> bool("""
                SELECT EXISTS(
                \t\tSELECT 1 FROM commands c JOIN command_attempts a ON a.command_id=c.command_id
                \t\tJOIN control_leases l ON l.lease_id=c.lease_id
                \t\tWHERE c.command_id=$1 AND a.attempt=$2 AND a.target_gateway_id=$3 AND a.target_session_generation=$4
                \t\tAND c.status IN ('PENDING_TRANSPORT','DISPATCHED') AND c.expires_at>$5
                \t\tAND l.status='ACTIVE' AND l.expires_at>$5 AND l.lease_epoch=c.lease_epoch
                \t\tAND a.attempt=(SELECT MAX(attempt) FROM command_attempts WHERE command_id=c.command_id)
                \t\tAND EXISTS(SELECT 1 FROM device_sessions s WHERE s.device_id=c.device_id AND s.gateway_id=$3 AND s.session_generation=$4
                \t\tAND s.session_generation=(SELECT MAX(session_generation) FROM device_sessions WHERE device_id=c.device_id))
                \t)""", d.command().id(), d.attempt().attempt(), d.attempt().targetGatewayId(),
                d.attempt().targetSessionGeneration(), now));
    }

    /**
     * {@code DeferOutbox}: persists transport retry state; a failure from an obsolete batch cannot postpone a newer
     * retry or revive a handled row. Database time is used for the next publish instant.
     */
    public boolean deferOutbox(OutboxItem item, Duration delay) {
        return guard(() -> {
            if (delay.compareTo(Duration.ofMillis(1)) < 0 || delay.compareTo(Duration.ofSeconds(30)) > 0
                    || item.publicationFailures() < 0) {
                throw ControlException.of(ErrorKind.INVALID);
            }
            long micros = delay.toNanos() / 1000;
            int rows = exec("UPDATE outbox\n"
                    + "\t\tSET publication_failures=LEAST(publication_failures,2147483646)+1,\n"
                    + "\t\t    next_publish_at=clock_timestamp()+($3::bigint * interval '1 microsecond')\n"
                    + "\t\tWHERE outbox_id=$1 AND published_at IS NULL AND publication_failures=$2",
                    item.id(), item.publicationFailures(), micros);
            return rows == 1;
        });
    }

    /** {@code OutboxStats}: includes delayed rows. */
    public OutboxStats outboxStats() {
        return guard(() -> q("SELECT count(*),\n"
                        + "\t\tcount(*) FILTER (WHERE next_publish_at > statement_timestamp()),\n"
                        + "\t\tCOALESCE(GREATEST(EXTRACT(EPOCH FROM statement_timestamp()-min(created_at)),0),0)"
                        + "::double precision\n\t\tFROM outbox WHERE published_at IS NULL")
                .query((rs, n) -> new OutboxStats(rs.getLong(1), rs.getLong(2), rs.getDouble(3)))
                .single());
    }
}
