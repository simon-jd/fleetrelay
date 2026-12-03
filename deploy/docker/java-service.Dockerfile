# Java counterpart of go-service.Dockerfile. Build context: repository root.
#   docker build -f deploy/docker/java-service.Dockerfile --build-arg SERVICE=stream-gateway -t fleetrelay-java-stream-gateway:candidate .
# scripts/build-docker-lab.py --image-set java runs exactly this for every lab service.
# SERVICE is a Maven module under java/ that produces exactly one Spring Boot executable jar
# (one spring-boot:repackage execution). Maven's default name is java/<SERVICE>/target/<SERVICE>-<version>.jar.
# This reactor sets finalName to the artifactId, so the file is java/<SERVICE>/target/<SERVICE>.jar instead.
# The copy below accepts whichever single *.jar the module emitted. A second repackage execution is a bug:
# it runs the goal twice, and *.jar.original is not a *.jar so it does not count.
# MAVEN_ARGS adds flags, e.g. "-Pspike" for the phase-0 spike module, which is outside the default reactor.
# MAVEN_CACHE_ID is the BuildKit cache id for the wrapper distribution and the local repository. The default
# fleetrelay-java-m2 is what the lab builds use (they pass no cache argument). An empty-cache build passes a fresh id.
# The build stage installs unzip so the wrapper downloads the .zip and checks distributionSha256Sum. Without unzip the
# wrapper falls back to the .tar.gz, and that check (the .zip digest) fails.
#
# Runtime contract (matches tests/docker/compose.yml): read-only root fs, only /tmp writable (tmpfs, mounted noexec),
# all caps dropped, no-new-privileges, 1 CPU / 256 MiB / 128 pids. Compose adds
# `wget -q -O /dev/null http://127.0.0.1:PORT/readyz` on the HTTP services. Those images leave Healthcheck unset.
# Only the device-sim image has a HEALTHCHECK: healthy after the first accepted session writes
# /tmp/fleetrelay-device-sim.ready. SERVICE selects that stage (control-api, dispatcher, stream-gateway, device-sim,
# spike). The global ARG is what `FROM final-${SERVICE}` reads; the lab and the spike build pass SERVICE and nothing else.
ARG JAVA_VERSION=25
ARG SERVICE

FROM eclipse-temurin:${JAVA_VERSION}-jdk AS build
ARG SERVICE
ARG MAVEN_ARGS=""
ARG MAVEN_CACHE_ID=fleetrelay-java-m2
RUN apt-get update && apt-get install -y --no-install-recommends unzip && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY api/ api/
COPY java/ java/
# The cache mount keeps ~/.m2 across builds; it is not part of any layer. "locked" serialises the parallel lab builds,
# because concurrent Maven processes must not write one local repository. The id is MAVEN_CACHE_ID (default above).
RUN --mount=type=cache,id=${MAVEN_CACHE_ID},target=/root/.m2,sharing=locked \
    test -n "${SERVICE}" \
 && chmod +x java/mvnw \
 && java/mvnw -f java/pom.xml -B -q ${MAVEN_ARGS} -pl "${SERVICE}" -am package -DskipTests \
 && set -- $(find "java/${SERVICE}/target" -maxdepth 1 -type f -name '*.jar') \
 && test "$#" -eq 1 \
 && cp "$1" /src/app.jar \
 && java -Djarmode=tools -jar /src/app.jar extract --layers --destination /src/extracted
