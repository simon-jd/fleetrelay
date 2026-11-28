package dev.fleetrelay.devicesim;

import com.fasterxml.jackson.annotation.JsonAutoDetect;
import com.fasterxml.jackson.annotation.JsonAlias;
import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;
import com.fasterxml.jackson.annotation.JsonSetter;
import com.fasterxml.jackson.annotation.Nulls;
import java.util.HashMap;
import java.util.Map;
import tools.jackson.databind.annotation.JsonDeserialize;
import tools.jackson.databind.annotation.JsonSerialize;

/**
 * The journal file, {@code journalSnapshot} in {@code journal.go}, in Go's field order.
 *
 * <p>Decoding updates a prefilled instance ({@link #prefilled}): version 1, the device id, zero fences and an empty
 * {@code executed} map. Absent fields keep those values and JSON {@code null} on a scalar leaves it unchanged, which is
 * Go's {@code Decode} into a prefilled struct. {@code executed} is read only by {@link ExecutedCodec}. Every
 * {@code executed} member is unioned into the map (Go's second decode into a non-nil map keeps earlier keys and
 * replaces repeated ones), and {@code "executed": null} stores {@code null}, which validation rejects. There is no
 * {@code @JsonMerge}: a repeated id never deep-merges into the earlier entry.
 *
 * <p>Names match case-insensitively, as in Go. Go folds names with Unicode simple folding, whose only orbits that
 * contain ASCII letters are {S, s, U+017F} and {K, k, U+212A}. No field has a {@code k}, so the {@code @JsonAlias}
 * spellings with U+017F (long s) in place of each {@code s} make Java match exactly the names Go matches.
 */
@JsonPropertyOrder({"version", "device_id", "last_sequence", "lease_epoch", "simulated_effects", "executed"})
@JsonAutoDetect(fieldVisibility = JsonAutoDetect.Visibility.NONE,
        getterVisibility = JsonAutoDetect.Visibility.NONE,
        isGetterVisibility = JsonAutoDetect.Visibility.NONE,
        setterVisibility = JsonAutoDetect.Visibility.NONE,
        creatorVisibility = JsonAutoDetect.Visibility.NONE)
final class JournalFile {

    @JsonProperty("version")
    @JsonAlias("ver\u017Fion")
    @JsonSetter(nulls = Nulls.SKIP)
    int version;

    @JsonProperty("device_id")
    @JsonSetter(nulls = Nulls.SKIP)
    String deviceId = "";

    @JsonProperty("last_sequence")
    @JsonAlias({"la\u017Ft_sequence", "last_\u017Fequence", "la\u017Ft_\u017Fequence"})
    @JsonSetter(nulls = Nulls.SKIP)
    @JsonDeserialize(using = GoUint64.Reader.class)
    @JsonSerialize(using = GoUint64.Writer.class)
    long lastSequence;

    @JsonProperty("lease_epoch")
    @JsonAlias("lea\u017Fe_epoch")
    @JsonSetter(nulls = Nulls.SKIP)
    @JsonDeserialize(using = GoUint64.Reader.class)
    @JsonSerialize(using = GoUint64.Writer.class)
    long leaseEpoch;

    @JsonProperty("simulated_effects")
    @JsonAlias({"\u017Fimulated_effects", "simulated_effect\u017F", "\u017Fimulated_effect\u017F"})
    @JsonSetter(nulls = Nulls.SKIP)
    @JsonDeserialize(using = GoUint64.Reader.class)
    @JsonSerialize(using = GoUint64.Writer.class)
    long simulatedEffects;

    private Map<String, CachedResult> executed;

    JournalFile() {}

    /** The state {@code openDeviceState} decodes into: version 1, this device, empty {@code executed}. */
    static JournalFile prefilled(String deviceId) {
        JournalFile f = new JournalFile();
        f.version = 1;
        f.deviceId = deviceId;
        f.executed = new HashMap<>();
        return f;
    }

    /** Written sorted by unsigned UTF-8 key bytes, which is Go's map key order. */
    @JsonProperty("executed")
    @JsonSerialize(using = ExecutedCodec.Writer.class)
    Map<String, CachedResult> executed() {
        return executed;
    }

    /** One {@code executed} member, already decoded by {@link ExecutedCodec} into a fresh map. */
    @JsonProperty("executed")
    @JsonDeserialize(using = ExecutedCodec.class)
    void unionExecuted(Map<String, CachedResult> member) {
        if (member == null) {
            executed = null;
            return;
        }
        if (executed == null) {
            executed = new HashMap<>();
        }
        executed.putAll(member);
    }

    void replaceExecuted(Map<String, CachedResult> map) {
        executed = map;
    }
}
