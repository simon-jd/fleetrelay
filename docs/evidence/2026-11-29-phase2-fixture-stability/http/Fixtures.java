import java.nio.file.*;
import com.github.dockerjava.api.model.ExposedPort;
import com.github.dockerjava.api.model.PortBinding;
import com.github.dockerjava.api.model.Ports;
import com.github.dockerjava.api.command.CreateContainerCmd;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.containers.wait.strategy.Wait;
import org.testcontainers.postgresql.PostgreSQLContainer;
import org.testcontainers.utility.DockerImageName;

class Fixtures {
    static void nameAndPublish(CreateContainerCmd cmd, String name, int port) {
        cmd.withName(name);
        cmd.getHostConfig().withPortBindings(new PortBinding(Ports.Binding.bindIp("127.0.0.1"), new ExposedPort(port)));
    }
    public static void main(String[] args) throws Exception {
        String name = args[0];
        if (!name.matches("frj-p213-ns-[a-f0-9]{32}")) throw new IllegalArgumentException("private fixture name");
        Files.writeString(Path.of(args[2]), org.testcontainers.DockerClientFactory.SESSION_ID);
        try (var pg = new PostgreSQLContainer("postgres:17.6-alpine");
             var redis = new GenericContainer<>(DockerImageName.parse("redis:8.2-alpine"))) {
            pg.withLabel("fleetrelay.p213.lap", args[3]).withNetworkMode(name).withCreateContainerCmdModifier(c -> nameAndPublish(c, name+"-pg", 5432));
            redis.withLabel("fleetrelay.p213.lap", args[3]).withNetworkMode(name).withCommand("redis-server","--save","","--appendonly","no")
                    .withExposedPorts(6379).waitingFor(Wait.forLogMessage(".*Ready to accept connections.*", 1))
                    .withCreateContainerCmdModifier(c -> nameAndPublish(c,name+"-redis",6379));
            pg.start();
            redis.start();
            Files.writeString(Path.of(args[1]), pg.getContainerId()+"\n"+redis.getContainerId()+"\n");
            System.in.read();
        }
    }
}