# Netty's epoll transport ships its JNI library inside netty-transport-native-epoll-<version>-linux-<arch>.jar. At run
# time Netty first tries System.loadLibrary (java.library.path) and only then unpacks the library into java.io.tmpdir;
# the lab's /tmp is noexec, so that fallback fails and Netty silently runs on NIO. Unpack it here instead; the runtime
# stage puts it in /app/native on java.library.path. Modules without Netty epoll get an empty /app/native.
RUN set -eu; \
    mkdir -p /src/native /src/native-jars; \
    for jar in /src/extracted/*/lib/netty-transport-native-epoll-*-linux-*.jar; do \
      [ -e "$jar" ] || continue; \
      (cd /src/native-jars && jar xf "$jar"); \
    done; \
    find /src/native-jars -name 'libnetty_transport_native_epoll_*.so' -exec cp {} /src/native/ \; ; \
    find /src/native -name 'libnetty_transport_native_epoll_*.so' -exec chmod 755 {} \; ; \
    ls -l /src/native

FROM eclipse-temurin:${JAVA_VERSION}-jre AS runtime
# The user and group must be named fleetrelay: scripts/verify-docker-lab.py asserts Config.User == "fleetrelay",
# exactly as for the Go image (go-service.Dockerfile). uid 100 / gid 101 are what the Go images get from alpine's
# adduser -S, so the device-sim journal volume (/var/lib/fleetrelay) stays writable when a lab run swaps a Go image
# for a Java one.
RUN apt-get update \
 && apt-get install -y --no-install-recommends wget \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 101 fleetrelay \
 && useradd --system --uid 100 --gid 101 --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin fleetrelay \
 && mkdir -p /var/lib/fleetrelay /app \
 && chown fleetrelay:fleetrelay /var/lib/fleetrelay
WORKDIR /app
COPY --from=build /src/native/ /app/native/
# Least to most frequently changing, so a code change only rebuilds the last layer.
COPY --from=build /src/extracted/dependencies/ ./
COPY --from=build /src/extracted/spring-boot-loader/ ./
COPY --from=build /src/extracted/snapshot-dependencies/ ./
COPY --from=build /src/extracted/application/ ./
# JVM sizing caps for a 256 MiB / 1 CPU container; measured in docs/evidence/2026-11-25-java-spike (ADR-020).
# No GC selector here: with 1 CPU (or under 1792 MiB) the JVM's ergonomics already picks Serial. JDK_JAVA_OPTIONS
# supplies the only selector. A selector in both JAVA_TOOL_OPTIONS and JDK_JAVA_OPTIONS aborts with
# "Multiple garbage collectors selected". @argfiles are not supported in JDK_JAVA_OPTIONS. Replacing
# JAVA_TOOL_OPTIONS drops every cap below.
ENV JAVA_TOOL_OPTIONS="-XX:MaxRAMPercentage=50 -XX:InitialRAMPercentage=25 -Xss512k -XX:MaxDirectMemorySize=32m -XX:ReservedCodeCacheSize=48m -XX:MaxMetaspaceSize=128m -XX:+ExitOnOutOfMemoryError -XX:ErrorFile=/tmp/hs_err_pid%p.log -Djava.io.tmpdir=/tmp"
USER fleetrelay
# java.library.path=/app/native lets Netty load the pre-unpacked epoll library from the read-only image (see the build
# stage); it sits here, not in JAVA_TOOL_OPTIONS, so a variant that replaces those options keeps epoll.
# --enable-native-access allows that System.loadLibrary call instead of warning on every start.
ENTRYPOINT ["java", "--enable-native-access=ALL-UNNAMED", "-Djava.library.path=/app/native", "-jar", "/app/app.jar"]

# Same runtime configuration as above. No HEALTHCHECK instruction: `docker image inspect` Healthcheck stays null
# (`HEALTHCHECK NONE` would set a value, which these images must not have).
FROM runtime AS final-control-api
FROM runtime AS final-dispatcher
FROM runtime AS final-stream-gateway
FROM runtime AS final-spike

# device-sim only. The marker is a JVM system property, not an environment variable. /tmp is the lab's only writable
# path (tmpfs, noexec). start-period covers a cold JVM on 1 CPU / 256 MiB plus gateway start; start-interval is short
# so `compose up --wait` returns when the marker appears. Failures inside the start period do not count as unhealthy.
FROM runtime AS final-device-sim
ENTRYPOINT ["java", "--enable-native-access=ALL-UNNAMED", "-Djava.library.path=/app/native", "-Dfleetrelay.devicesim.readyFile=/tmp/fleetrelay-device-sim.ready", "-jar", "/app/app.jar"]
HEALTHCHECK --interval=10s --timeout=3s --start-period=120s --start-interval=1s --retries=10 \
    CMD ["test", "-f", "/tmp/fleetrelay-device-sim.ready"]

FROM final-${SERVICE}
