/**
 * Shared runtime for the Java services: Go context, ticker, and net/http semantics.
 * Production code depends on the JDK and the servlet API, plus the Tomcat connector types used only by
 * {@link dev.fleetrelay.runtime.GoTomcatDefaults} (provided; control-api does not call that class).
 * No Spring, store, config, or contract types.
 */
package dev.fleetrelay.runtime;
