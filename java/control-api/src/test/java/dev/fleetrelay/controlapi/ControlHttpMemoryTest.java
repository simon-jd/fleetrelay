package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.Store;
import dev.fleetrelay.core.memory.MemoryStore;
import java.io.IOException;
import org.junit.jupiter.api.Test;

/** The REST contract on the memory store (Go's mode without DATABASE_URL). */
class ControlHttpMemoryTest extends ControlHttpContractTest {

    @Override
    Store newStore() {
        return new MemoryStore();
    }

    @Override
    void closeStore() {}

    @Override
    String emptyDevicesBody() {
        return "{\"devices\":[]}\n";
    }

    @Override
    String getGolden() {
        return "memory";
    }

    @Override
    String getExpiresAt(String requested) {
        return requested;
    }

    @Override
    tools.jackson.databind.JsonNode goDecodeHttp() throws IOException {
        tools.jackson.databind.JsonNode go = DecodeReplay.memoryGolden();
        assertThat(go.get("mode").asString()).isEqualTo("memory");
        return go;
    }

    /** AM1: memory mode answers 404 for an invalid UUID (map lookup), never 500. */
    @Test
    void invalidUuidIsNotFound() throws IOException {
        RawHttp.Response r = RawHttp.get(app.port(), "/v1/commands/not-a-uuid", VIEW);
        assertThat(r.status()).isEqualTo(404);
        assertThat(r.text()).isEqualTo("{\"error\":\"not found\"}\n");
    }

    /** AM1: with a presence that says offline, the first POST and its idempotent replay are both 422. */
    @Test
    void offlineDeviceIs422EvenOnReplay() throws IOException {
        try (ControlApiApplication.Running other = RawHttp.start(new MemoryStore(), offline())) {
            int port = other.port();
            register(port, "d1");
            String leaseId = RawHttp.json("lease_id", lease(port, "d1"));
            String body = commandBody("d1", leaseId, "k-off", "{}", "2030-01-01T00:00:00Z");
            for (int i = 0; i < 2; i++) {
                RawHttp.Response r = RawHttp.post(port, "/v1/commands", body, OP);
                assertThat(r.statusLine()).isEqualTo("HTTP/1.1 422 ");
                assertThat(r.text()).isEqualTo("{\"error\":\"device is offline\"}\n");
            }
        }
    }

    /**
     * D-23 (AM13 c): an expires_at offset of 24 hours or more (+24:00, -24:00, and minute 60 such as +23:60, -23:60,
     * +24:60, which Go's time.Parse accepts). The frozen MemoryStore stores the command, then its outbox marshal
     * throws: create is 500, the replay is 200 with an empty body, no command.created item. Go: create 201 and
     * replay 200, both with an empty body; its memory store appends command.created with a nil payload
     * (internal/control/memory/store.go:56-59). +23:59 and +00:60 are ordinary on both.
     */
    @Test
    void offsetOf24HoursIsFrozenStoreError() throws IOException {
        int port = app.port();
        String[] offsets = {"+24:00", "-24:00", "+23:60", "-23:60", "+24:60"};
        for (int i = 0; i < offsets.length; i++) {
            register(port, "d24-" + i);
            String leaseId = RawHttp.json("lease_id", lease(port, "d24-" + i));
            String body = commandBody("d24-" + i, leaseId, "k24-" + i, "{}", "2030-01-01T12:00:00" + offsets[i]);
            RawHttp.Response create = RawHttp.post(port, "/v1/commands", body, OP);
            assertThat(create.statusLine()).as(offsets[i]).isEqualTo("HTTP/1.1 500 ");
            assertThat(create.text()).isEqualTo("{\"error\":\"internal error\"}\n");
            RawHttp.Response replay = RawHttp.post(port, "/v1/commands", body, OP);
            assertThat(replay.statusLine()).as(offsets[i]).isEqualTo("HTTP/1.1 200 ");
            assertThat(replay.header("Content-Length")).isEqualTo("0");
        }
        assertThat(store.claimOutbox(1000)).noneMatch(o -> o.kind().equals("command.created"));
        for (String control : new String[] {"+23:59", "+00:60"}) {
            String device = "dctl" + control.substring(1, 3);
            register(port, device);
            String leaseId = RawHttp.json("lease_id", lease(port, device));
            RawHttp.Response ok = RawHttp.post(port, "/v1/commands",
                    commandBody(device, leaseId, "kc" + control, "{}", "2030-01-01T12:00:00" + control), OP);
            assertThat(ok.status()).as(control).isEqualTo(201);
            assertThat(ok.text()).contains("\"expires_at\":\"2030-01-01T12:00:00" + control.replace("+00:60", "+01:00")
                    + "\"");
        }
    }

    /**
     * R2-ORD-1 / V2-N-a1-1: Go's memory ListDevices sorts by UTF-8 bytes. An escaped \\ud800 is stored as U+FFFD,
     * which UTF-8 orders before a supplementary character and UTF-16 after it; U+E000 against U+10000 likewise.
     */
    @Test
    void devicesAreInGosByteOrder() throws IOException {
        int port = app.port();
        for (String id : new String[] {"q\\ud800", "o\\ud800", "o\ud83d\ude00", "q\ue000", "q\ud800\udc00", "o\u00e9", "oz"}) {
            RawHttp.Response r = RawHttp.post(port, "/v1/sessions",
                    "{\"device\":{\"device_id\":\"" + id + "\"},\"gateway_id\":\"g\"}", INT);
            assertThat(r.status()).as(id).isEqualTo(201);
        }
        String body = RawHttp.get(port, "/v1/devices", VIEW).text();
        java.util.List<String> ids = new java.util.ArrayList<>();
        java.util.regex.Matcher m = java.util.regex.Pattern.compile("\"device_id\":\"([^\"]*)\"").matcher(body);
        while (m.find()) {
            ids.add(m.group(1));
        }
        assertThat(ids).containsExactly("oz", "o\u00e9", "o\ufffd", "o\ud83d\ude00", "q\ue000", "q\ufffd", "q\ud800\udc00");
    }
}
