package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.zaxxer.hikari.HikariDataSource;
import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.core.model.CreateCommandRequest;
import dev.fleetrelay.core.model.CreateResult;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.Role;
import dev.fleetrelay.store.CommandListener;
import dev.fleetrelay.store.CreateCommitGate;
import dev.fleetrelay.store.ListenerTrace;
import dev.fleetrelay.store.PostgresStore;
import dev.fleetrelay.testsupport.FreezingTcpProxy;
import java.net.InetSocketAddress;
import java.net.URI;
import java.sql.Connection;
import java.sql.SQLException;
import java.sql.Statement;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Executors;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.parallel.ResourceLock;
import org.junit.jupiter.api.parallel.Resources;
import org.postgresql.PGConnection;
import org.postgresql.PGNotification;

@Timeout(60)
@ResourceLock(Resources.SYSTEM_PROPERTIES)
class ListenNotifyIT {

    private static final String CHANNEL = "fleetrelay_command_created";

    @Test
    void notificationAndCommandBecomeVisibleTogether() throws Exception {
        checkCreate(CreateCommitGate.Outcome.COMMIT, true);
    }

    @Test
    void rollbackDiscardsTheWritesAndNotification() throws Exception {
        checkCreate(CreateCommitGate.Outcome.ROLLBACK, true);
    }

    @Test
    void lostCommitReplyStillDeliversTheCommittedNotificationOnlyOnce() throws Exception {
        checkCreate(CreateCommitGate.Outcome.LOST_REPLY, true);
    }

    @Test
    void silentCreatorCommitsWithoutSendingANotification() throws Exception {
        checkCreate(CreateCommitGate.Outcome.COMMIT, false);
    }

