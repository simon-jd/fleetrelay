/**
 * Shared PostgreSQL fixture for integration tests. Owns the {@code postgres:17.6-alpine} container (or the optional
 * {@code FLEETRELAY_TEST_DATABASE_URL} fallback), migration apply, and per-test schema create/drop. Does not depend
 * on the store: callers open their own pool from {@link dev.fleetrelay.testsupport.PostgresFixture#dsn}.
 */
package dev.fleetrelay.testsupport;
