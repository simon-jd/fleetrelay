/**
 * Open-loop load generator: N device sessions on the gateways' gRPC Connect streams, commands submitted at a fixed
 * arrival rate, and HdrHistogram latencies recorded against the intended send time.
 */
package dev.fleetrelay.loadgen;
