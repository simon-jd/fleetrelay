These files were recorded with `java -XX:+PrintFlagsFinal -version` on OpenJDK 25.0.5.1
with the JAVA_TOOL_OPTIONS of `deploy/docker/java-service.Dockerfile`, plus the one appended
option named by each `gen-*.txt` file.

`image-jto.txt` is that JAVA_TOOL_OPTIONS string. `image.txt` is the image-only run.
`gen-xmx1g.txt` appends `-Xmx1g`. `gen-xss1m.txt` appends `-Xss1m`.
`gen-no-exit-on-oom.txt` appends `-XX:-ExitOnOutOfMemoryError`.
`gen-max-direct-1g.txt` appends `-XX:MaxDirectMemorySize=1g`.
`gen-max-metaspace-1g.txt` appends `-XX:MaxMetaspaceSize=1g`.

The `limited-*.txt` files were recorded the same way inside a container with the control-api
service limits of the lab stack (`--memory 268435456 --cpus 1 --cpuset-cpus 0-1`).
`limited-image.txt` is the image-only run. `limited-gen-no-container-support.txt` appends
`-XX:-UseContainerSupport`, which leaves the caps unchanged without limits but lifts MaxHeapSize
and MaxRAM to host values inside them. `limited-gen-property.txt` appends `-Dfrj.selftest=appended`.
`gen-no-container-support.txt` appends `-XX:-UseContainerSupport` without container limits
(recorded in the control-api Java image, OpenJDK 25.0.5.1+2).
