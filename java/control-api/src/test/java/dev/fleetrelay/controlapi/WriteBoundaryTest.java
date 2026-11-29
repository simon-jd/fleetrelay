package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.Store;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.json.GoTime;
import dev.fleetrelay.core.memory.MemoryStore;
import dev.fleetrelay.core.model.Device;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.List;
import org.junit.jupiter.api.Test;

/** Go's 2048-byte {@code bufferBeforeChunkingSize}, with a fixed device-list body of exactly 2048 and 2049 bytes. */
class WriteBoundaryTest {

    private static Device device(int nameLength) {
        return new Device("d1", "x".repeat(nameLength), "sim", List.of("PAUSE_TASK"),
                GoTime.utc(Instant.parse("2020-01-01T00:00:00Z")), "ONLINE");
    }

    private static int bodyLength(int nameLength) {
        return (GoJson.write(new ControlRouter.DevicesJson(List.of(device(nameLength)))) + "\n")
                .getBytes(StandardCharsets.UTF_8).length;
    }

    private static ControlApiApplication.Running appWithBody(int length) {
        int name = length - bodyLength(0);
        assertThat(bodyLength(name)).isEqualTo(length);
        Store store = ControlHttpContractTest.intercept(new MemoryStore(), "listDevices", args -> List.of(device(name)));
        return RawHttp.start(store, null);
    }

    @Test
    void bodyOf2048BytesHasContentLength() throws Exception {
        try (ControlApiApplication.Running app = appWithBody(2048)) {
            RawHttp.Response get = RawHttp.get(app.port(), "/v1/devices", "Authorization: Bearer dev-viewer-token");
            assertThat(get.header("Content-Length")).isEqualTo("2048");
            assertThat(get.header("Transfer-Encoding")).isNull();
            assertThat(get.body()).hasSize(2048);
            RawHttp.Response head = RawHttp.exchange(app.port(), RawHttp.request("HEAD", "/v1/devices", (byte[]) null,
                    "Authorization: Bearer dev-viewer-token"));
            assertThat(head.header("Content-Length")).isEqualTo("2048");
            assertThat(head.header("Transfer-Encoding")).isNull();
        }
    }

    @Test
    void bodyOf2049BytesIsChunkedAndHeadHasNeitherField() throws Exception {
        try (ControlApiApplication.Running app = appWithBody(2049)) {
            RawHttp.Response get = RawHttp.get(app.port(), "/v1/devices", "Authorization: Bearer dev-viewer-token");
            assertThat(get.header("Transfer-Encoding")).isEqualTo("chunked");
            assertThat(get.header("Content-Length")).isNull();
            assertThat(get.body()).hasSize(2049);
            RawHttp.Response head = RawHttp.exchange(app.port(), RawHttp.request("HEAD", "/v1/devices", (byte[]) null,
                    "Authorization: Bearer dev-viewer-token"));
            assertThat(head.header("Content-Length")).isNull();
            assertThat(head.header("Transfer-Encoding")).isNull();
        }
    }
}
