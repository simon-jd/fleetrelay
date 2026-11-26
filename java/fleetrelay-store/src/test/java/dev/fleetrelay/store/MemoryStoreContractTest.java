package dev.fleetrelay.store;

import dev.fleetrelay.core.Store;
import dev.fleetrelay.core.memory.MemoryStore;

/** Surefire: the in-memory store against {@link StoreContractTest}. No Docker. */
class MemoryStoreContractTest extends StoreContractTest {

    @Override
    Store open() {
        return new MemoryStore();
    }

    @Override
    void closeStore() {}
}
