package dev.fleetrelay.gateway.delivery;

import static org.junit.jupiter.api.Assertions.assertEquals;

import io.lettuce.core.StreamMessage;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;

/**
 * One entry of an {@code XREADGROUP} or {@code XAUTOCLAIM} reply that fails to route does not stop the rest of the
 * reply, as Go's {@code routeMessage} never stops {@code consume} (cmd/stream-gateway/main.go:248-257).
 */
class DeliveryBatchIsolationTest {

    @Test
    void entryThatThrowsLeavesTheRestRouted() {
        List<StreamMessage<String, String>> batch = List.of(entry("1-0"), entry("2-0"), entry("3-0"), entry("4-0"));
        List<String> routed = new ArrayList<>();
        DeliveryLoop.routeEach(batch, message -> {
            routed.add(message.getId());
            switch (message.getId()) {
                case "1-0" -> throw new NullPointerException("zero command field");
                case "2-0" -> throw new StackOverflowError("deep payload");
                case "3-0" -> throw new IllegalStateException("registry");
                default -> {
                }
            }
        });
        assertEquals(List.of("1-0", "2-0", "3-0", "4-0"), routed);
    }

    private static StreamMessage<String, String> entry(String id) {
        return new StreamMessage<>("gateway:test:commands", id, Map.of("command", "null"));
    }
}
