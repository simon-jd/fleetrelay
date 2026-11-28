package dev.fleetrelay.devicesim;

import static org.assertj.core.api.Assertions.assertThat;

import com.google.protobuf.NullValue;
import com.google.protobuf.Struct;
import com.google.protobuf.Value;
import java.util.HexFormat;
import java.util.List;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.MethodSource;

/**
 * S2: {@link CommandDigest} equals Go's {@code commandFingerprint} for every commands.tsv row. Column 1 is parsed as is
 * and never rebuilt; it is one {@code proto.Marshal} sample, whose map order is not deterministic. The rows carry a
 * nested list, an empty map key, an emoji key, {@code -0}, NaN, {@code -Inf}, an unset {@code Value}, an empty
 * payload, and sequences above {@code 2^63}.
 */
class FingerprintGoldenTest {

    static Stream<TestFixtures.TsvRow> rows() {
        return TestFixtures.commandsTsv().stream();
    }

    @ParameterizedTest(name = "{index}")
    @MethodSource("rows")
    void fingerprintMatchesGo(TestFixtures.TsvRow row) {
        assertThat(CommandDigest.hex(row.command())).isEqualTo(row.fingerprint());
    }

    @Test
    void fixtureCoversTheHardCases() {
        List<TestFixtures.TsvRow> rows = TestFixtures.commandsTsv();
        assertThat(rows).hasSize(5);
        assertThat(rows.get(1).command().getPayload().getFieldsMap()).containsKeys("", "😀", "list");
        assertThat(rows.get(2).command().hasPayload()).isTrue();
        assertThat(rows.get(2).command().getPayload().getFieldsCount()).isZero();
        assertThat(Long.compareUnsigned(rows.get(3).command().getDeviceSequence(), Long.MIN_VALUE)).isPositive();
        assertThat(rows.get(4).command().getPayload().getFieldsMap().get("unset").getKindCase())
                .isEqualTo(Value.KindCase.KIND_NOT_SET);
        assertThat(Double.isNaN(rows.get(4).command().getPayload().getFieldsMap().get("nan").getNumberValue())).isTrue();
    }

    /** Amendment A3 evidence from Go: {@code Struct{"":"e","n":nil}}. */
    @Test
    void emptyKeyAndNullValueBytesMatchGo() {
        Struct s = Struct.newBuilder()
                .putFields("", Value.newBuilder().setStringValue("e").build())
                .putFields("n", Value.newBuilder().setNullValue(NullValue.NULL_VALUE).build())
                .build();
        assertThat(HexFormat.of().formatHex(CommandDigest.encodeStruct(s)))
                .isEqualTo("0a070a0012031a0165" + "0a070a016e12020800");
    }

    /** A set oneof member is written at its zero value; only implicit-presence scalars are omitted. */
    @Test
    void zeroOneofMembersAreWritten() {
        assertThat(HexFormat.of().formatHex(CommandDigest.encodeValue(Value.newBuilder().setNumberValue(0).build())))
                .isEqualTo("110000000000000000");
        assertThat(HexFormat.of().formatHex(CommandDigest.encodeValue(Value.newBuilder().setStringValue("").build())))
                .isEqualTo("1a00");
        assertThat(HexFormat.of().formatHex(CommandDigest.encodeValue(Value.newBuilder().setBoolValue(false).build())))
                .isEqualTo("2000");
        assertThat(CommandDigest.encodeValue(Value.getDefaultInstance())).isEmpty();
    }

    /** {@code session_generation} is zeroed: rerouting to a new session does not change identity. */
    @Test
    void generationDoesNotChangeTheFingerprint() {
        var c = TestFixtures.testCommand();
        assertThat(CommandDigest.hex(c.toBuilder().setSessionGeneration(99).build())).isEqualTo(CommandDigest.hex(c));
        assertThat(CommandDigest.hex(c.toBuilder().setCommandType("RETURN_HOME").build()))
                .isNotEqualTo(CommandDigest.hex(c));
    }
}
