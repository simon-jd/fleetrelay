package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariDataSource;
import java.sql.Connection;
import java.sql.ResultSet;
import java.sql.Statement;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

/** What {@link PostgresStore#open} hands to Hikari and the server for connection-string values pgx accepts. */
class PoolSettingsIT {

    private PostgresTestSupport pg;
    private PostgresStore store;

    @AfterEach
    void shut() {
        if (store != null) {
            ((HikariDataSource) store.dataSource()).close();
        }
        if (pg != null) {
            pg.close();
        }
    }

    /** pgxpool accepts a negative pool_min_conns (pool.go:380-386); Hikari would refuse a negative minimum idle. */
    @Test
    void negativePoolMinConnsOpensWithNoIdleFloor() throws Exception {
        pg = PostgresTestSupport.create();
        store = PostgresStore.open(pg.dsn + "&pool_min_conns=-1");
        assertThat(((HikariDataSource) store.dataSource()).getMinimumIdle()).isZero();
        assertThat(setting("select 1")).isEqualTo("1");
    }

    /**
     * pgx sends no application_name when none is set, so the server keeps its default (empty); the driver would
     * otherwise report its own name. A set value reaches the server.
     */
    @Test
    void applicationNameMatchesPgx() throws Exception {
        pg = PostgresTestSupport.create();
        store = PostgresStore.open(pg.dsn);
        assertThat(setting("show application_name")).isEmpty();
        ((HikariDataSource) store.dataSource()).close();
        store = PostgresStore.open(pg.dsn + "&application_name=fleet-dispatcher");
        assertThat(setting("show application_name")).isEqualTo("fleet-dispatcher");
    }

    /** pgconn sends each runtime parameter as is; backslash and white space survive the server's options split. */
    @Test
    void runtimeParameterValueReachesTheServerUnchanged() throws Exception {
        pg = PostgresTestSupport.create();
        store = PostgresStore.open(pg.dsn + "&fleetrelay.p=a%5Cb%09c%20d&statement_timeout=4321"
                + "&options=-c%20statement_timeout%3D1");
        assertThat(setting("select current_setting('fleetrelay.p')")).isEqualTo("a\\b\tc d");
        // An explicit parameter overrides a -c inside options, as for separate startup parameters.
        assertThat(setting("show statement_timeout")).isEqualTo("4321ms");
    }

    private String setting(String sql) throws Exception {
        try (Connection c = store.dataSource().getConnection(); Statement s = c.createStatement();
                ResultSet r = s.executeQuery(sql)) {
            assertThat(r.next()).isTrue();
            return r.getString(1);
        }
    }
}
