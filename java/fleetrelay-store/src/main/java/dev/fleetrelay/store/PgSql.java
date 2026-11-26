package dev.fleetrelay.store;

import dev.fleetrelay.core.json.GoTime;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Keeps the Go SQL text verbatim: translates pgx's numbered placeholders ({@code $1}, reused freely) to JDBC
 * positional {@code ?} with an expanded argument list, and escapes the jsonb {@code ?} operator as {@code ??}.
 * Store SQL contains no string literals with {@code $} or {@code ?}, so no quoting rules are needed.
 */
final class PgSql {

    private record Compiled(String jdbc, int[] order) {}

    private static final Map<String, Compiled> CACHE = new ConcurrentHashMap<>();

    private final String jdbc;
    private final List<Object> args;

    private PgSql(String jdbc, List<Object> args) {
        this.jdbc = jdbc;
        this.args = args;
    }

    String jdbc() {
        return jdbc;
    }

    List<Object> args() {
        return args;
    }

    /** Bind {@code goArgs} ({@code $1..$n}) to {@code goSql}. */
    static PgSql of(String goSql, Object... goArgs) {
        Compiled c = CACHE.computeIfAbsent(goSql, PgSql::compile);
        List<Object> expanded = new ArrayList<>(c.order.length);
        for (int n : c.order) {
            if (n > goArgs.length) {
                throw new IllegalArgumentException("missing argument $" + n);
            }
            expanded.add(bind(goArgs[n - 1]));
        }
        return new PgSql(c.jdbc, expanded);
    }

    /**
     * pgx encodes {@code time.Time} with microsecond precision by truncation (PostgreSQL would round a longer
     * literal); bind as UTC {@link OffsetDateTime} truncated the same way.
     */
    static Object bind(Object value) {
        if (value instanceof GoTime.Value t) {
            return OffsetDateTime.ofInstant(t.toInstant().truncatedTo(ChronoUnit.MICROS), ZoneOffset.UTC);
        }
        if (value instanceof Instant t) {
            return OffsetDateTime.ofInstant(t.truncatedTo(ChronoUnit.MICROS), ZoneOffset.UTC);
        }
        if (value instanceof Enum<?> e) {
            return e.name();
        }
        return value;
    }

    private static Compiled compile(String sql) {
        StringBuilder out = new StringBuilder(sql.length());
        List<Integer> order = new ArrayList<>();
        for (int i = 0; i < sql.length(); i++) {
            char ch = sql.charAt(i);
            if (ch == '?') {
                out.append("??");
            } else if (ch == '$' && i + 1 < sql.length() && Character.isDigit(sql.charAt(i + 1))) {
                int j = i + 1;
                while (j < sql.length() && Character.isDigit(sql.charAt(j))) {
                    j++;
                }
                order.add(Integer.parseInt(sql.substring(i + 1, j)));
                out.append('?');
                i = j - 1;
            } else {
                out.append(ch);
            }
        }
        return new Compiled(out.toString(), order.stream().mapToInt(Integer::intValue).toArray());
    }
}
