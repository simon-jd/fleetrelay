package dev.fleetrelay.controlapi;

import static dev.fleetrelay.controlapi.ControlHttpContractTest.INT;
import static dev.fleetrelay.controlapi.ControlHttpContractTest.OP;
import static dev.fleetrelay.controlapi.ControlHttpContractTest.VIEW;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.core.ControlService;
import dev.fleetrelay.core.Presence;
import dev.fleetrelay.core.Store;
import dev.fleetrelay.core.memory.MemoryStore;
import dev.fleetrelay.core.model.Device;
import java.io.IOException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import java.util.function.BooleanSupplier;
import java.util.function.Supplier;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.parallel.ResourceLock;
import org.junit.jupiter.api.parallel.Resources;

/**
 * The device list cache over {@link ControlService#listDevices}, with the store's rows and the presence answers
 * counted. Ages use a clock the test moves; nothing here waits for time to pass.
 */
@ResourceLock(Resources.SYSTEM_PROPERTIES)
class DevicesTtlCacheTest {
    private static final long TTL = TimeUnit.MILLISECONDS.toNanos(500);

    /** One device whose name and presence the test changes, and how often each was read. */
    private static final class Source {
        final AtomicInteger rowReads = new AtomicInteger();
        final AtomicInteger presenceReads = new AtomicInteger();
        final AtomicLong clock = new AtomicLong(-TTL);
        volatile String name = "A";
        volatile boolean online = true;
        /** Runs inside the row read, after it was counted and its rows were fixed. */
        volatile Runnable duringRead = () -> {};

        final Store store = ControlHttpContractTest.intercept(new MemoryStore(), "listDevices", args -> {
            rowReads.incrementAndGet();
            List<Device> rows = List.of(new Device("d", name, "sim", List.of("PAUSE_TASK"), null, ""));
            duringRead.run();
            return rows;
        });
        final Presence presence = id -> {
            presenceReads.incrementAndGet();
            return online;
        };

        DeviceListCache cache(long ttl) {
            return new DeviceListCache(new ControlService(store, presence, null, null)::listDevices, ttl, clock::get);
        }

        void assertReads(int rows, int presences) {
            assertThat(List.of(rowReads.get(), presenceReads.get())).as("row reads, presence reads")
                    .containsExactly(rows, presences);
        }
    }

    private static String view(List<Device> devices) {
        assertThat(devices).hasSize(1);
        return devices.getFirst().displayName() + " " + devices.getFirst().state();
    }

    @Test
    void aReadWithinTheTtlIsReusedAndTheFirstReadAtTheTtlIsFresh() {
        for (long ttl : new long[] {TTL, TimeUnit.MILLISECONDS.toNanos(7)}) {
            Source source = new Source();
            DeviceListCache cache = source.cache(ttl);
            long start = source.clock.get();
            assertThat(view(cache.get())).isEqualTo("A ONLINE");
            source.assertReads(1, 1);

            source.name = "B";
            source.online = false;
            source.clock.set(start + ttl / 2);
            assertThat(view(cache.get())).isEqualTo("A ONLINE");
            source.clock.set(start + ttl - 1); // the hit above must not have extended the lifetime
            assertThat(view(cache.get())).isEqualTo("A ONLINE");
            source.assertReads(1, 1);

            source.clock.set(start + ttl);
            assertThat(view(cache.get())).isEqualTo("B OFFLINE");
            source.assertReads(2, 2);
            assertThat(view(cache.get())).isEqualTo("B OFFLINE");
            source.assertReads(2, 2);
        }
    }

    @Test
    void aChangedPresenceAloneIsSeenAfterTheTtl() {
        Source source = new Source();
        DeviceListCache cache = source.cache(TTL);
        assertThat(view(cache.get())).isEqualTo("A ONLINE");
        source.online = false;
        source.clock.addAndGet(TTL);
        assertThat(view(cache.get())).isEqualTo("A OFFLINE");
        source.online = true;
        source.clock.addAndGet(TTL);
        assertThat(view(cache.get())).isEqualTo("A ONLINE");
        source.assertReads(3, 3);
    }

