package dev.fleetrelay.controlapi;

import dev.fleetrelay.core.model.Command;

/** The single-command lookup used by the authorized query handler. */
@FunctionalInterface
interface CommandReader {
    Command getCommand(String id);
}
