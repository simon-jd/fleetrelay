package dev.fleetrelay.gateway.delivery;

import com.google.protobuf.InvalidProtocolBufferException;
import com.google.protobuf.Struct;
import com.google.protobuf.util.JsonFormat;
import dev.fleetrelay.benchmarks.Fixtures;
import dev.fleetrelay.benchmarks.Sanity;
import dev.fleetrelay.gateway.connect.GoStructText;
import java.nio.charset.StandardCharsets;
import java.util.HexFormat;
import java.util.concurrent.TimeUnit;
import org.openjdk.jmh.annotations.Benchmark;
import org.openjdk.jmh.annotations.BenchmarkMode;
import org.openjdk.jmh.annotations.Fork;
import org.openjdk.jmh.annotations.Level;
import org.openjdk.jmh.annotations.Measurement;
import org.openjdk.jmh.annotations.Mode;
import org.openjdk.jmh.annotations.OutputTimeUnit;
import org.openjdk.jmh.annotations.Param;
import org.openjdk.jmh.annotations.Scope;
import org.openjdk.jmh.annotations.Setup;
import org.openjdk.jmh.annotations.State;
import org.openjdk.jmh.annotations.Warmup;

/**
 * The command payload conversions of the stream gateway, on the production classes:
 * {@code GoPayloadStruct.convert} (JSON to Struct, the gateway's {@code routeMessage} step,
 * cmd/stream-gateway/main.go:273-275) and {@code GoStructText.format} (Struct to the one-line text the gateway writes
 * for telemetry, main.go:157). Both classes live in the stream-gateway boot jar; this class is compiled in the same
 * package against the classes unpacked from that jar (see the module pom), so the package-private converter is called
 * directly and nothing is copied.
 *
 * <p>{@code structToJsonReference} is a library reference row, not a production path: no service serialises a Struct
 * to JSON, so it measures protobuf's own {@code JsonFormat} printer (compact output) on the same Structs, for the
 * "Struct to JSON" direction the phase plan names. Result tables label it as a library reference that is on no
 * service path.
 *
 * <p>Setup checks, once per trial, that the converter reproduces Go's Struct for every committed golden row
 * ({@code payload-golden.tsv}, Go's deterministic encoding), that the formatter reproduces Go's text for every row of
 * {@code struct-text-golden.tsv}, and that the shape's member count and size match {@code shapes.tsv}. The
 * {@code unicode} and {@code numbers} shapes are built from golden rows, one member per row, and every member is
 * compared with that row's Go value. For the reference row it checks that the printer's output is not empty and that
 * {@code GoPayloadStruct.convert} turns it back into the same Struct.
 */
@BenchmarkMode({Mode.Throughput, Mode.AverageTime})
@OutputTimeUnit(TimeUnit.MICROSECONDS)
@Warmup(iterations = 5, time = 1)
@Measurement(iterations = 5, time = 1)
@Fork(3)
public class StructBench {

    /** The library reference printer: protobuf's JSON form of a Struct, without insignificant whitespace. */
    static final JsonFormat.Printer REFERENCE = JsonFormat.printer().omittingInsignificantWhitespace();

    @State(Scope.Benchmark)
    public static class Input {

        @Param({"small", "typical", "64k", "nested", "unicode", "numbers"})
        public String shape;

        String json;
        Struct struct;

        @Setup(Level.Trial)
        public void load() throws InvalidProtocolBufferException {
            Struct[] golden = goldenRows();
            textRows();
            json = Fixtures.payload(shape);
            String[] row = Fixtures.shape(shape);
            Sanity.check(json.getBytes(StandardCharsets.UTF_8).length == Integer.parseInt(row[1]),
                    shape + ": size differs from shapes.tsv");
            struct = GoPayloadStruct.convert(json);
            Sanity.check(struct.getFieldsCount() == Integer.parseInt(row[2]),
                    shape + ": " + struct.getFieldsCount() + " top-level members, shapes.tsv says " + row[2]);
            if (shape.equals("unicode") || shape.equals("numbers")) {
                membersMatchGolden(golden);
            }
            Sanity.check(GoPayloadStruct.convert(json).equals(struct), shape + ": conversion is not repeatable");
            String text = GoStructText.format(struct);
            Sanity.check(text.startsWith("fields:{key:"), shape + ": text form is " + text);
            Sanity.check(text.equals(GoStructText.format(GoPayloadStruct.convert(json))),
                    shape + ": text form is not repeatable");
            String reference = REFERENCE.print(struct);
            Sanity.check(!reference.isEmpty(), shape + ": the reference printer wrote nothing");
            Sanity.check(GoPayloadStruct.convert(reference).equals(struct),
                    shape + ": the reference JSON does not convert back to the same Struct");
        }

        /** Every golden row converts to Go's Struct. Returns the converted rows, in file order. */
        private static Struct[] goldenRows() {
            var rows = Fixtures.tsv("payload-golden.tsv");
            Struct[] out = new Struct[rows.size()];
            for (int i = 0; i < rows.size(); i++) {
                String[] row = rows.get(i);
                Sanity.check(row.length == 3 && row[1].startsWith("json:"), "payload-golden.tsv row " + i);
                Struct want;
                try {
                    want = Struct.parseFrom(HexFormat.of().parseHex(row[2]));
                } catch (InvalidProtocolBufferException e) {
                    throw new IllegalStateException("payload-golden.tsv row " + row[0], e);
                }
                out[i] = GoPayloadStruct.convert(row[1].substring("json:".length()));
                Sanity.check(out[i].equals(want), "GoPayloadStruct differs from Go on golden row " + row[0]);
            }
            return out;
        }

        /** Every text row formats to Go's text. */
        private static void textRows() {
            for (String[] row : Fixtures.tsv("struct-text-golden.tsv")) {
                Sanity.check(row.length == 3, "struct-text-golden.tsv row " + row[0]);
                String got = GoStructText.format(GoPayloadStruct.convert(row[1]));
                Sanity.check(got.equals(row[2]), "GoStructText differs from Go on golden row " + row[0]);
            }
        }

        /** Each member of the shape is one golden row's single value, under the row's id. */
        private void membersMatchGolden(Struct[] golden) {
            var rows = Fixtures.tsv("payload-golden.tsv");
            int matched = 0;
            for (int i = 0; i < rows.size(); i++) {
                String id = rows.get(i)[0];
                if (!struct.containsFields(id)) {
                    continue;
                }
                Sanity.check(golden[i].getFieldsCount() == 1, shape + ": golden row " + id + " is not one member");
                var want = golden[i].getFieldsMap().values().iterator().next();
                Sanity.check(struct.getFieldsOrThrow(id).equals(want), shape + ": member " + id + " differs from Go");
                matched++;
            }
            Sanity.check(matched == struct.getFieldsCount(), shape + ": a member has no golden row");
        }
    }

    @Benchmark
    public Struct jsonToStruct(Input in) {
        return GoPayloadStruct.convert(in.json);
    }

    @Benchmark
    public String structToText(Input in) {
        return GoStructText.format(in.struct);
    }

    /** Library reference only (see the class comment); on no service path. */
    @Benchmark
    public String structToJsonReference(Input in) throws InvalidProtocolBufferException {
        return REFERENCE.print(in.struct);
    }
}