    private static void checkCreate(CreateCommitGate.Outcome outcome, boolean notify) throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start();
                Connection observer = db.store.dataSource().getConnection();
                Statement listen = observer.createStatement(); var tasks = Executors.newVirtualThreadPerTaskExecutor()) {
            Instant now = Instant.now();
            CreateCommandRequest request = prepareCommand(db, redis, now);
            PGConnection pg = observer.unwrap(PGConnection.class);
            var gate = new CreateCommitGate(db.store.dataSource(), outcome);
            try (PostgresStore creator = creator(gate, notify);
                    NotifyDispatchRig dispatch = new NotifyDispatchRig(db, redis)) {
                dispatch.awaitReady();
                dispatch.emptyWake();
                listen.execute("LISTEN " + CHANNEL);
                var result = tasks.submit(() -> creator.createCommand(request, now));
                int notifyPidBeforeCommit;
                int beforeClaims;
                int beforeWakes;
                try {
                    gate.awaitCommit();
                    assertThat(gate.creatorPid()).isPositive().isNotEqualTo(pg.getBackendPID());
                    notifyPidBeforeCommit = gate.notifyPid();
                    dispatch.emptyTick();
                    expectSilence(pg);
                    dispatch.emptyTick();
                    beforeClaims = dispatch.claims();
                    beforeWakes = dispatch.wakes();
                    assertThat(beforeWakes).as("only the explicit empty wake").isEqualTo(1);
                    assertWrites(db, request, 0);
                } finally {
                    gate.release();
                }
                if (outcome == CreateCommitGate.Outcome.COMMIT) {
                    assertThat(result.get(5, TimeUnit.SECONDS).duplicate()).isFalse();
                } else {
                    String reason = outcome == CreateCommitGate.Outcome.ROLLBACK
                            ? "injected rollback before commit" : "injected loss of commit reply";
                    assertThatThrownBy(() -> result.get(5, TimeUnit.SECONDS)).isInstanceOf(ExecutionException.class)
                            .hasRootCauseMessage(reason);
                }
                boolean committed = outcome != CreateCommitGate.Outcome.ROLLBACK;
                assertWrites(db, request, committed ? 1 : 0);
                if (notify && committed) {
                    PGNotification[] events = pg.getNotifications(2_000);
                    assertThat(events).hasSize(1);
                    assertThat(events[0].getName()).isEqualTo(CHANNEL);
                    assertThat(events[0].getParameter()).isEmpty();
                    assertThat(events[0].getPID()).isEqualTo(gate.creatorPid());
                }
                assertThat(notifyPidBeforeCommit).isEqualTo(notify ? gate.creatorPid() : 0);
                if (committed) {
                    String command = db.jdbc.sql("SELECT command_id FROM commands WHERE idempotency_key=?")
                            .param(request.idempotencyKey()).query(String.class).single();
                    dispatch.expectDelivery(command, notify, beforeClaims, beforeWakes);
                    CreateResult replay = creator.createCommand(request, now);
                    assertThat(replay.duplicate()).isTrue();
                    assertThat(replay.command().id()).isEqualTo(command);
                    assertWrites(db, request, 1);
                } else {
                    dispatch.emptyTick();
                    assertThat(dispatch.wakes()).isEqualTo(beforeWakes);
                }
                expectSilence(pg);
                dispatch.assertQuiescentAfterReplay(committed ? 1 : 0, beforeWakes + (committed && notify ? 1 : 0));
            }
        }
    }

    @Test
    void wakeWaitsForTheTimedClaimWhileAnotherTickAndRetryBecomeDue() throws Exception {
        checkContendedScan(false);
    }

    @Test
    void wakeWaitsForRetryWhenBothTimersAreDue() throws Exception {
        checkContendedScan(true);
    }

    private static void checkContendedScan(boolean holdRetry) throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start()) {
            var request = prepareCommand(db, redis, Instant.now());
            var commit = new CreateCommitGate(db.store.dataSource(), CreateCommitGate.Outcome.COMMIT);
            commit.release();
            var scans = new ContendedScan(db, holdRetry);
            try (var sender = creator(commit, true); var dispatch = new NotifyDispatchRig(db, redis, scans)) {
                dispatch.awaitReady();
                if (holdRetry) {
                    for (int i = 0; i < 3; i++) {
                        dispatch.emptyTick();
                    }
                }
                String command;
                try {
                    dispatch.advance(NotifyDispatchRig.TICK);
                    assertThat(scans.entered.await(5, TimeUnit.SECONDS)).as("selected timed scan entered").isTrue();
                    int priorClaims = dispatch.claimEntries();
                    command = sender.createCommand(request, Instant.now()).command().id();
                    NotifyDispatchRig.await("listener received the wake and queued for the scan lock", () ->
                            dispatch.wakes() == 1 && scans.listenerWaiting());
                    if (!holdRetry) {
                        // The dispatch worker is still in its first claim. The later ticks coalesce.
                        dispatch.advance(Duration.ofMillis(750));
                    }
                    assertThat(dispatch.claimEntries()).isEqualTo(priorClaims);
                    assertThat(scans.retries.get()).isEqualTo(holdRetry ? 1 : 0);
                    dispatch.assertNoAppends();
                } finally {
                    scans.release.countDown();
                }
                // Each outbox tick and wake has one initial claim. Only the created row adds a follow-up.
                dispatch.expectSerializedDelivery(command, holdRetry ? 6 : 4, scans);
            }
        }
    }

    @Test
    void unsetPropertiesUseOnlyTheTimedScan() throws Exception {
        checkDisabled(null);
    }

    @Test
    void falsePropertiesUseOnlyTheTimedScan() throws Exception {
        checkDisabled("false");
    }

    private static void checkDisabled(String value) throws Exception {
        String sender = "fleetrelay.store.notify-on-create";
        String receiver = "fleetrelay.dispatcher.listen-notify";
        String oldSender = System.getProperty(sender);
        String oldReceiver = System.getProperty(receiver);
        try {
            setProperty(sender, value);
            setProperty(receiver, value);
            try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start();
                    Connection observer = db.store.dataSource().getConnection();
                    Statement listen = observer.createStatement()) {
                var request = prepareCommand(db, redis, Instant.now());
                var gate = new CreateCommitGate(db.store.dataSource(), CreateCommitGate.Outcome.COMMIT);
                gate.release();
                var configured = DispatcherApplication.configuredListener(db.store);
                assertThat(configured).as("startup selected the timer-only run loop").isNull();
                try (var creator = gate.openStore(); var dispatch = new NotifyDispatchRig(db, redis, null, configured)) {
                    dispatch.awaitTimers();
                    assertThat(HalfOpenRig.lockHolders(db)).hasSize(1);
                    PGConnection pg = observer.unwrap(PGConnection.class);
                    listen.execute("LISTEN " + CHANNEL);
                    assertOnlyObserverListens(db, pg);
                    dispatch.emptyTick();
                    int claims = dispatch.claims();
                    var command = creator.createCommand(request, Instant.now()).command();
                    assertThat(gate.creatorPid()).isPositive().isNotEqualTo(pg.getBackendPID());
                    assertThat(gate.notifyPid()).as("creator issued no pg_notify").isZero();
                    expectSilence(pg);
                    dispatch.expectDelivery(command.id(), false, claims, 0);
                    assertOnlyObserverListens(db, pg);
                }
            }
        } finally {
            setProperty(receiver, oldReceiver);
            setProperty(sender, oldSender);
        }
    }

    private static void assertOnlyObserverListens(PrivateDb db, PGConnection observer) {
        assertThat(db.jdbc.sql("""
                SELECT pid FROM pg_stat_activity WHERE datname=current_database()
                AND state='idle' AND query='LISTEN fleetrelay_command_created'
                """).query(Integer.class).list()).containsExactly(observer.getBackendPID());
    }

    @Test
    void silentCreateIsDeliveredOnTheFirstManualTickWithALiveListener() throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start()) {
            var request = prepareCommand(db, redis, Instant.now());
            var gate = new CreateCommitGate(db.store.dataSource(), CreateCommitGate.Outcome.COMMIT);
            gate.release();
            try (var silent = creator(gate, false); var dispatch = new NotifyDispatchRig(db, redis)) {
                dispatch.awaitReady();
                int before = dispatch.claims();
                var command = silent.createCommand(request, Instant.now()).command();
                assertThat(gate.notifyPid()).isZero();
                dispatch.expectDelivery(command.id(), false, before, 0);
            }
        }
    }

    @Test
    void killedSubscriptionFallsBackToTheTickAndResubscribesUnderTheSameLeader() throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start()) {
            Instant now = Instant.now();
            var missed = prepareCommand(db, redis, now);
            var restored = prepareCommand(db, redis, now);
            var gate = new CreateCommitGate(db.store.dataSource(), CreateCommitGate.Outcome.COMMIT);
            gate.release();
            var reopen = new ReconnectGate(db);
            try (PostgresStore creator = creator(gate, true);
                    NotifyDispatchRig dispatch = new NotifyDispatchRig(db, redis, null, reopen)) {
                dispatch.awaitReady();
                int first = reopen.firstPid;
                assertThat(first).isPositive();
                var holders = HalfOpenRig.lockHolders(db);
                assertThat(holders).singleElement().isNotEqualTo(first);
                int leader = holders.getFirst();
                assertThat(db.jdbc.sql("SELECT pg_terminate_backend(?)").param(first)
                        .query(Boolean.class).single()).isTrue();
                assertThat(reopen.waiting.await(5, TimeUnit.SECONDS)).as("retry reached the login gate").isTrue();
                NotifyDispatchRig.await("old subscription gone", () -> db.jdbc.sql("""
                        SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid=?
                        """).param(first).query(Integer.class).single() == 0);
                dispatch.checkLeadershipTick(leader);
                int before = dispatch.claims();
                var firstCommand = creator.createCommand(missed, Instant.now()).command();
                assertThat(gate.notifyPid()).isEqualTo(gate.creatorPid()).isPositive();
                dispatch.expectDelivery(firstCommand.id(), false, before, 0);
                assertThat(HalfOpenRig.lockHolders(db)).containsExactly(leader);

                reopen.release.countDown();
                assertThat(reopen.registered.await(14, TimeUnit.SECONDS)).as("second LISTEN completed").isTrue();
                assertThat(reopen.secondPid).isPositive().isNotIn(first, leader);
                before = dispatch.claims();
                var secondCommand = creator.createCommand(restored, Instant.now()).command();
                dispatch.expectNextWake(secondCommand.id(), before);
                dispatch.assertQuiescentAfterReplay(2, 1);
                assertThat(reopen.opens.get()).as("one initial login and one recovery").isEqualTo(2);
                assertThat(HalfOpenRig.lockHolders(db)).containsExactly(leader);
            } finally {
                reopen.release.countDown();
            }
        }
    }

    @Test
    void openButFrozenSubscriptionTimesOutAndResumesUnderTheSameLeader() throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start()) {
            URI uri = URI.create(db.dsn);
            var upstream = new InetSocketAddress(uri.getHost(), uri.getPort());
            try (var frozen = FreezingTcpProxy.open(upstream); var live = FreezingTcpProxy.open(upstream)) {
                var route = new FrozenSubscription(via(db, frozen), via(db, live));
                var missed = prepareCommand(db, redis, Instant.now());
                var restored = prepareCommand(db, redis, Instant.now());
                var gate = new CreateCommitGate(db.store.dataSource(), CreateCommitGate.Outcome.COMMIT);
                gate.release();
                try (var silent = creator(gate, false); var notifying = creator(gate, true);
                        var dispatch = new NotifyDispatchRig(db, redis, null, route)) {
                    try {
                        dispatch.awaitReady();
                        assertThat(route.healthy.await(7, TimeUnit.SECONDS)).as("healthy JDBC heartbeat").isTrue();
                        int healthyPolls = route.idlePolls.get();
                        assertThat(healthyPolls).as("idle receives before healthy heartbeat").isGreaterThanOrEqualTo(3);
                        assertThat(route.first.queryTimeoutMillis()).isEqualTo(2_000);
                        assertThat(route.first.heartbeats()).isOne();
                        assertThat(route.opens.get()).isOne();
                        int firstPid = route.first.pid();
                        int leader = HalfOpenRig.lockHolders(db).getFirst();
                        assertThat(firstPid).isNotEqualTo(leader);
                        assertThat(db.jdbc.sql("SELECT ssl FROM pg_stat_ssl WHERE pid=?").param(firstPid)
                                .query(Boolean.class).single()).as("plain TCP listener").isFalse();

                        long freeze = System.nanoTime();
                        frozen.freeze();
                        route.resumePoll.countDown();
                        route.verifyFrozen(freeze, healthyPolls);
                        dispatch.checkLeadershipTick(leader);
                        int before = dispatch.claims();
                        var firstCommand = silent.createCommand(missed, Instant.now()).command();
                        assertThat(gate.notifyPid()).isZero();
                        dispatch.expectDelivery(firstCommand.id(), false, before, 0);

                        frozen.cut();
                        NotifyDispatchRig.await("old backend gone", () -> db.jdbc.sql("""
                                SELECT count(*) FROM pg_stat_activity WHERE pid=? AND datname=current_database()
                                """).param(firstPid).query(Integer.class).single() == 0);
                        route.allowLogin.countDown();
                        assertThat(route.registered.await(14, TimeUnit.SECONDS)).as("restored LISTEN").isTrue();
                        assertThat(route.next.pid()).isPositive().isNotIn(firstPid, leader);
                        before = dispatch.claims();
                        var secondCommand = notifying.createCommand(restored, Instant.now()).command();
                        assertThat(gate.notifyPid()).isEqualTo(gate.creatorPid()).isPositive();
                        dispatch.expectNextWake(secondCommand.id(), before);
                        dispatch.assertQuiescentAfterReplay(2, 1);
                        assertThat(HalfOpenRig.lockHolders(db)).containsExactly(leader);
                        assertThat(route.opens.get()).isEqualTo(2);
                    } finally {
                        // Unblock cleanup even if the query exceeded its external deadline.
                        route.resumePoll.countDown();
                        frozen.cut();
                        route.allowLogin.countDown();
                    }
                }
            }
        }
    }

    private static String via(PrivateDb db, FreezingTcpProxy proxy) {
        // PrivateDb's only URL parameter is the SSL mode. The stalled read here uses plain TCP.
        String base = db.dsn.substring(0, db.dsn.indexOf('?'));
        return Support.retarget(base + "?sslmode=disable", "127.0.0.1", proxy.listenAddress().getPort());
    }

    @Test
    void idleReceiverIsJoinedAndReleasedBeforeRedisAndLeadership() throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start()) {
            var shutdown = new IdleListenerShutdown(db);
            int leader;
            try (var dispatch = new NotifyDispatchRig(db, redis, shutdown)) {
                dispatch.awaitReady();
                assertThat(shutdown.idle.await(5, TimeUnit.SECONDS)).as("listener polled an idle connection").isTrue();
                var holders = HalfOpenRig.lockHolders(db);
                assertThat(holders).hasSize(1);
                leader = holders.getFirst();
            }
            shutdown.verify(leader);
        }
    }

    @Test
    void losingLeadershipDiscardsAnAlreadyReceivedWakeAndReleasesTheSubscription() throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start()) {
            var request = prepareCommand(db, redis, Instant.now());
            var commit = new CreateCommitGate(db.store.dataSource(), CreateCommitGate.Outcome.COMMIT);
            commit.release();
            var trace = new ListenerTrace();
            var received = new CountDownLatch(1);
            var releaseWake = new Semaphore(0);
            var opens = new AtomicInteger();
            CommandListener.Factory delayed = () -> {
                opens.incrementAndGet();
                CommandListener session = trace.open(db.dsn);
                return new CommandListener() {
                    @Override
                    public boolean poll() throws SQLException {
                        if (!session.poll()) {
                            return false;
                        }
                        received.countDown();
                        releaseWake.acquireUninterruptibly();
                        // Model a completed read returning normally even if shutdown interrupted the waiter.
                        Thread.interrupted();
                        return true;
                    }

                    @Override
                    public void heartbeat() throws SQLException {
                        session.heartbeat();
                    }

                    @Override
                    public void close() throws SQLException {
                        session.close();
                    }
                };
            };
            try (var silent = creator(commit, false); var dispatch = new NotifyDispatchRig(db, redis, null, delayed)) {
                dispatch.awaitReady();
                int subscription = trace.pid();
                var holders = HalfOpenRig.lockHolders(db);
                assertThat(holders).singleElement().isNotEqualTo(subscription);
                try {
                    db.jdbc.sql("SELECT pg_notify('fleetrelay_command_created', '')").query((rs, n) -> true).single();
                    assertThat(received.await(5, TimeUnit.SECONDS)).as("real notification held at poll return").isTrue();
                    assertThat(db.jdbc.sql("SELECT pg_terminate_backend(?)").param(holders.getFirst())
                            .query(Boolean.class).single()).isTrue();
                    dispatch.awaitLossOnNextLeadershipTick();
                    assertThat(HalfOpenRig.lockHolders(db)).isEmpty();
                    int before = dispatch.claimEntries();
                    var command = silent.createCommand(request, Instant.now()).command();
                    assertThat(commit.notifyPid()).isZero();
                    releaseWake.release();
                    dispatch.awaitExit(); // no parent cancellation from the test
                    assertThat(dispatch.wakes()).as("late read actually returned a positive result").isOne();
                    assertThat(dispatch.claimEntries()).as("no claim after releasing the late wake").isEqualTo(before);
                    dispatch.assertNoAppends();
                    assertThat(db.jdbc.sql("""
                            SELECT count(*) FROM outbox WHERE kind='command.created'
                            AND aggregate_id=? AND published_at IS NULL
                            """).param(command.id()).query(Integer.class).single()).isOne();
                    assertThat(db.jdbc.sql("SELECT count(*) FROM command_attempts WHERE command_id=?::uuid")
                            .param(command.id()).query(Integer.class).single()).isZero();
                    assertThat(opens.get()).as("one LISTEN and no reconnect").isOne();
                    assertThat(trace.released()).as("listener JDBC connection and timeout executor released").isTrue();
                    NotifyDispatchRig.await("old listener backend gone", () -> db.jdbc.sql("""
                            SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid=?
                            """).param(subscription).query(Integer.class).single() == 0);
                    try (var contender = db.store.tryDispatcherLeadership().orElseThrow()) {
                        contender.check();
                    }
                } finally {
                    releaseWake.release();
                }
            }
        }
    }

    @Test
    void listenerAndLeadershipLeaveTheSoleBusinessConnectionAvailable() throws Exception {
        try (PrivateDb db = PrivateDb.open();
                var service = PostgresStore.open(HalfOpenRig.poolMax(db.dsn, 1));
                var lead = service.tryDispatcherLeadership().orElseThrow();
                var listener = service.openCommandListener()) {
            var pool = service.dataSource().unwrap(HikariDataSource.class);
            assertThat(pool.getMaximumPoolSize()).isOne();
            int leader = HalfOpenRig.lockHolders(db).getFirst();
            int subscription = db.jdbc.sql("""
                    SELECT pid FROM pg_stat_activity WHERE datname=current_database()
                    AND state='idle' AND query='LISTEN fleetrelay_command_created'
                    """).query(Integer.class).single();
            assertThat(subscription).isNotEqualTo(leader);
            assertThat(pool.getHikariPoolMXBean().getActiveConnections()).isZero();
            try (Connection business = pool.getConnection(); var sql = business.createStatement();
                    var row = sql.executeQuery("SELECT pg_backend_pid()")) {
                assertThat(row.next()).isTrue();
                int pooled = row.getInt(1);
                assertThat(pooled).isNotIn(leader, subscription);
                assertThat(pool.getHikariPoolMXBean().getActiveConnections()).isOne();
                assertThat(db.jdbc.sql("""
                        SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid IN (?, ?, ?)
                        """).param(pooled).param(leader).param(subscription).query(Integer.class).single()).isEqualTo(3);
                lead.check();
                db.jdbc.sql("SELECT pg_notify('fleetrelay_command_created', '')").query((rs, n) -> true).single();
                assertThat(listener.poll()).as("subscription works while the only pool slot is borrowed").isTrue();
            }
            assertThat(service.listDevices()).isNullOrEmpty();
            assertThat(pool.getHikariPoolMXBean().getActiveConnections()).isZero();
        }
    }

    @Test
    void cancellationWhileReconnectingJoinsTheWorkerWithoutAnotherLogin() throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start()) {
            var reopen = new ReconnectGate(db);
            try (var dispatch = new NotifyDispatchRig(db, redis, null, reopen)) {
                dispatch.awaitReady();
                assertThat(HalfOpenRig.lockHolders(db)).singleElement().isNotEqualTo(reopen.firstPid);
                assertThat(db.jdbc.sql("SELECT pg_terminate_backend(?)").param(reopen.firstPid)
                        .query(Boolean.class).single()).isTrue();
                assertThat(reopen.waiting.await(5, TimeUnit.SECONDS)).as("worker waiting before login").isTrue();
                try {
                    dispatch.close(); // the test keeps the retry gate shut until the join has returned
                    assertThat(reopen.interrupted.getCount()).as("join interrupted the pending login").isZero();
                    assertThat(reopen.registered.getCount()).isOne();
                    assertThat(reopen.opens.get()).isEqualTo(2);
                    assertThat(HalfOpenRig.lockHolders(db)).isEmpty();
                    try (var contender = db.store.tryDispatcherLeadership().orElseThrow()) {
                        contender.check();
                    }
                } finally {
                    reopen.release.countDown();
                }
            }
        }
    }

    private static final class ReconnectGate implements CommandListener.Factory {
        final PrivateDb db;
        final CountDownLatch waiting = new CountDownLatch(1);
        final CountDownLatch release = new CountDownLatch(1);
        final CountDownLatch interrupted = new CountDownLatch(1);
        final CountDownLatch registered = new CountDownLatch(1);
        final AtomicInteger opens = new AtomicInteger();
        volatile int firstPid;
        volatile int secondPid;

        ReconnectGate(PrivateDb db) {
            this.db = db;
        }

        @Override
        public CommandListener open() throws SQLException, InterruptedException {
            int attempt = opens.incrementAndGet();
            if (attempt == 2) {
                waiting.countDown();
                try {
                    release.await();
                } catch (InterruptedException stopped) {
                    interrupted.countDown();
                    throw stopped;
                }
            }
            CommandListener session = db.store.openCommandListener();
            try {
                // The receiver cannot poll or heartbeat until its factory returns.
                int pid = db.jdbc.sql("""
                        SELECT pid FROM pg_stat_activity WHERE datname=current_database()
                        AND state='idle' AND query='LISTEN fleetrelay_command_created'
                        """).query(Integer.class).single();
                if (attempt == 1) {
                    firstPid = pid;
                } else if (attempt == 2) {
                    secondPid = pid;
                    registered.countDown();
                }
                return session;
            } catch (RuntimeException | Error e) {
                session.close();
                throw e;
            }
        }
    }

    @Test
    void notifiedCommitReachesRedisWithinOneRealTick() throws Exception {
        checkOneTick(true);
    }

    @Test
    void silentCommitReachesRedisOnTheFirstEligibleRealTick() throws Exception {
        checkOneTick(false);
    }

    private static void checkOneTick(boolean notify) throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start();
                Connection observer = db.store.dataSource().getConnection(); Statement listen = observer.createStatement();
                var tasks = Executors.newVirtualThreadPerTaskExecutor()) {
            Instant now = Instant.now();
            CreateCommandRequest request = prepareCommand(db, redis, now);
            var gate = new CreateCommitGate(db.store.dataSource(), CreateCommitGate.Outcome.COMMIT);
            var phase = new NotifyPhaseClock();
            try (PostgresStore creator = creator(gate, notify);
                    NotifyDispatchRig dispatch = new NotifyDispatchRig(db, redis, phase)) {
                dispatch.awaitReady();
                listen.execute("LISTEN " + CHANNEL);
                PGConnection pg = observer.unwrap(PGConnection.class);
                var result = tasks.submit(() -> creator.createCommand(request, now));
                long deadline;
                try {
                    gate.awaitCommit();
                    expectSilence(pg);
                    assertWrites(db, request, 0);
                    dispatch.assertNoAppends();
                    assertThat(dispatch.wakes()).isZero();
                    deadline = phase.selectDeadline();
                    NotifyPhaseClock.awaitRelease(deadline);
                } finally {
                    gate.release();
                }
                var created = result.get(5, TimeUnit.SECONDS);
                assertThat(created.duplicate()).isFalse();
                dispatch.expectTimedDelivery(created.command().id(), notify, deadline, gate.commitEntry(),
                        gate.commitReturn());
                if (notify) {
                    PGNotification[] events = pg.getNotifications(2_000);
                    assertThat(events).hasSize(1);
                    assertThat(events[0].getName()).isEqualTo(CHANNEL);
                    assertThat(events[0].getParameter()).isEmpty();
                    assertThat(events[0].getPID()).isEqualTo(gate.creatorPid());
                } else {
                    expectSilence(pg);
                }
                assertThat(dispatch.wakes()).isEqualTo(notify ? 1 : 0);
            }
        }
    }

    private static CreateCommandRequest prepareCommand(PrivateDb db, PrivateRedis redis, Instant now) {
        String device = UUID.randomUUID().toString();
        var session = db.store.registerSession(
                new Device(device, "", "sim", List.of("PAUSE_TASK"), null, null), "gw-a", now);
        var lease = db.store.acquireLease(device, "alice", Duration.ofHours(1), now);
        var request = new CreateCommandRequest("alice", Role.OPERATOR, device, lease.id(),
                UUID.randomUUID().toString(), "PAUSE_TASK", "{}", DeliveryPolicy.REQUIRE_ONLINE,
                now.plusSeconds(60));
        redis.probe.set(RedisKeys.presence(device),
                Support.presenceJson("gw-a", "instance-1", session.generation()));
        redis.probe.set(RedisKeys.gatewayAlive("gw-a"), "instance-1");
        return request;
    }

    private static PostgresStore creator(CreateCommitGate gate, boolean notify) {
        String key = "fleetrelay.store.notify-on-create";
        String old = System.setProperty(key, Boolean.toString(notify));
        try {
            return gate.openStore();
        } finally {
            setProperty(key, old);
        }
    }

    private static void setProperty(String key, String value) {
        if (value == null) {
            System.clearProperty(key);
        } else {
            System.setProperty(key, value);
        }
    }

    private static void assertWrites(PrivateDb db, CreateCommandRequest request, int count) {
        assertThat(db.jdbc.sql("SELECT count(*) FROM commands WHERE idempotency_key=?")
                .param(request.idempotencyKey()).query(Integer.class).single()).isEqualTo(count);
        assertThat(db.jdbc.sql("SELECT count(*) FROM outbox WHERE kind='command.created'")
                .query(Integer.class).single()).isEqualTo(count);
        assertThat(db.jdbc.sql("SELECT count(*) FROM audit_records WHERE action='command.create'")
                .query(Integer.class).single()).isEqualTo(count);
    }

    private static void expectSilence(PGConnection pg) throws Exception {
        long until = System.nanoTime() + Duration.ofSeconds(1).toNanos();
        do {
            assertThat(pg.getNotifications(100)).isNullOrEmpty();
        } while (System.nanoTime() - until < 0);
    }
}