    @Test
    void theAgeCountsFromTheStartOfTheRead() {
        Source source = new Source();
        DeviceListCache cache = source.cache(TTL);
        source.duringRead = () -> source.clock.addAndGet(TTL - 1);
        assertThat(view(cache.get())).isEqualTo("A ONLINE");
        source.name = "B";
        assertThat(view(cache.get())).isEqualTo("A ONLINE");
        source.assertReads(1, 1);

        source.clock.addAndGet(1);
        source.duringRead = () -> source.clock.addAndGet(TTL); // used up by the read itself: never reused
        assertThat(view(cache.get())).isEqualTo("B ONLINE");
        source.name = "C";
        source.duringRead = () -> {};
        assertThat(view(cache.get())).isEqualTo("C ONLINE");
        source.assertReads(3, 3);
    }

    @Test
    void concurrentReadsAtTheTtlCauseOneReload() throws Exception {
        Source source = new Source();
        DeviceListCache cache = source.cache(TTL);
        assertThat(view(cache.get())).isEqualTo("A ONLINE");
        source.name = "B";
        source.online = false;
        source.clock.addAndGet(TTL);
        try (Held held = new Held(source)) {
            List<Future<List<Device>>> readers = new ArrayList<>(List.of(held.submit(cache)));
            held.awaitRead();
            for (int i = 0; i < 3; i++) {
                readers.add(held.submit(cache));
            }
            await("three readers wait for the reload", () -> cache.waiting() == 3);
            source.assertReads(2, 1);
            held.release();
            for (Future<List<Device>> reader : readers) {
                assertThat(view(reader.get(5, TimeUnit.SECONDS))).isEqualTo("B OFFLINE");
            }
            assertThat(view(cache.get())).isEqualTo("B OFFLINE");
            source.assertReads(2, 2);
        }
    }

    /**
     * A read slower than the TTL: the readers that arrived while it ran need a newer one, and one is enough for all of
     * them, because it starts after the last of them arrived. Without that they would read one after the other.
     */
    @Test
    void readersThatWaitedForAnExpiredReadShareTheNextOne() throws Exception {
        Source source = new Source();
        DeviceListCache cache = source.cache(TTL);
        try (Held held = new Held(source)) {
            Future<List<Device>> first = held.submit(cache);
            held.awaitRead();
            source.clock.addAndGet(TTL);
            List<Future<List<Device>>> late = new ArrayList<>();
            for (int i = 0; i < 4; i++) {
                late.add(held.submit(cache));
            }
            await("four readers wait", () -> cache.waiting() == 4);
            source.name = "B";
            source.duringRead = () -> source.clock.addAndGet(TTL);
            held.release();
            assertThat(view(first.get(5, TimeUnit.SECONDS))).isEqualTo("A ONLINE");
            for (Future<List<Device>> reader : late) {
                assertThat(view(reader.get(5, TimeUnit.SECONDS))).isEqualTo("B ONLINE");
            }
            source.assertReads(2, 2);
            source.duringRead = () -> {};
            source.name = "C"; // the shared read is older than the TTL by now
            assertThat(view(cache.get())).isEqualTo("C ONLINE");
            source.assertReads(3, 3);
        }
    }

    @Test
    void aFailedReadIsReportedAndTheNextReadTriesAgain() {
        Source source = new Source();
        DeviceListCache cache = source.cache(TTL);
        assertThat(view(cache.get())).isEqualTo("A ONLINE");
        source.name = "B";
        source.clock.addAndGet(TTL);
        source.duringRead = () -> {
            throw new IllegalStateException("store down");
        };
        for (int i = 0; i < 2; i++) {
            assertThatThrownBy(cache::get).isInstanceOf(IllegalStateException.class).hasMessage("store down");
        }
        source.assertReads(3, 1);
        source.duringRead = () -> {};
        assertThat(view(cache.get())).isEqualTo("B ONLINE");
        assertThat(view(cache.get())).isEqualTo("B ONLINE");
        source.assertReads(4, 2);
    }

