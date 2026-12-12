package dev.fleetrelay.controlapi;

import com.github.benmanes.caffeine.cache.Caffeine;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandStatus;
import java.util.EnumSet;
import java.util.List;
import java.util.Objects;
import org.springframework.cache.Cache;
import org.springframework.cache.caffeine.CaffeineCacheManager;

/**
 * Keeps commands whose status has no outgoing transition, filled only from {@code source} reads. ACK_TIMEOUT is not
 * one of them: a late acknowledgement still changes it. The dispatcher writes statuses in its own process, so a write
 * in this process never fills the cache.
 */
final class TerminalCommandCache implements CommandReader {
    static final String ENABLE_PROPERTY = "fleetrelay.control-api.terminal-cache";
    static final String SIZE_PROPERTY = "fleetrelay.control-api.terminal-cache-max-size";
    /** Entries, not bytes: about 1 to 2 MB of ordinary commands (docs/java-port/phase7/P7-2.md). */
    static final int DEFAULT_SIZE = 1024;
    static final String MANAGER_BEAN = "terminalCommandCacheManager";
    static final String CACHE_NAME = "terminalCommands";

    private static final EnumSet<CommandStatus> IMMUTABLE_STATUSES = EnumSet.of(
            CommandStatus.REJECTED, CommandStatus.SUCCEEDED, CommandStatus.FAILED,
            CommandStatus.EXPIRED, CommandStatus.CANCELLED);

    private final CommandReader source;
    private final Cache cache;

    TerminalCommandCache(CommandReader source, CaffeineCacheManager manager) {
        this.source = source;
        this.cache = Objects.requireNonNull(manager.getCache(CACHE_NAME));
    }

    static CaffeineCacheManager manager(String size) {
        long maximumSize;
        try {
            maximumSize = size == null ? DEFAULT_SIZE : Long.parseLong(size);
        } catch (NumberFormatException e) {
            throw new IllegalArgumentException(SIZE_PROPERTY + " must be a positive integer", e);
        }
        if (maximumSize < 1) {
            throw new IllegalArgumentException(SIZE_PROPERTY + " must be a positive integer");
        }
        CaffeineCacheManager manager = new CaffeineCacheManager();
        manager.setAllowNullValues(false);
        // Eviction runs on the thread that fills the cache, so no common-pool thread is added.
        manager.setCaffeine(Caffeine.newBuilder().maximumSize(maximumSize).executor(Runnable::run));
        manager.setCacheNames(List.of(CACHE_NAME));
        return manager;
    }

    @Override
    public Command getCommand(String id) {
        Command hit = cache.get(id, Command.class);
        if (hit != null) {
            return hit;
        }
        Command row = source.getCommand(id);
        if (row != null && IMMUTABLE_STATUSES.contains(row.status())) {
            cache.put(id, row);
        }
        return row;
    }
}
