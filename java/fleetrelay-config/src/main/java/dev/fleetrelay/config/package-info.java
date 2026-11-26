/**
 * Go-compatible configuration for the Java services ({@code env}, {@code required}, {@code envInt} cast to
 * {@code uint32}, device-sim {@code duration}, exact {@code "true"}, {@code os.Getenv}, and the
 * {@code net.Listen} address form). Reads the process environment directly. No Spring types: phase 2 wires a
 * {@link dev.fleetrelay.config.GoConfig} into each service.
 */
package dev.fleetrelay.config;
