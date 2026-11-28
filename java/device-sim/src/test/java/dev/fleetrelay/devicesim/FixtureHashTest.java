package dev.fleetrelay.devicesim;

import static org.assertj.core.api.Assertions.assertThat;

import java.security.MessageDigest;
import java.util.HexFormat;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;

/**
 * The three fixtures copied from the phase-1 start are byte-identical to it (amendment A2). The digests are recorded in
 * docs/java-port/phase2/P2-8.md. commands.tsv column 1 is one non-deterministic {@code proto.Marshal} sample (F52), so
 * it is pinned here and by {@link JournalFingerprintPinTest} rather than regenerated.
 */
class FixtureHashTest {

    @ParameterizedTest(name = "{0}")
    @CsvSource({
        "journal.json,      045ff6a298125f9b26323b0992658f4b2b45bf082ef688fe6076d4787d893eb8",
        "commands.tsv,      7ebf906cb5a23461c36b56274c7e8a678e012864844689fd51bc70ad70c4d80c",
        "fpgen-main.go.txt, 19616a6521e7e9cb7325c64375aec5f1650154db3f11e30c03c39f944ef60e86",
    })
    void fixtureDigest(String name, String sha256) throws Exception {
        byte[] digest = MessageDigest.getInstance("SHA-256").digest(TestFixtures.fixtureBytes(name));
        assertThat(HexFormat.of().formatHex(digest)).isEqualTo(sha256);
    }
}
