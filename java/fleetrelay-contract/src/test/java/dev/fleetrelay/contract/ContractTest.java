package dev.fleetrelay.contract;

import static org.assertj.core.api.Assertions.assertThat;

import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.contract.ws.WsEnvelope;
import dev.fleetrelay.contract.ws.WsFrame;
import dev.fleetrelay.contract.ws.WsPayloads;
import dev.fleetrelay.core.json.GoJson;
import fleetrelay.v1.DeviceRelayServiceGrpc;
import fleetrelay.v1.Relay;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.json.JsonMapper;

class ContractTest {

    /** Gateway frames are written with {@code json.Marshal}; {@link GoJson#mapper()} is that writer. */
    private final JsonMapper json = GoJson.mapper();

    @Test
    void generatedProtoRoundTrips() throws Exception {
        Relay.ConnectRequest req = Relay.ConnectRequest.newBuilder()
                .setHello(Relay.DeviceHello.newBuilder().setDeviceId("dev-1").setAdapter("sim"))
                .build();
        Relay.ConnectRequest back = Relay.ConnectRequest.parseFrom(req.toByteArray());
        assertThat(back.getMessageCase()).isEqualTo(Relay.ConnectRequest.MessageCase.HELLO);
        assertThat(back.getHello().getDeviceId()).isEqualTo("dev-1");
    }

    @Test
    void grpcServiceDescriptorKeepsTheWireName() {
        assertThat(DeviceRelayServiceGrpc.getConnectMethod().getFullMethodName())
                .isEqualTo("fleetrelay.v1.DeviceRelayService/Connect");
    }

    @Test
    void outboundFrameHasGoSortedKeysAndNoMessageId() {
        WsFrame frame = WsFrame.push("command.status", "dev-1", json.readTree("{\"status\":\"SUCCEEDED\"}"));
        assertThat(json.writeValueAsString(frame)).isEqualTo(
                "{\"device_id\":\"dev-1\",\"payload\":{\"status\":\"SUCCEEDED\"},\"schema_version\":1,\"type\":\"command.status\"}");
    }

    @Test
    void connectionLevelFramesMatchGoPayloads() {
        assertThat(json.writeValueAsString(WsFrame.error(null, "authenticate first"))).isEqualTo(
                "{\"device_id\":\"\",\"payload\":{\"message\":\"authenticate first\"},\"schema_version\":1,\"type\":\"error\"}");
        assertThat(json.writeValueAsString(
                        WsFrame.push("authenticated", "", new WsPayloads.Authenticated("dev-operator", "operator"))))
                .isEqualTo("{\"device_id\":\"\",\"payload\":{\"operator_id\":\"dev-operator\",\"role\":\"operator\"},"
                        + "\"schema_version\":1,\"type\":\"authenticated\"}");
        assertThat(json.writeValueAsString(WsFrame.push("resume.complete", "", WsPayloads.ResumeComplete.GO_DEFAULT)))
                .isEqualTo("{\"device_id\":\"\",\"payload\":{\"durable_replay\":false,\"replayed\":0},"
                        + "\"schema_version\":1,\"type\":\"resume.complete\"}");
        assertThat(json.writeValueAsString(WsFrame.push("snapshot", "", new WsPayloads.Snapshot<String>(null))))
                .isEqualTo("{\"device_id\":\"\",\"payload\":{\"devices\":null},\"schema_version\":1,\"type\":\"snapshot\"}");
        assertThat(json.readValue("{\"token\":\"t\",\"x\":1}", WsPayloads.Authenticate.class).token()).isEqualTo("t");
    }

    @Test
    void inboundEnvelopeUsesSnakeCase() {
        WsEnvelope in = json.readValue(
                "{\"schema_version\":1,\"message_id\":\"m-1\",\"type\":\"resume\",\"device_id\":\"\",\"payload\":{}}",
                WsEnvelope.class);
        assertThat(in.messageId()).isEqualTo("m-1");
        assertThat(in.type()).isEqualTo("resume");
    }

    /** Go {@code json.Marshal} HTML-escapes the error payload. The bytes are the golden, not the review's backticks. */
    @Test
    void errorFrameEscapesHtmlLikeGo() {
        assertThat(GoJson.write(WsFrame.error("d", "a<b & c>"))).isEqualTo(
                "{\"device_id\":\"d\",\"payload\":{\"message\":\"a\\u003cb \\u0026 c\\u003e\"},\"schema_version\":1,\"type\":\"error\"}");
    }

    /** Go rejects number/string/bool coercion and matches field names without regard to ASCII case. */
    @Test
    void goRejectsScalarCoercionAndAcceptsFoldedNames() {
        assertThatThrownBy(() -> GoJson.read("{\"schema_version\":\"1\"}", WsEnvelope.class));
        assertThatThrownBy(() -> GoJson.read("{\"schema_version\":1.0}", WsEnvelope.class));
        assertThatThrownBy(() -> GoJson.read("{\"schema_version\":1e0}", WsEnvelope.class));
        assertThatThrownBy(() -> GoJson.read("{\"schema_version\":1.5}", WsEnvelope.class));
        assertThatThrownBy(() -> GoJson.read("{\"type\":5}", WsEnvelope.class));
        assertThatThrownBy(() -> GoJson.read("{\"type\":true}", WsEnvelope.class));
        assertThatThrownBy(() -> GoJson.read("{\"device_id\":7}", WsEnvelope.class));
        assertThat(GoJson.read("{\"Token\":\"abc\"}", WsPayloads.Authenticate.class).token()).isEqualTo("abc");
        assertThat(GoJson.read("{\"token\":null}", WsPayloads.Authenticate.class).token()).isEmpty();
        WsEnvelope folded = GoJson.read(
                "{\"Schema_Version\":2,\"Type\":\"resume\",\"Device_ID\":\"d\"}", WsEnvelope.class);
        assertThat(folded.schemaVersion()).isEqualTo(2);
        assertThat(folded.type()).isEqualTo("resume");
        assertThat(folded.deviceId()).isEqualTo("d");
        assertThat(GoJson.read("{\"schema_version\":null}", WsEnvelope.class).schemaVersion()).isZero();
    }
}
