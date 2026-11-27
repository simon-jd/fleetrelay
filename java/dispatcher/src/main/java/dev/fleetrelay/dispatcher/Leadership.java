package dev.fleetrelay.dispatcher;

import dev.fleetrelay.store.DispatcherLeadership;

/** The leadership check and release the dispatcher loop calls. */
public interface Leadership extends AutoCloseable {

    void check();

    @Override
    void close();

    static Leadership of(DispatcherLeadership lead) {
        return new Leadership() {
            @Override
            public void check() {
                lead.check();
            }

            @Override
            public void close() {
                lead.close();
            }
        };
    }
}
