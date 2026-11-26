/**
 * Shared fixtures for integration tests. PostgreSQL ({@code postgres:17.6-alpine} or
 * {@code FLEETRELAY_TEST_DATABASE_URL}) and Redis (the image tag in {@code tests/integration/compose.yml}, or
 * {@code FLEETRELAY_TEST_REDIS_ADDR}), plus the process and TCP helpers the phase-2 suites share. Does not depend
 * on the store: callers open their own pool from {@link dev.fleetrelay.testsupport.PostgresFixture#dsn}.
 */
package dev.fleetrelay.testsupport;
