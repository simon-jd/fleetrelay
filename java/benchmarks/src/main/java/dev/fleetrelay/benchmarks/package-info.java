/**
 * JMH micro-benchmarks of production classes: the Outbound queue under contention, GoMuxFilter per request, and the
 * instrument's controls. The Struct and fingerprint benchmarks live in the packages of the classes they measure
 * ({@code dev.fleetrelay.gateway.delivery}, {@code dev.fleetrelay.devicesim}), compiled against the classes unpacked
 * from the stream-gateway and device-sim jars. {@code java/benchmarks/run} runs the executable jar.
 */
package dev.fleetrelay.benchmarks;
