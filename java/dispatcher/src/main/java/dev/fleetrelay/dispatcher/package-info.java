/**
 * Dispatcher service: outbox publication, the retry scan, and advisory-lock leadership.
 * HTTP is a single servlet behind {@link dev.fleetrelay.runtime.GoMuxFilter}. The embedded
 * web server is started by this process; Spring's web application type stays {@code none}.
 */
package dev.fleetrelay.dispatcher;
