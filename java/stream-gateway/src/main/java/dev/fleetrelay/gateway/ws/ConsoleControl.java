package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.gateway.connect.ControlClient;
import dev.fleetrelay.runtime.Ctx;

/**
 * The two control-api calls of the console path. Failures throw
 * {@link ControlClient.ControlCallException} with Go's error text; that is Go's {@code e != nil} branch.
 */
public interface ConsoleControl {

    <T> T post(Ctx ctx, String path, byte[] body, String actorId, String actorRole, Class<T> type);

    <T> T get(Ctx ctx, String path, String bearerToken, Class<T> type);

    static ConsoleControl of(ControlClient client) {
        return new ConsoleControl() {
            @Override
            public <T> T post(Ctx ctx, String path, byte[] body, String actorId, String actorRole, Class<T> type) {
                return client.postRaw(ctx, path, body, actorId, actorRole, type);
            }

            @Override
            public <T> T get(Ctx ctx, String path, String bearerToken, Class<T> type) {
                return client.getAs(ctx, path, bearerToken, type);
            }
        };
    }
}
