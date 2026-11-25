package dev.fleetrelay.contract;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.contract.ws.WsEnvelope;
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
    void envelopeUsesSnakeCaseAndOmitsMissingMessageId() {
        WsEnvelope env = WsEnvelope.push("command.status", "dev-1", json.readTree("{\"status\":\"SUCCEEDED\"}"));
        String out = json.writeValueAsString(env);
        assertThat(out).isEqualTo(
                "{\"schema_version\":1,\"type\":\"command.status\",\"device_id\":\"dev-1\",\"payload\":{\"status\":\"SUCCEEDED\"}}");
        WsEnvelope in = json.readValue(
                "{\"schema_version\":1,\"message_id\":\"m-1\",\"type\":\"resume\",\"device_id\":\"\",\"payload\":{}}",
                WsEnvelope.class);
        assertThat(in.messageId()).isEqualTo("m-1");
        assertThat(in.type()).isEqualTo("resume");
    }
}
