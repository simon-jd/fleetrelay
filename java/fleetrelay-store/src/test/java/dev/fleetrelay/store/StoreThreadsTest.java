package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.Test;

/**
 * The {@code fleetrelay.threads} reader of the store, control-api and the dispatcher: the value table, caching of a
 * valid value, and rejection of an invalid one on every call (an {@link IllegalStateException}, never an
 * {@code ExceptionInInitializerError}). The gateway's reader has the same table (GatewayThreadsTest).
 */
class StoreThreadsTest {

    @Test
    void unsetAndVirtualAreTheDefault() {
        assertThat(StoreThreads.parse(null)).isEqualTo(ThreadModel.VIRTUAL);
        assertThat(StoreThreads.parse("virtual")).isEqualTo(ThreadModel.VIRTUAL);
        assertThat(ThreadModel.VIRTUAL.isVirtual()).isTrue();
    }

    @Test
    void platformIsTheVariant() {
        assertThat(StoreThreads.parse("platform")).isEqualTo(ThreadModel.PLATFORM);
        assertThat(ThreadModel.PLATFORM.isVirtual()).isFalse();
    }

    @Test
    void anythingElseIsRejected() {
        for (String bad : new String[] {"", "Platform", "VIRTUAL", " virtual", "platform ", "bogus"}) {
            assertThatThrownBy(() -> StoreThreads.parse(bad))
                    .as("value \"%s\"", bad)
                    .isExactlyInstanceOf(IllegalStateException.class)
                    .hasMessage("fleetrelay.threads must be virtual or platform, got \"" + bad + "\"");
        }
    }

    @Test
    void aValidValueIsReadOnceAndCached() {
        AtomicInteger reads = new AtomicInteger();
        AtomicReference<String> value = new AtomicReference<>("platform");
        StoreThreads.Reader reader = new StoreThreads.Reader(() -> {
            reads.incrementAndGet();
            return value.get();
        });
        assertThat(reader.get()).isEqualTo(ThreadModel.PLATFORM);
        value.set("virtual");
        assertThat(reader.get()).isEqualTo(ThreadModel.PLATFORM);
        assertThat(reads).hasValue(1);
    }

    @Test
    void anUnsetValueIsCachedAsVirtual() {
        AtomicInteger reads = new AtomicInteger();
        StoreThreads.Reader reader = new StoreThreads.Reader(() -> {
            reads.incrementAndGet();
            return null;
        });
        assertThat(reader.get()).isEqualTo(ThreadModel.VIRTUAL);
        assertThat(reader.get()).isEqualTo(ThreadModel.VIRTUAL);
        assertThat(reads).hasValue(1);
    }

    @Test
    void anInvalidValueIsRejectedOnEveryCallAndNeverCached() {
        AtomicInteger reads = new AtomicInteger();
        StoreThreads.Reader reader = new StoreThreads.Reader(() -> {
            reads.incrementAndGet();
            return "bogus";
        });
        for (int i = 0; i < 3; i++) {
            assertThatThrownBy(reader::get).isExactlyInstanceOf(IllegalStateException.class);
        }
        assertThat(reads).hasValue(3);
    }

    @Test
    void thisJvmReadsTheSystemProperty() {
        String property = System.getProperty(StoreThreads.PROPERTY);
        assertThat(StoreThreads.mode()).isEqualTo(StoreThreads.parse(property));
        assertThat(StoreThreads.mode()).isSameAs(StoreThreads.mode());
    }

    @Test
    void platformPoolSizesAreTheDesignValues() {
        assertThat(StoreThreads.CONTROL_API_TOMCAT_THREADS).isEqualTo(32);
        assertThat(StoreThreads.DISPATCHER_HTTP_THREADS).isEqualTo(8);
        assertThat(StoreThreads.DISPATCHER_PROBE_THREADS).isEqualTo(8);
    }
}
