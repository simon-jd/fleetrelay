package dev.fleetrelay.devicesim;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.core.json.GoJson;
import java.io.ByteArrayInputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

class JournalSizeTest {

    @Test
    void oneLookaheadByteRejectsEvenWhitespaceBeyondAValidPrefix() throws Exception {
        byte[] input = new byte[GoJson.JOURNAL_LIMIT + 64];
        Arrays.fill(input, (byte) ' ');
        input[0] = '{';
        input[1] = '}';
        ByteArrayInputStream stream = new ByteArrayInputStream(input);
        byte[] bytes = JournalCodec.readCapped(stream);
        assertThat(stream.available()).isEqualTo(63);
        assertThatThrownBy(() -> JournalCodec.decode(bytes, "sim-1"))
                .isInstanceOf(JournalCodec.InvalidJournal.class)
                .hasMessage("journal exceeds size limit");
    }

    @Test
    void oversizedSnapshotCannotReplaceTheCommittedFile(@TempDir Path dir) throws Exception {
        Path path = Files.writeString(dir.resolve("state.json"), "{}");
        byte[] oversized = new byte[GoJson.JOURNAL_LIMIT + 1];
        assertThatThrownBy(() -> JournalPersist.write(NioJournalDisk.INSTANCE, path, oversized))
                .isInstanceOf(JournalCodec.InvalidJournal.class)
                .hasMessage("journal exceeds size limit");
        assertThat(Files.readString(path)).isEqualTo("{}");
        try (var files = Files.list(dir)) {
            assertThat(files).containsExactly(path);
        }
    }
}
