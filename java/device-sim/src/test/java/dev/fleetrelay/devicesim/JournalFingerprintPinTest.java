package dev.fleetrelay.devicesim;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.json.GoJson;
import java.util.List;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/**
 * Amendment A2: commands.tsv column 2 is pinned to the Go-written journal.json. For each row, the fingerprint equals the
 * {@code fingerprint} Go stored for that command id. The journal is read as a plain tree here, independently of the
 * journal codec under test.
 */
class JournalFingerprintPinTest {

    @Test
    void tsvFingerprintsEqualTheGoJournal() {
        JsonNode journal = GoJson.mapper().readTree(TestFixtures.fixtureBytes("journal.json"));
        JsonNode executed = journal.get("executed");
        List<TestFixtures.TsvRow> rows = TestFixtures.commandsTsv();
        assertThat(rows).hasSize(executed.size());
        for (TestFixtures.TsvRow row : rows) {
            String id = row.command().getCommandId();
            assertThat(executed.has(id)).as("journal has %s", id).isTrue();
            assertThat(executed.get(id).get("fingerprint").asString()).as("fingerprint of %s", id)
                    .isEqualTo(row.fingerprint());
        }
    }
}
