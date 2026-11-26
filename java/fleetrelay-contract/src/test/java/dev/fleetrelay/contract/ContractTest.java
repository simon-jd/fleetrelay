package dev.fleetrelay.contract;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.contract.ws.WsEnvelope;
import dev.fleetrelay.contract.ws.WsFrame;
import dev.fleetrelay.contract.ws.WsPayloads;
import fleetrelay.v1.DeviceRelayServiceGrpc;
import fleetrelay.v1.Relay;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.json.JsonMapper;

class ContractTest {

    private final JsonMapper json = JsonMapper.builder().build();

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
}
