package dev.fleetrelay.config;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/** The {@code /etc/services} overlay: a file entry replaces Go's builtin table, and a missing file keeps it. */
class ServicesFileTest {

    @Test
    void fileOverridesBuiltinAndAddsNames(@TempDir Path dir) throws Exception {
        Path services = dir.resolve("services");
        Files.writeString(services, """
                # comment
                discard 9/tcp sink null
                http 81/tcp www
                domain 53/udp
                """);
        Map<String, Integer> tcp = ListenAddress.loadTcpServices(services);
        assertThat(ListenAddress.lookupTcpPort(tcp, "discard")).isEqualTo(9);
        assertThat(ListenAddress.lookupTcpPort(tcp, "sink")).isEqualTo(9);
        assertThat(ListenAddress.lookupTcpPort(tcp, "HTTP")).isEqualTo(81);
        assertThat(ListenAddress.lookupTcpPort(tcp, "www")).isEqualTo(81);
        assertThat(ListenAddress.lookupTcpPort(tcp, "https")).isEqualTo(443);
        assertThatThrownBy(() -> ListenAddress.lookupTcpPort(tcp, "domain"))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessage("lookup tcp/domain: unknown port");
    }

    @Test
    void missingFileKeepsTheBuiltinTable(@TempDir Path dir) {
        Map<String, Integer> tcp = ListenAddress.loadTcpServices(dir.resolve("absent"));
        assertThat(ListenAddress.lookupTcpPort(tcp, "http")).isEqualTo(80);
        assertThat(ListenAddress.lookupTcpPort(tcp, "ssh")).isEqualTo(22);
    }
}