    /** During an outage the waiting readers fail together with the read that began after they arrived, not in turn. */
    @Test
    void readersThatWaitedForAnExpiredReadShareTheNextFailure() throws Exception {
        Source source = new Source();
        DeviceListCache cache = source.cache(TTL);
        try (Held held = new Held(source)) {
            Future<List<Device>> first = held.submit(cache);
            held.awaitRead();
            source.clock.addAndGet(TTL);
            List<Future<List<Device>>> late = new ArrayList<>();
            for (int i = 0; i < 3; i++) {
                late.add(held.submit(cache));
            }
            await("three readers wait", () -> cache.waiting() == 3);
            source.duringRead = () -> {
                throw new IllegalStateException("store down");
            };
            held.release();
            assertThat(view(first.get(5, TimeUnit.SECONDS))).isEqualTo("A ONLINE");
            for (Future<List<Device>> reader : late) {
                assertThatThrownBy(() -> reader.get(5, TimeUnit.SECONDS)).hasRootCauseMessage("store down");
            }
            source.assertReads(2, 1);
            source.duringRead = () -> {};
            assertThat(view(cache.get())).isEqualTo("A ONLINE");
            source.assertReads(3, 2);
        }
    }

    /** The route's time bound interrupts the request thread, so a waiting reader must give up alone. */
    @Test
    void anInterruptedReaderStopsWaitingAndLeavesTheReadAlone() throws Exception {
        Source source = new Source();
        DeviceListCache cache = source.cache(TTL);
        try (Held held = new Held(source)) {
            Future<List<Device>> first = held.submit(cache);
            held.awaitRead();
            AtomicInteger flagged = new AtomicInteger();
            Thread waiter = Thread.ofVirtual().start(() -> {
                try {
                    cache.get();
                } catch (IllegalStateException e) {
                    flagged.set(Thread.currentThread().isInterrupted() ? 1 : 2);
                }
            });
            await("the reader waits", () -> cache.waiting() == 1);
            waiter.interrupt();
            assertThat(waiter.join(Duration.ofSeconds(5))).isTrue();
            assertThat(flagged.get()).as("failed with the interrupt flag kept").isOne();
            held.release();
            assertThat(view(first.get(5, TimeUnit.SECONDS))).isEqualTo("A ONLINE");
            assertThat(view(cache.get())).isEqualTo("A ONLINE");
            source.assertReads(1, 1);
        }
    }

    @Test
    void withoutATtlTheSourceIsCalledDirectly() {
        Supplier<List<Device>> source = List::of;
        assertThat(DeviceListCache.wrap(source, null)).isSameAs(source);
        assertThat(DeviceListCache.wrap(source, "0")).isSameAs(source);
        assertThat(DeviceListCache.wrap(source, "500")).isInstanceOf(DeviceListCache.class);
        for (String invalid : List.of("", "-1", "half", "1.5", "9223372036854775808")) {
            assertThatThrownBy(() -> DeviceListCache.wrap(source, invalid))
                    .isInstanceOf(IllegalArgumentException.class)
                    .hasMessageContaining(DeviceListCache.TTL_PROPERTY);
        }
    }

    @Test
    void overHttpTheDefaultAndZeroReadEveryTime() throws Exception {
        for (String ttl : new String[] {null, "0"}) {
            Source source = new Source();
            try (ControlApiApplication.Running app = start(source, ttl)) {
                assertThat(devices(app.port(), VIEW)).contains("\"display_name\":\"A\"", "\"state\":\"ONLINE\"");
                source.assertReads(1, 1);
                source.online = false;
                assertThat(devices(app.port(), OP)).contains("\"display_name\":\"A\"", "\"state\":\"OFFLINE\"");
                source.assertReads(2, 2);
                source.name = "B";
                assertThat(devices(app.port(), VIEW)).contains("\"display_name\":\"B\"", "\"state\":\"OFFLINE\"");
                source.assertReads(3, 3);
                forbidden(app.port());
                source.assertReads(3, 3);
            }
        }
    }

