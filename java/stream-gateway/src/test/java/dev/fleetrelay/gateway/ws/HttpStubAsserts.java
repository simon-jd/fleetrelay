package dev.fleetrelay.gateway.ws;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.gateway.support.HttpStub;
import java.util.List;

final class HttpStubAsserts {

    private HttpStubAsserts() {}

    static void leaseBody(HttpStub stub, String expected) {
        List<HttpStub.ConsoleHit> posts = stub.consoleHits().stream()
                .filter(h -> h.request().path().equals("/v1/leases/acquire")).toList();
        assertTrue(!posts.isEmpty(), "no lease POST");
        HttpStub.ConsoleRequest request = posts.get(posts.size() - 1).request();
        assertEquals(expected, request.bodyText());
        assertEquals("application/json", request.headers().get("content-type"));
        assertEquals("dev-internal-only", request.headers().get("x-fleetrelay-internal-token"));
        assertEquals("dev-operator", request.headers().get("x-fleetrelay-actor-id"));
        assertEquals("operator", request.headers().get("x-fleetrelay-actor-role"));
    }
}
