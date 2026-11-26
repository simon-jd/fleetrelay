package dev.fleetrelay.testsupport;

import static org.assertj.core.api.Assertions.assertThat;

import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermission;
import java.util.Set;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/** FLEETRELAY_GO_BIN_DIR wins, and a missing directory is built once under the file lock. */
class GoBinariesTest {

    @Test
    void configuredDirectorySkipsTheBuild(@TempDir Path root) {
        Path given = Path.of("/tmp/fleetrelay-go-bin-configured");
        assertThat(GoBinaries.resolve(given.toString(), root, root.resolve("build/go-bin"))).isEqualTo(given);
        assertThat(GoBinaries.resolve("  " + given + "  ", root, null)).isEqualTo(given);
    }

    @Test
    void buildRunsOnceUnderTheLock(@TempDir Path root) throws Exception {
        Path script = root.resolve("java/scripts/go-bin");
        Files.createDirectories(script.getParent());
        Files.writeString(script, """
                #!/bin/sh
                out=
                while [ $# -gt 0 ]; do
                  if [ "$1" = "--out" ]; then
                    out=$2
                    shift 2
                  else
                    shift
                  fi
                done
                mkdir -p "$out"
                printf 'x\\n' >> "$out/runs"
                sleep 0.3
                for n in control-api dispatcher stream-gateway device-sim wsprobe; do
                  printf '#!/bin/sh\\nexit 0\\n' > "$out/$n"
                  chmod +x "$out/$n"
                done
                """);
        Files.setPosixFilePermissions(script, Set.of(PosixFilePermission.OWNER_READ, PosixFilePermission.OWNER_WRITE,
                PosixFilePermission.OWNER_EXECUTE));
        Path out = root.resolve("build/go-bin");
        CountDownLatch go = new CountDownLatch(1);
        ExecutorService pool = Executors.newFixedThreadPool(2);
        try {
            Future<?> first = pool.submit(() -> {
                go.await();
                return GoBinaries.resolve(null, root, out);
            });
            Future<?> second = pool.submit(() -> {
                go.await();
                return GoBinaries.resolve("  ", root, out);
            });
            go.countDown();
            assertThat(first.get()).isEqualTo(out.toAbsolutePath().normalize());
            assertThat(second.get()).isEqualTo(out.toAbsolutePath().normalize());
        } finally {
            pool.shutdownNow();
        }
        assertThat(Files.readString(out.resolve("runs"))).isEqualTo("x\n");
        assertThat(GoBinaries.built(out)).isTrue();
    }
}