    @Test
    void overHttpAWarmListIsTheSameBodyAndStillNeedsAToken() throws Exception {
        Source source = new Source();
        try (ControlApiApplication.Running app = start(source, "600000")) {
            forbidden(app.port());
            source.assertReads(0, 0);
            String first = devices(app.port(), OP);
            source.name = "B";
            source.online = false;
            assertThat(devices(app.port(), VIEW)).isEqualTo(first);
            assertThat(devices(app.port(), OP)).isEqualTo(first);
            forbidden(app.port());
            source.assertReads(1, 1);
        }
        Source direct = new Source();
        try (ControlApiApplication.Running app = start(direct, null)) {
            assertThat(devices(app.port(), OP)).isEqualTo("{\"devices\":[{\"device_id\":\"d\",\"display_name\":\"A\","
                    + "\"adapter_type\":\"sim\",\"capabilities\":[\"PAUSE_TASK\"],"
                    + "\"last_seen_at\":\"0001-01-01T00:00:00Z\",\"state\":\"ONLINE\"}]}\n");
        }
    }

    private static ControlApiApplication.Running start(Source source, String ttl) {
        return withTtl(ttl, () -> RawHttp.start(source.store, source.presence));
    }

    /** Runs {@code start} with the property set to {@code ttl} ({@code null}: not set) and restores the old value. */
    static <T> T withTtl(String ttl, Supplier<T> start) {
        String old = System.getProperty(DeviceListCache.TTL_PROPERTY);
        set(ttl);
        try {
            return start.get();
        } finally {
            set(old);
        }
    }

    private static void set(String ttl) {
        if (ttl == null) {
            System.clearProperty(DeviceListCache.TTL_PROPERTY);
        } else {
            System.setProperty(DeviceListCache.TTL_PROPERTY, ttl);
        }
    }

    static String devices(int port, String auth) throws IOException {
        RawHttp.Response response = RawHttp.get(port, "/v1/devices", auth);
        assertThat(response.status()).as(response.text()).isEqualTo(200);
        return response.text();
    }

    private static void forbidden(int port) throws IOException {
        for (String[] headers : List.of(new String[0], new String[] {"Authorization: Bearer invalid"},
                new String[] {INT})) {
            RawHttp.Response response = RawHttp.get(port, "/v1/devices", headers);
            assertThat(response.status()).isEqualTo(403);
            assertThat(response.text()).isEqualTo("{\"error\":\"forbidden\"}\n");
        }
    }

    private static void await(String what, BooleanSupplier reached) throws InterruptedException {
        long until = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
        while (!reached.getAsBoolean()) {
            assertThat(System.nanoTime()).as(what).isLessThan(until);
            Thread.sleep(1);
        }
    }

    /** Holds the next row read until {@link #release()} and runs the readers. */
    private static final class Held implements AutoCloseable {
        private final CountDownLatch entered = new CountDownLatch(1);
        private final CountDownLatch released = new CountDownLatch(1);
        private final ExecutorService readers = Executors.newVirtualThreadPerTaskExecutor();

        Held(Source source) {
            source.duringRead = () -> {
                entered.countDown();
                try {
                    assertThat(released.await(5, TimeUnit.SECONDS)).as("row read released").isTrue();
                } catch (InterruptedException e) {
                    throw new AssertionError(e);
                }
            };
        }

        Future<List<Device>> submit(DeviceListCache cache) {
            return readers.submit(cache::get);
        }

        void awaitRead() throws InterruptedException {
            assertThat(entered.await(5, TimeUnit.SECONDS)).as("row read entered").isTrue();
        }

        void release() {
            released.countDown();
        }

        @Override
        public void close() {
            release();
            readers.close();
        }
    }
}
