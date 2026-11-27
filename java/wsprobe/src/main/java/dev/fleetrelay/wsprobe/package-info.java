/**
 * End-to-end WebSocket probe, the Java port of {@code tests/e2e/wsprobe/main.go}.
 *
 * <p>Dials {@code ws://127.0.0.1:13000/ws} with {@code Origin: http://localhost:3000} and a 30 second
 * deadline, unless {@code WSPROBE_URL} is set to a non-empty URL. Go has no such variable; an unset or
 * empty value keeps Go's URL. The variable exists so a live run can target a gateway on a dynamic port.
 */
package dev.fleetrelay.wsprobe;
