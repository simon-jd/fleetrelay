package dev.fleetrelay.devicesim;

import com.google.protobuf.ListValue;
import com.google.protobuf.Struct;
import com.google.protobuf.Timestamp;
import com.google.protobuf.UnknownFieldSet;
import com.google.protobuf.Value;
import fleetrelay.v1.Relay;
import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;

/**
 * {@code commandFingerprint} in {@code journal.go}: SHA-256, lowercase hex, of Go's
 * {@code proto.MarshalOptions{Deterministic: true}} encoding of the command with {@code session_generation} zeroed.
 *
 * <p>Hand-written because {@code Message.toByteArray()} does not sort map entries. The rules are Go's:
 * implicit-presence scalars are omitted when zero; a set message field is written even when empty; a set oneof member is
 * always written, zero included ({@code null_value} 0 is {@code 08 00}, {@code ""} is {@code 1a 00}, {@code false} is
 * {@code 20 00}, {@code 0.0} is eight zero bytes); every map entry writes both key and value, so an empty key is
 * {@code 0a 00}; map entries are sorted by the unsigned UTF-8 bytes of the key; doubles are their raw IEEE bits,
 * little-endian. Unknown fields follow the known ones, in protobuf-java's field-number order; Go keeps the receive
 * order, which is a documented deviation (none of the golden rows carries unknown fields).
 */
final class CommandDigest {

    private static final HexFormat HEX = HexFormat.of();

    private CommandDigest() {}

    /** The journal fingerprint of {@code command}. */
    static String hex(Relay.Command command) {
        try {
            MessageDigest sha = MessageDigest.getInstance("SHA-256");
            return HEX.formatHex(sha.digest(encode(command)));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    /** Deterministic bytes of {@code command} with {@code session_generation} (field 6) omitted. */
    static byte[] encode(Relay.Command c) {
        Out out = new Out();
        out.string(1, c.getCommandId());
        out.string(2, c.getIdempotencyKey());
        out.string(3, c.getCommandType());
        if (c.hasPayload()) {
            out.message(4, encodeStruct(c.getPayload()));
        }
        out.uint64(5, c.getDeviceSequence());
        // Field 6, session_generation, is zero in the stable clone and therefore absent.
        out.uint64(7, c.getLeaseEpoch());
        if (c.hasExpiresAt()) {
            out.message(8, encodeTimestamp(c.getExpiresAt()));
        }
        out.unknown(c.getUnknownFields());
        return out.toByteArray();
    }

    static byte[] encodeStruct(Struct s) {
        Out out = new Out();
        List<Map.Entry<byte[], Value>> entries = new ArrayList<>(s.getFieldsCount());
        for (Map.Entry<String, Value> e : s.getFieldsMap().entrySet()) {
            entries.add(Map.entry(e.getKey().getBytes(StandardCharsets.UTF_8), e.getValue()));
        }
        entries.sort((a, b) -> Arrays.compareUnsigned(a.getKey(), b.getKey()));
        for (Map.Entry<byte[], Value> e : entries) {
            Out entry = new Out();
            entry.bytesAlways(1, e.getKey());
            entry.message(2, encodeValue(e.getValue()));
            out.message(1, entry.toByteArray());
        }
        out.unknown(s.getUnknownFields());
        return out.toByteArray();
    }

    static byte[] encodeValue(Value v) {
        Out out = new Out();
        switch (v.getKindCase()) {
            case NULL_VALUE -> out.varintAlways(1, v.getNullValueValue());
            case NUMBER_VALUE -> out.fixed64Always(2, Double.doubleToRawLongBits(v.getNumberValue()));
            case STRING_VALUE -> out.bytesAlways(3, v.getStringValue().getBytes(StandardCharsets.UTF_8));
            case BOOL_VALUE -> out.varintAlways(4, v.getBoolValue() ? 1 : 0);
            case STRUCT_VALUE -> out.message(5, encodeStruct(v.getStructValue()));
            case LIST_VALUE -> out.message(6, encodeList(v.getListValue()));
            case KIND_NOT_SET -> {
                // An unset Value is an empty message.
            }
        }
        out.unknown(v.getUnknownFields());
        return out.toByteArray();
    }

    static byte[] encodeList(ListValue list) {
        Out out = new Out();
        for (Value v : list.getValuesList()) {
            out.message(1, encodeValue(v));
        }
        out.unknown(list.getUnknownFields());
        return out.toByteArray();
    }

    static byte[] encodeTimestamp(Timestamp t) {
        Out out = new Out();
        out.uint64(1, t.getSeconds());
        out.uint64(2, t.getNanos());
        out.unknown(t.getUnknownFields());
        return out.toByteArray();
    }

    /** Protobuf wire writer. {@code uint64} and {@code int32}/{@code int64} share the varint form of the long bits. */
    private static final class Out {
        private final ByteArrayOutputStream buf = new ByteArrayOutputStream();

        void string(int field, String value) {
            if (!value.isEmpty()) {
                bytesAlways(field, value.getBytes(StandardCharsets.UTF_8));
            }
        }

        /** Implicit presence: omitted when zero. An int32 argument is sign-extended, as Go encodes it. */
        void uint64(int field, long value) {
            if (value != 0) {
                varintAlways(field, value);
            }
        }

        void varintAlways(int field, long value) {
            tag(field, 0);
            varint(value);
        }

        void fixed64Always(int field, long bits) {
            tag(field, 1);
            for (int i = 0; i < 8; i++) {
                buf.write((int) (bits >>> (8 * i)) & 0xff);
            }
        }

        void bytesAlways(int field, byte[] value) {
            tag(field, 2);
            varint(value.length);
            buf.writeBytes(value);
        }

        void message(int field, byte[] encoded) {
            bytesAlways(field, encoded);
        }

        void unknown(UnknownFieldSet fields) {
            if (!fields.asMap().isEmpty()) {
                buf.writeBytes(fields.toByteArray());
            }
        }

        private void tag(int field, int wireType) {
            varint(((long) field << 3) | wireType);
        }

        private void varint(long value) {
            while ((value & ~0x7FL) != 0) {
                buf.write((int) ((value & 0x7F) | 0x80));
                value >>>= 7;
            }
            buf.write((int) value);
        }

        byte[] toByteArray() {
            return buf.toByteArray();
        }
    }
}
