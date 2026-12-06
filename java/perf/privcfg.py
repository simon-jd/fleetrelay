"""Private configuration loader.

The path is the argument or FRJ_PERF_PRIVATE. There is no default for any key.
A missing variable, file or key is refused with a message that names the key and never a value.
"""
import json
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "java" / "scripts"))
import labkit

SetupError = labkit.SetupError

PRIVATE_KEYS = (
    "host_marker",
    "other_build_lock",
    "gpu_lock",
    "other_worker_dir",
    "other_container_prefix",
    "accept_lock",
    "checkouts",
    "log_dir",
    "private_words",
)


def private_log_dir(cfg, wp):
    """`<log_dir>/<WP>/`. The directory is taken from the private configuration; there is no default."""
    if not isinstance(wp, str) or not wp or "/" in wp or "\\" in wp or wp in (".", ".."):
        raise SetupError("wp is invalid")
    base = cfg["log_dir"] if isinstance(cfg, dict) else None
    if not isinstance(base, str) or not base:
        raise SetupError("private configuration is missing log_dir")
    return pathlib.Path(base) / wp


def load_private(path_or_none, env):
    """Load the private configuration JSON.

    `path_or_none` wins over FRJ_PERF_PRIVATE. The error names the missing key and does not
    include a path or any value from the file.
    """
    env = os.environ if env is None else env
    path = path_or_none if path_or_none else env.get("FRJ_PERF_PRIVATE")
    if not path:
        raise SetupError("FRJ_PERF_PRIVATE is unset")
    try:
        raw = pathlib.Path(path).read_text()
    except OSError:
        raise SetupError("FRJ_PERF_PRIVATE is missing")
    try:
        data = json.loads(raw)
    except ValueError:
        raise SetupError("FRJ_PERF_PRIVATE is unreadable")
    if not isinstance(data, dict):
        raise SetupError("FRJ_PERF_PRIVATE is unreadable")
    for key in PRIVATE_KEYS:
        if key not in data or data[key] is None:
            raise SetupError(f"private configuration is missing {key}")
    return data
