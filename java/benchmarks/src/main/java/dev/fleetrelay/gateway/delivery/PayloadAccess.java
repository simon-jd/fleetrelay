package dev.fleetrelay.gateway.delivery;

import com.google.protobuf.Struct;

/**
 * Public entry to the package-private {@code GoPayloadStruct} for the fingerprint benchmark, which lives in the device
 * simulator's package: a command's payload Struct is what the gateway builds from the command JSON, so the benchmark
 * builds it the same way. Benchmark-module code only; nothing in a service calls it.
 */
public final class PayloadAccess {

    private PayloadAccess() {}

    public static Struct convert(String json) {
        return GoPayloadStruct.convert(json);
    }
}
