package dev.fleetrelay.testsupport;

/**
 * How a fixture run obtains PostgreSQL. A blank URL is absent. Docker is consulted only when the URL is absent.
 * {@code FLEETRELAY_REQUIRE_INTEGRATION=1} turns the skip into a failure (Go's REQUIRE rule, extended with the
 * container the Java tests already had).
 */
final class FixtureDecision {

    enum Action {
        CONTAINER, EXTERNAL, FAIL, SKIP
    }

    final Action action;
    final String databaseUrl;
    final String message;

    private FixtureDecision(Action action, String databaseUrl, String message) {
        this.action = action;
        this.databaseUrl = databaseUrl;
        this.message = message;
    }

    static FixtureDecision decide(String databaseUrl, boolean dockerAvailable, boolean require) {
        return decide(databaseUrl, dockerAvailable, require, PostgresFixture.FAIL_MESSAGE, PostgresFixture.SKIP_MESSAGE);
    }

    /** Same rule as {@link #decide(String, boolean, boolean)}, with the fixture's own fail and skip text. */
    static FixtureDecision decide(String databaseUrl, boolean dockerAvailable, boolean require, String failMessage,
            String skipMessage) {
        if (databaseUrl != null && !databaseUrl.isBlank()) {
            return new FixtureDecision(Action.EXTERNAL, databaseUrl, null);
        }
        if (dockerAvailable) {
            return new FixtureDecision(Action.CONTAINER, null, null);
        }
        if (require) {
            return new FixtureDecision(Action.FAIL, null, failMessage);
        }
        return new FixtureDecision(Action.SKIP, null, skipMessage);
    }
}
