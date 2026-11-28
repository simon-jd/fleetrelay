package dev.fleetrelay.devicesim;

import com.fasterxml.jackson.annotation.JsonAutoDetect;
import com.fasterxml.jackson.annotation.JsonAlias;
import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;
import com.fasterxml.jackson.annotation.JsonSetter;
import com.fasterxml.jackson.annotation.Nulls;
import java.util.Objects;
import tools.jackson.databind.annotation.JsonDeserialize;
import tools.jackson.databind.annotation.JsonSerialize;

/**
 * One journal {@code executed} entry, {@code cachedResult} in {@code journal.go}. Go's field order.
 *
 * <p>{@code result} is the numeric {@code AckResult} in a Java {@code int}, not an enum: an enum-typed field would also
 * accept {@code "ACK_RESULT_SUCCEEDED"} and Go rejects that. Absent fields keep the zero value, and JSON {@code null}
 * leaves the field unchanged, as {@code encoding/json} does. Instances are not changed after decoding.
 */
@JsonPropertyOrder({"result", "detail", "fingerprint", "sequence", "lease_epoch"})
@JsonAutoDetect(fieldVisibility = JsonAutoDetect.Visibility.NONE,
        getterVisibility = JsonAutoDetect.Visibility.NONE,
        isGetterVisibility = JsonAutoDetect.Visibility.NONE,
        setterVisibility = JsonAutoDetect.Visibility.NONE,
        creatorVisibility = JsonAutoDetect.Visibility.NONE)
final class CachedResult {

    @JsonProperty("result")
    @JsonAlias("re\u017Fult")
    @JsonSetter(nulls = Nulls.SKIP)
    int result;

    @JsonProperty("detail")
    @JsonSetter(nulls = Nulls.SKIP)
    String detail = "";

    @JsonProperty("fingerprint")
    @JsonSetter(nulls = Nulls.SKIP)
    String fingerprint = "";

    @JsonProperty("sequence")
    @JsonAlias("\u017Fequence")
    @JsonSetter(nulls = Nulls.SKIP)
    @JsonDeserialize(using = GoUint64.Reader.class)
    @JsonSerialize(using = GoUint64.Writer.class)
    long sequence;

    @JsonProperty("lease_epoch")
    @JsonAlias("lea\u017Fe_epoch")
    @JsonSetter(nulls = Nulls.SKIP)
    @JsonDeserialize(using = GoUint64.Reader.class)
    @JsonSerialize(using = GoUint64.Writer.class)
    long leaseEpoch;

    /** The zero value: what Go decodes {@code null} or {@code {}} into. */
    CachedResult() {}

    CachedResult(int result, String detail, String fingerprint, long sequence, long leaseEpoch) {
        this.result = result;
        this.detail = Objects.requireNonNull(detail, "detail");
        this.fingerprint = Objects.requireNonNull(fingerprint, "fingerprint");
        this.sequence = sequence;
        this.leaseEpoch = leaseEpoch;
    }

    int result() {
        return result;
    }

    String detail() {
        return detail;
    }

    String fingerprint() {
        return fingerprint;
    }

    long sequence() {
        return sequence;
    }

    long leaseEpoch() {
        return leaseEpoch;
    }

    @Override
    public boolean equals(Object o) {
        return o instanceof CachedResult other
                && result == other.result
                && detail.equals(other.detail)
                && fingerprint.equals(other.fingerprint)
                && sequence == other.sequence
                && leaseEpoch == other.leaseEpoch;
    }

    @Override
    public int hashCode() {
        return Objects.hash(result, detail, fingerprint, sequence, leaseEpoch);
    }

    @Override
    public String toString() {
        return "CachedResult{result=" + result + ", detail=" + detail + ", fingerprint=" + fingerprint
                + ", sequence=" + Long.toUnsignedString(sequence) + ", leaseEpoch=" + Long.toUnsignedString(leaseEpoch)
                + "}";
    }
}
