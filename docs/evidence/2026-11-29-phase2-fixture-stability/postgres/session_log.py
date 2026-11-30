"""Extract one instrumented JDBC session from a private PostgreSQL instance's JSON logs."""
from datetime import datetime
import json
import re
import time

# Read the server's configured log directory. File names come from the server itself.
SEGMENTS = """
SELECT json_build_object('name', name, 'contents',
       pg_read_file(current_setting('log_directory') || '/' || name))::text
FROM pg_ls_logdir()
WHERE right(name, 5) = '.json'
ORDER BY name
"""


def executed(row, application, sql):
    return (row.get("application_name") == application
            and re.sub(r"^execute (?:<unnamed>|S_\d+): ", "", row.get("message", "")).split() == sql.split()
            and row["message"].startswith("execute "))


def extract(segments, pid, session, initial_app, first_sql, last_app, last_sql):
    records = {}
    origins = {}
    for segment in segments:
        # The collector may still be writing the last line of the active segment.
        for line in segment["contents"].split("\n")[:-1]:
            row = json.loads(line)
            if row.get("pid") != pid or row.get("session_id") != session:
                continue
            n = row["line_num"]
            if n in records:
                raise ValueError(f"duplicate PostgreSQL session {session} line {n}")
            records[n] = row
            origins[n] = segment["name"]
    ends = [n for n, row in records.items() if executed(row, last_app, last_sql)]
    if not ends:
        return None
    end, = ends
    if set(range(1, end + 1)) - records.keys():
        raise ValueError(f"incomplete PostgreSQL session {session} through line {end}")
    ordered = [records[n] for n in range(1, end + 1)]
    first_execute = next(row for row in ordered if row["message"] != "statement: ")
    if not executed(first_execute, initial_app, first_sql):
        raise ValueError(f"missing PostgreSQL calibration for session {session}")
    return ordered, [origins[n] for n in range(1, end + 1)]


def capture(query, trace):
    first = json.loads(trace["clock_probe"]["activity"]["output"])
    last = json.loads(trace["batches"][-1]["activity"]["output"])
    pid = first["pid"]
    if last["pid"] != pid:
        raise ValueError("calibration and final claim used different backends")
    epoch = int(datetime.fromisoformat(last["backend_start"]).timestamp())
    session = f"{epoch:x}.{pid:x}"
    deadline = time.monotonic() + 3
    while True:
        segments = (json.loads(value) for value in query(SEGMENTS))
        result = extract(segments, pid, session, first["app"], first["query"], last["app"], last["query"])
        if result is not None:
            trace["backend_log"], trace["backend_log_files"] = result
            return
        if time.monotonic() >= deadline:
            raise TimeoutError(f"missing final execute of PostgreSQL session {session}")
        time.sleep(.01)
