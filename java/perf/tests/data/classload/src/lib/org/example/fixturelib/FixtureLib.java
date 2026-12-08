package org.example.fixturelib;

/** The fixture's library class, packed in its own jar under lib/ like the services' dependencies. */
public final class FixtureLib {
    private FixtureLib() {
    }

    public static int answer() {
        return 40;
    }
}
