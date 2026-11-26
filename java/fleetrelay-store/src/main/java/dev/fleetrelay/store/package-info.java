/**
 * PostgreSQL implementation of {@link dev.fleetrelay.core.Store} ({@link dev.fleetrelay.store.PostgresStore}) on
 * Spring {@code JdbcClient} and HikariCP, with every SQL statement ported verbatim from
 * {@code internal/control/postgres/store.go} and {@code outbox.go}, plus
 * {@link dev.fleetrelay.store.DispatcherLeadership} (session advisory lock on a dedicated connection). The schema
 * comes only from {@code migrations/}; nothing here creates tables.
 */
package dev.fleetrelay.store;
