"""Measurement stack runner: cpuset plans, preregistered overrides, and compose lifecycle.

Attempts use labkit (runner "perf", run file run.json, directory build/perf/<label>/). The host lab lock is held
for the whole run, cleanup included. JVM options are appended to the image's own JAVA_TOOL_OPTIONS; a compose
environment entry replaces that variable as a whole, so the generated value is the image value, one space, and
the appended options.
"""
import contextlib
import copy
import fcntl
import hashlib
import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "java" / "scripts"))
import labkit

SetupError = labkit.SetupError
CheckFailed = labkit.CheckFailed

COMPOSE_BASE = "tests/docker/compose.yml"
COMPOSE_PERF = "java/perf/compose.perf.yml"
CPU_PERIOD_US = 100_000
FORBIDDEN_DIRECT = ("JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS")
APP_SERVICES = ("control-api", "gateway-a", "gateway-b", "dispatcher")
DEVICE_SERVICES = ("device-1", "device-2", "device-3", "device-4")
STACK_SERVICES = (
    "postgres",
    "redis",
    "migrate",
    "control-api",
    "dispatcher",
    "gateway-a",
    "gateway-b",
    "device-1",
    "device-2",
    "device-3",
    "device-4",
)
READYZ = {"control-api": 8080, "gateway-a": 8081, "gateway-b": 8081, "dispatcher": 8082}
# migrate is a one-shot dependency of the long-running services. `up -d --wait` lists only those,
# so an exited migrate does not fail --wait. Compose still starts it from depends_on.
LONG_RUNNING_SERVICES = tuple(service for service in STACK_SERVICES if service != "migrate")
# dispatcher_mem_limit_mib and gateway_cpus were added by P5-1 (scope 4); pids_limit by P5-15 (scope 1).
OVERRIDE_KEYS = ("gateway_mem_limit_mib", "control_api_mem_limit_mib", "control_api_cpus", "cpuset_plan",
                 "java_opts_append", "dispatcher_mem_limit_mib", "gateway_cpus", "pids_limit", "jvm_settings",
                 "thread_prefixes", "expect")
VARIANT_KEYS = ("gateway_mem_limit_mib", "control_api_mem_limit_mib", "control_api_cpus", "cpuset_plan", "image_set",
                "dispatcher_mem_limit_mib", "gateway_cpus")
# The flat override keys (not java_opts_append). control_api_mem_limit_mib was added by P4-16 (P4-5 AM1 item 1).
FLAT_OVERRIDE_KEYS = ("gateway_mem_limit_mib", "control_api_mem_limit_mib", "control_api_cpus", "cpuset_plan",
                      "dispatcher_mem_limit_mib", "gateway_cpus", "pids_limit", "thread_prefixes", "expect",
                      "jvm_settings")
# P5-15 scope 1: pids_limit applies one value to every application service (APP_SERVICES) and is checked against
# HostConfig.PidsLimit and the cgroup's pids.max. Both variants of a comparison carry the same value: it is never a
# variant key.
PIDS_LIMIT_MIN, PIDS_LIMIT_MAX = 128, 65536
NEVER_VARIANT_KEYS = ("pids_limit", "thread_prefixes", "expect", "jvm_settings")
# P5-15 scope 2: a multi-service JVM option group, java_opts_append[<service>,<service>,...]: two or more distinct
# application services, named in sorted order without spaces (the one canonical spelling; another order is refused,
# not reordered). Each variant's value is one string, the whole java_opts_append entry of every named service (as the
# single-service key java_opts_append.<service> is for its one service), or a mapping naming exactly the group's
# services with each one's entry (item 2a); java/perf/variants.py expand_java_opts is the one parser.
GROUP_KEY_PREFIX = "java_opts_append["
# Fields a prereg.json cell may carry (P4-16). fingerprint and image_ids stay top-level.
CELL_FIELDS = ("parameters", "overrides", "limits", "cpusets")
# P5-1 scope 2: a cell may also carry its own comparison (kind, variant key and the two variant values), so one
# prereg.json holds the variant cells of an experiment and their A/A calibration cell. Phase-4 cells carry none.
CELL_VARIANT_FIELDS = ("kind", "variant_key", "variants")
# Phase-4 counted labels. Phase-5 to phase-7 labels follow labkit.manifest_required (one rule, P5-1 scope 1b).
COUNTED_LABEL_PREFIXES = ("p4-4-", "p4-5-", "p4-7-")
ALWAYS_CAPS = ("MaxHeapSize", "InitialHeapSize", "MinHeapSize", "MaxRAM", "ThreadStackSize")
# java-aa (P5-1 scope 2): the A/A calibration of a Java-only variant, which may carry java_opts_append (the
# variant's own options, equal on both halves); aa keeps refusing it.
KINDS = ("go-vs-java", "java-only", "aa", "java-aa")
JAVA_KINDS = ("java-only", "java-aa")
_PAIR_OTHER = {"go": "java", "java": "go", "A": "B", "B": "A"}
PREREG_FIELDS = ("fingerprint", "image_ids", "cpusets", "limits", "overrides", "parameters")
SERVICE_IMAGE = {
    "control-api": "control-api",
    "dispatcher": "dispatcher",
    "gateway-a": "stream-gateway",
    "gateway-b": "stream-gateway",
    "device-1": "device-sim",
    "device-2": "device-sim",
    "device-3": "device-sim",
    "device-4": "device-sim",
}
# Allowed keys in a hand-written override. JAVA_TOOL_OPTIONS is never one of them: perfkit generates it.
HAND_SERVICE_KEYS = {
    "gateway-a": {"mem_limit"},
    "gateway-b": {"mem_limit"},
    "control-api": {"cpus", "cpuset", "mem_limit"},
}
X_PREFIXES = ("-Xss", "-Xmx", "-Xms")

LAB_CPUSETS = {
    "control-api": "0-1",
    "dispatcher": "2-3",
    "gateway-a": "4-5",
    "gateway-b": "6-7",
    "postgres": "8-11",
    "migrate": "8-11",
    "redis": "12-13",
    "device-1": "16",
    "device-2": "17",
    "device-3": "18",
    "device-4": "19",
}
PLANS = {
    "lab": dict(LAB_CPUSETS),
    "control-api-2cpu": dict(LAB_CPUSETS, **{"control-api": "0-1,14-15"}),
    # P5-1 scope 4, used only with gateway_cpus 2: the lab plan's free set is 14-15 (one performance core), and each
    # gateway gets one of its logical CPUs next to its own core. CPUs 20-31 stay with the load generators and the
    # runner.
    "gateways-2cpu": dict(LAB_CPUSETS, **{"gateway-a": "4-5,14", "gateway-b": "6-7,15"}),
}
# gateway_cpus value -> the cpuset plan it runs with. As a variant key gateway_cpus carries its plan along.
GATEWAY_CPU_PLANS = {1: "lab", 2: "gateways-2cpu"}


class _Missing:
    def __repr__(self):
        return "missing"


MISSING = _Missing()


# --- small parsers (no PyYAML) ----------------------------------------------------------------------------------

def _split_flow(text):
    parts, buf, quote = [], [], None
    for ch in text:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch == ",":
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return parts


def parse_scalar(text):
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return text[1:-1]
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [parse_scalar(part) for part in _split_flow(inner)]
    if text in ("true", "True"):
        return True
    if text in ("false", "False"):
        return False
    if text in ("null", "~", ""):
        return None
    if text.isdigit() or (text.startswith("-") and text[1:].isdigit()):
        return int(text)
    return text


def load_mapping(text):
    """A JSON object, or a nested mapping in the small YAML subset these files use."""
    stripped = text.strip()
    if stripped.startswith("{"):
        data = json.loads(stripped)
        if not isinstance(data, dict):
            raise SetupError("override must be a mapping")
        return data
    lines = []
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw.startswith("\t") or "\t" in raw:
            raise SetupError("override YAML must not use tabs")
        indent = len(raw) - len(raw.lstrip(" "))
        lines.append((indent, raw.strip()))

    def block(index, indent):
        mapping = {}
        while index < len(lines):
            ind, row = lines[index]
            if ind < indent:
                break
            if ind > indent:
                raise SetupError(f"unexpected indent in override: {row}")
            if ":" not in row:
                raise SetupError(f"expected a key in override: {row}")
            key, _, rest = row.partition(":")
            key, rest = key.strip(), rest.strip()
            index += 1
            if rest == "" and index < len(lines) and lines[index][0] > ind:
                child, index = block(index, lines[index][0])
                mapping[key] = child
            elif rest == "":
                mapping[key] = None
            else:
                mapping[key] = parse_scalar(rest)
        return mapping, index

    parsed, index = block(0, lines[0][0] if lines else 0)
    if index != len(lines):
        raise SetupError("override YAML was not fully parsed")
    return parsed


def cpu_set(text):
    """The CPUs named by a cpuset string. "0-1" and "0,1" are the same set."""
    if text is None:
        return frozenset()
    raw = str(text).strip()
    if raw == "":
        return frozenset()
    found = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            left, right = part.split("-", 1)
            lo, hi = int(left), int(right)
            if hi < lo:
                raise SetupError(f"cpuset range {part} is empty")
            found.update(range(lo, hi + 1))
        else:
            found.add(int(part))
    return frozenset(found)


def option_name(token):
    """Canonical name of a JVM option, or None when the token is not one this check compares.

    -XX:+Foo, -XX:-Foo and -XX:Foo=... all name -XX:Foo. -Dkey=value names -Dkey.
    -Xss, -Xmx and -Xms name that prefix.
    """
    if token.startswith("-XX:"):
        body = token[4:]
        if body[:1] in "+-":
            body = body[1:]
        body = body.split("=", 1)[0]
        return "-XX:" + body if body else None
    if token.startswith("-D") and len(token) > 2:
        name = token[2:].split("=", 1)[0]
        return "-D" + name if name else None
    for prefix in X_PREFIXES:
        if token.startswith(prefix):
            return prefix
    return None


def nano_cpus_of(cpus):
    if cpus is None:
        return 0
    return int(round(float(cpus) * 1_000_000_000))


def memory_bytes(value):
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        raise SetupError(f"memory limit {value!r} is not a size")
    if isinstance(value, int):
        return value
    return int(str(value).strip())


def expected_cpu_max(nano):
    """cgroup v2 cpu.max for Docker's default 100 ms period. Unlimited is "max 100000"."""
    nano = int(nano or 0)
    if nano <= 0:
        return f"max {CPU_PERIOD_US}"
    quota = nano * CPU_PERIOD_US // 1_000_000_000
    return f"{quota} {CPU_PERIOD_US}"


def expected_memory_max(memory):
    memory = int(memory or 0)
    if memory <= 0:
        return "max"
    return str(memory)


def limits_of(service_config):
    """Expected HostConfig and cgroup limits from one service of `docker compose config`."""
    cpus = service_config.get("cpus")
    pids = service_config.get("pids_limit")
    return {
        "cpuset": service_config.get("cpuset") or "",
        "nano_cpus": nano_cpus_of(cpus) if cpus is not None else 0,
        "memory": memory_bytes(service_config.get("mem_limit")),
        "pids_limit": 0 if pids is None else int(pids),
    }


# --- JAVA_TOOL_OPTIONS ------------------------------------------------------------------------------------------

def tool_options_from_env(env_list):
    """The image's JAVA_TOOL_OPTIONS value. Refuses an image whose Env does not set it."""
    if not isinstance(env_list, (list, tuple)):
        raise SetupError("image has no JAVA_TOOL_OPTIONS")
    found = None
    present = False
    for item in env_list:
        if not isinstance(item, str) or "=" not in item:
            continue
        key, value = item.split("=", 1)
        if key == "JAVA_TOOL_OPTIONS":
            present = True
            found = value
    if not present:
        raise SetupError("image has no JAVA_TOOL_OPTIONS")
    return found


def docker_image_env(image, capture=None):
    """`docker image inspect --format '{{json .Config.Env}}'`. Tests pass a replacement for capture."""
    capture = capture or labkit.capture
    code, out, err = capture(["docker", "image", "inspect", "--format", "{{json .Config.Env}}", image])
    if code != 0 or not out.strip():
        raise SetupError(f"docker image inspect {image} failed: {err.strip()}")
    env = json.loads(out)
    if not isinstance(env, list):
        raise SetupError(f"image {image} has no JAVA_TOOL_OPTIONS")
    return env


def require_tool_options_extension(image_value, generated):
    """The generated value must be the image value, one space, then the appended options."""
    if image_value is None or not str(generated).startswith(str(image_value) + " "):
        raise SetupError("generated JAVA_TOOL_OPTIONS does not start with the image value followed by one space")


def _d_allowed(name, allowed):
    """-D key `name` (-Dfoo.bar) is named by that spelling or by the bare key."""
    key = name[2:] if name.startswith("-D") else name
    return name in allowed or key in allowed or f"-D{key}" in allowed


def reject_reset_options(image_value, appended, experiment_parameters=None):
    """Refuse an appended -D key that the image value already sets, unless prereg names it.

    JVM cap changes are not decided here. PrintFlagsFinal does that. This is the spelling
    pre-check for a -D key of the image's value set again.
    """
    if not appended:
        return
    allowed = set(experiment_parameters or ())
    image_names = {}
    for token in str(image_value).split():
        name = option_name(token)
        if name and name.startswith("-D"):
            image_names.setdefault(name, token)
    for token in str(appended).split():
        name = option_name(token)
        if name and name.startswith("-D") and name in image_names and not _d_allowed(name, allowed):
            raise SetupError(f"appended option {token} sets {name} again; name it in experiment_parameters to allow it")


def extend_tool_options(image_value, appended, experiment_parameters=None):
    reject_reset_options(image_value, appended, experiment_parameters)
    generated = f"{image_value} {appended}"
    require_tool_options_extension(image_value, generated)
    return generated


def service_side(service, image_set, device_side):
    if service in DEVICE_SERVICES:
        return device_side
    if service in APP_SERVICES:
        return image_set
    raise SetupError(f"unknown service {service}")


def _require_int(name, value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise SetupError(f"{name} must be an int")
    return value


def _check_cpu_plan(control_api_cpus, cpuset_plan, gateway_cpus=None):
    if gateway_cpus is not None:
        _check_gateway_cpu_plan(control_api_cpus, cpuset_plan, gateway_cpus)
        return
    if cpuset_plan == "gateways-2cpu":
        raise SetupError("cpuset plan gateways-2cpu is accepted only with gateway_cpus 2")
    if control_api_cpus is None and cpuset_plan is None:
        return
    if control_api_cpus is not None:
        _require_int("control_api_cpus", control_api_cpus)
        if control_api_cpus not in (1, 2):
            raise SetupError("control_api_cpus must be 1 or 2")
    if cpuset_plan is not None and cpuset_plan not in PLANS:
        raise SetupError(f"unknown cpuset plan {cpuset_plan}")
    if control_api_cpus == 2 and cpuset_plan != "control-api-2cpu":
        raise SetupError("cpus 2 is accepted only with cpuset plan control-api-2cpu")
    if cpuset_plan == "control-api-2cpu" and control_api_cpus != 2:
        raise SetupError("cpuset plan control-api-2cpu is accepted only with control_api_cpus 2")
    if control_api_cpus is None or cpuset_plan is None:
        raise SetupError("control_api_cpus and cpuset_plan are set together")
    if control_api_cpus == 1 and cpuset_plan != "lab":
        raise SetupError("control_api_cpus 1 is accepted only with cpuset plan lab")


def _check_gateway_cpu_plan(control_api_cpus, cpuset_plan, gateway_cpus):
    """gateway_cpus (P5-1 scope 4): 1 with plan lab, 2 with plan gateways-2cpu, always named with its plan.

    control_api_cpus may join only as 1 with plan lab (the lab's own values); a two-CPU control-api and two-CPU
    gateways are not combined (the free set is too small for both).
    """
    _require_int("gateway_cpus", gateway_cpus)
    if gateway_cpus not in GATEWAY_CPU_PLANS:
        raise SetupError("gateway_cpus must be 1 or 2")
    if cpuset_plan is None:
        raise SetupError("gateway_cpus and cpuset_plan are set together")
    if cpuset_plan not in PLANS:
        raise SetupError(f"unknown cpuset plan {cpuset_plan}")
    if cpuset_plan != GATEWAY_CPU_PLANS[gateway_cpus]:
        raise SetupError(f"gateway_cpus {gateway_cpus} is accepted only with cpuset plan "
                         f"{GATEWAY_CPU_PLANS[gateway_cpus]}")
    if control_api_cpus is not None:
        _require_int("control_api_cpus", control_api_cpus)
        if not (control_api_cpus == 1 and cpuset_plan == "lab"):
            raise SetupError("control_api_cpus is combined with gateway_cpus only as 1 with cpuset plan lab")


def _env_for(service, image_envs, inspect_env, image_tags):
    if image_envs is not None and service in image_envs:
        return image_envs[service]
    if inspect_env is not None and image_tags and service in image_tags:
        return inspect_env(image_tags[service])
    raise SetupError(f"no image environment for {service}")


def make_override(*, gateway_mem_limit_mib=None, control_api_mem_limit_mib=None, control_api_cpus=None,
                  cpuset_plan=None, java_opts_append=None, kind=None, image_set=None, device_side="go",
                  experiment_parameters=None, image_envs=None, inspect_env=None, image_tags=None,
                  dispatcher_mem_limit_mib=None, gateway_cpus=None, pids_limit=None, jvm_settings=None,
                  thread_prefixes=None, expect=None, **extra):
    """Build the per-run compose override from named parameters. Any other parameter is refused.

    device_side defaults to go: device simulators stay the Go image unless a run says otherwise.
    Returns {"document", "parameters", "java_tool_options"}.
    """
    for name in extra:
        if name in FORBIDDEN_DIRECT:
            raise SetupError(f"refusing to set {name} directly")
    if extra:
        raise SetupError("unknown override parameter: " + ", ".join(sorted(extra)))
    if kind not in (None, *KINDS):
        raise SetupError(f"unknown attempt kind {kind}")
    if image_set not in (None, "go", "java"):
        raise SetupError(f"image_set must be go or java, got {image_set!r}")
    if device_side not in ("go", "java"):
        raise SetupError(f"device_side must be go or java, got {device_side!r}")
    if gateway_mem_limit_mib is not None:
        _require_int("gateway_mem_limit_mib", gateway_mem_limit_mib)
        if gateway_mem_limit_mib <= 0:
            raise SetupError("gateway_mem_limit_mib must be an int greater than 0")
    if control_api_mem_limit_mib is not None:
        _require_int("control_api_mem_limit_mib", control_api_mem_limit_mib)
        if control_api_mem_limit_mib <= 0:
            raise SetupError("control_api_mem_limit_mib must be an int greater than 0")
    if dispatcher_mem_limit_mib is not None:
        _require_int("dispatcher_mem_limit_mib", dispatcher_mem_limit_mib)
        if dispatcher_mem_limit_mib <= 0:
            raise SetupError("dispatcher_mem_limit_mib must be an int greater than 0")
    _check_cpu_plan(control_api_cpus, cpuset_plan, gateway_cpus)
    if pids_limit is not None:
        check_pids_limit(pids_limit)
    if jvm_settings is not None:
        check_jvm_settings(jvm_settings, java_opts_append)
    if thread_prefixes is not None or expect is not None:
        check_jvm_expectations(thread_prefixes, expect)
    if java_opts_append:
        if kind in ("go-vs-java", "aa"):
            raise SetupError(f"{kind} refuses java_opts_append")
        if not isinstance(java_opts_append, dict):
            raise SetupError("java_opts_append must be a mapping of service to options")
        for service, opts in java_opts_append.items():
            if not isinstance(opts, str) or opts == "" or opts != opts.strip():
                raise SetupError(f"java_opts_append for {service} must be an options string")
            side = service_side(service, image_set, device_side)
            if side != "java":
                raise SetupError(f"java_opts_append for {service} but its image set is {side or 'go'}")

    parameters = {}
    document = {"services": {}}
    java_tool_options = {}
    if gateway_mem_limit_mib is not None:
        limit = f"{gateway_mem_limit_mib}m"
        document["services"]["gateway-a"] = {"mem_limit": limit}
        document["services"]["gateway-b"] = {"mem_limit": limit}
        parameters["gateway_mem_limit_mib"] = gateway_mem_limit_mib
    if control_api_mem_limit_mib is not None:
        document["services"].setdefault("control-api", {})["mem_limit"] = f"{control_api_mem_limit_mib}m"
        parameters["control_api_mem_limit_mib"] = control_api_mem_limit_mib
    if control_api_cpus is not None:
        # update, not assignment: a control-api memory limit set above stays in the same entry.
        document["services"].setdefault("control-api", {}).update({
            "cpus": control_api_cpus,
            "cpuset": PLANS[cpuset_plan]["control-api"],
        })
        parameters["control_api_cpus"] = control_api_cpus
        parameters["cpuset_plan"] = cpuset_plan
    if dispatcher_mem_limit_mib is not None:
        document["services"]["dispatcher"] = {"mem_limit": f"{dispatcher_mem_limit_mib}m"}
        parameters["dispatcher_mem_limit_mib"] = dispatcher_mem_limit_mib
    if gateway_cpus is not None:
        for service in ("gateway-a", "gateway-b"):
            document["services"].setdefault(service, {}).update({
                "cpus": gateway_cpus,
                "cpuset": PLANS[cpuset_plan][service],
            })
        parameters["gateway_cpus"] = gateway_cpus
        parameters["cpuset_plan"] = cpuset_plan
    if pids_limit is not None:
        for service in APP_SERVICES:
            document["services"].setdefault(service, {})["pids_limit"] = pids_limit
        parameters["pids_limit"] = pids_limit
    if jvm_settings is not None:
        parameters["jvm_settings"] = copy.deepcopy(jvm_settings)
    if thread_prefixes is not None:
        parameters["thread_prefixes"] = list(thread_prefixes)
    if expect is not None:
        parameters["expect"] = copy.deepcopy(expect)
    if java_opts_append:
        parameters["java_opts_append"] = {}
        for service, opts in java_opts_append.items():
            env_list = _env_for(service, image_envs, inspect_env, image_tags)
            image_value = tool_options_from_env(env_list)
            generated = extend_tool_options(image_value, opts, experiment_parameters)
            body = document["services"].setdefault(service, {})
            body.setdefault("environment", {})["JAVA_TOOL_OPTIONS"] = generated
            parameters["java_opts_append"][service] = opts
            java_tool_options[service] = {"image": image_value, "appended": opts, "generated": generated}
    return {"document": document, "parameters": parameters, "java_tool_options": java_tool_options}


def check_pids_limit(value):
    """pids_limit (P5-15 scope 1): an int from PIDS_LIMIT_MIN to PIDS_LIMIT_MAX; SetupError otherwise."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise SetupError("pids_limit must be an int")
    if not PIDS_LIMIT_MIN <= value <= PIDS_LIMIT_MAX:
        raise SetupError(f"pids_limit must be from {PIDS_LIMIT_MIN} to {PIDS_LIMIT_MAX}, got {value}")
    return value


def check_jvm_settings(jvm_settings, java_opts_append, root=None):
    """jvm_settings (P5-15 item 5a): {service: {"path", "sha256"}}, each a committed .jfc for that service's jfr record.

    SetupError unless every path passes jvmrec.check_settings_file (repository-relative, a file of the repository that
    git does not ignore, a .jfc jvmrec reads) with that SHA-256 now, and the service's appended options hold the frj recording whose event
    settings begin with exactly that file's settings (as jvmrec.options_for writes them), so the file run.json names
    is the file the JVM was given."""
    if not isinstance(jvm_settings, dict) or not jvm_settings:
        raise SetupError("jvm_settings must be a mapping of service to {path, sha256}")
    jvmrec = _jvmrec()
    for service, entry in sorted(jvm_settings.items()):
        if not isinstance(entry, dict) or set(entry) != {"path", "sha256"}:
            raise SetupError(f"jvm_settings for {service} must be {{path, sha256}}")
        try:
            checked = jvmrec.check_settings_file(entry["path"], root=root)
        except ValueError as exc:
            raise SetupError(f"jvm_settings for {service}: {exc}") from exc
        if checked["sha256"] != entry["sha256"]:
            raise SetupError(f"jvm_settings for {service}: {entry['path']} has SHA-256 {checked['sha256']}, "
                             f"not the {entry['sha256']} named")
        appended = str((java_opts_append or {}).get(service) or "")
        token = next((t for t in appended.split() if t.startswith(f"-XX:StartFlightRecording:name={jvmrec.JFR_NAME},")),
                     None)
        # A settings file of native-memory and heap events only makes the recording jvmrec's native record.
        if token is None or not {"jfr", "native"} & set(jvmrec.requested(appended)):
            raise SetupError(f"jvm_settings for {service} needs that service's jfr record")
        root_dir = pathlib.Path(root) if root is not None else jvmrec.REPO_ROOT
        wanted = [f"+{e}#{k}={v}" for e, k, v in jvmrec.jfc_settings(root_dir / entry["path"])]
        given = [part for part in token.split(",") if part.startswith("+")]
        if given[:len(wanted)] != wanted:
            raise SetupError(f"jvm_settings for {service}: the recording's event settings are not {entry['path']}'s")


# --- P5-15 item 1a: the container's cgroup namespace and the JVM's started threads --------------------------------
# A thread's name as /proc/<pid>/task/<tid>/comm holds it is cut to 15 bytes, so a prefix is at most that long.
THREAD_PREFIX_MAX = 15
JVM_CHECK_METHOD = (
    "per Java application service, after the stack is verified and before the measure step: the JVM's host pid "
    "(docker State.Pid, or, when State.Pid is docker-init (the lab's compose file sets init: true), its child whose "
    "command line is the service's, found by the phase-4 samplers' find_service_pid; its comm must be java); "
    "/proc/self/cgroup read by `docker exec <container> cat`, a process in the JVM's cgroup "
    "and cgroup namespace, so it reads the text the JVM's container support reads (the expectation "
    "cgroup_root.<service> is compared with this reading); docker inspect's HostConfig.CgroupnsMode beside it; "
    "/proc/<pid>/cgroup as the host sees it (the host namespace's view, which alone cannot tell a private namespace "
    "from a shared one); the host's /proc/<pid>/ns/cgroup link against the runner's own /proc/self/ns/cgroup only as "
    "a fallback when the exec reading is missing (reading another uid's link needs ptrace read access: refused on the "
    "lab host, where the JVM runs as uid 100); and the JVM's live threads per preregistered name prefix from the "
    "host's world-readable /proc/<pid>/task/*/comm. Nothing starts in the JVM.")


def check_jvm_expectations(thread_prefixes, expect, variants=("A", "B")):
    """thread_prefixes (a list of distinct thread-name prefixes, 1 to 15 characters without white space) and expect
    ({"cgroup_root.<service>": text, "threads.<service>.<prefix>": count or {"A": count, "B": count}}) of item 1a.
    A per-variant count names both variants; a counted prefix is listed in thread_prefixes. SetupError otherwise."""
    prefixes = list(thread_prefixes or [])
    if thread_prefixes is not None and (not isinstance(thread_prefixes, list) or not prefixes):
        raise SetupError("thread_prefixes must be a non-empty list of thread-name prefixes")
    for prefix in prefixes:
        if (not isinstance(prefix, str) or not prefix or len(prefix.encode()) > THREAD_PREFIX_MAX
                or re.search(r"\s", prefix)):
            raise SetupError(f"thread prefix {prefix!r} must be 1 to {THREAD_PREFIX_MAX} bytes without white space")
    if len(set(prefixes)) != len(prefixes):
        raise SetupError("thread_prefixes names a prefix twice")
    if expect is None:
        return
    if not isinstance(expect, dict) or not expect:
        raise SetupError("expect must be a non-empty mapping")
    for key, value in expect.items():
        kind, _, rest = str(key).partition(".")
        if kind == "cgroup_root":
            if rest not in APP_SERVICES or not isinstance(value, str) or not value:
                raise SetupError(f"expect {key}: cgroup_root.<application service> with a text value")
        elif kind == "threads":
            service, _, prefix = rest.partition(".")
            if service not in APP_SERVICES:
                raise SetupError(f"expect {key}: {service!r} is not an application service")
            if prefix not in prefixes:
                raise SetupError(f"expect {key}: prefix {prefix!r} is not in thread_prefixes")
            counts = value if isinstance(value, dict) else {letter: value for letter in variants}
            if isinstance(value, dict) and set(value) != set(variants):
                raise SetupError(f"expect {key}: a per-variant count names exactly {', '.join(variants)}")
            for count in counts.values():
                if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                    raise SetupError(f"expect {key}: a thread count is an int >= 0")
        else:
            raise SetupError(f"expect {key}: keys are cgroup_root.<service> or threads.<service>.<prefix>")


def _readlink(path):
    try:
        return os.readlink(path), None
    except OSError as exc:
        return None, exc.strerror or str(exc)


_SAMPLERS = []


def _samplers():
    """java/perf/samplers.py as a module (loaded once; perfkit starts it as a script elsewhere)."""
    if not _SAMPLERS:
        import importlib.util
        path = pathlib.Path(__file__).resolve().parent / "samplers.py"
        spec = importlib.util.spec_from_file_location("frj_perf_samplers_for_perfkit", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _SAMPLERS.append(module)
    return _SAMPLERS[0]


def find_jvm_pid(state_pid, proc_root="/"):
    """The host pid of the service process of a container whose docker State.Pid is `state_pid`, by the phase-4
    samplers' rule (samplers.find_service_pid, reused, not copied, so item 1a and the phase-4 cgroup sampler pick
    the same process): State.Pid itself unless it is docker-init, then the lowest child of it whose command line is
    the service's (`java ... -jar /app/app.jar`). None when there is no such child or /proc cannot be read."""
    try:
        pid, _words = _samplers().find_service_pid(proc_root, state_pid)
    except (OSError, LookupError, ValueError):
        return None
    return int(pid)


def read_jvm_check(service, container_id, prefixes, *, inspect_container=None, read_text=None, listdir=None,
                   readlink=None, capture=None, proc_root="/"):
    """The item 1a record of one Java application service (see JVM_CHECK_METHOD)."""
    inspect_container = inspect_container or docker_inspect_container
    read_text = read_text or read_host_text
    listdir = listdir or os.listdir
    readlink = readlink or _readlink
    capture = capture or labkit.capture
    info = inspect_container(container_id)
    if isinstance(info, list):
        info = info[0]
    top = int((info.get("State") or {}).get("Pid") or 0)
    row = {"container_pid": top, "cgroupns_mode": (info.get("HostConfig") or {}).get("CgroupnsMode")}
    if top <= 0:
        row["pid"] = None
        row["error"] = "the container has no running process"
        return row
    pid = find_jvm_pid(top, proc_root)
    row["pid"] = pid
    if pid is None:
        row["error"] = f"no service process (java -jar /app/app.jar) at or under the container's pid {top}"
        pid = top
    try:
        row["comm"] = read_text(f"/proc/{pid}/comm").strip()
    except OSError as exc:
        row["comm"] = None
        row["error"] = f"/proc/{pid}/comm: {exc}"
    if row["comm"] is not None and row["comm"] != "java" and "error" not in row:
        row["error"] = f"the service process {pid} is not a java process (comm {row['comm']!r})"
    ns, ns_error = readlink(f"/proc/{pid}/ns/cgroup")
    own, own_error = readlink("/proc/self/ns/cgroup")
    row.update(cgroup_ns=ns, runner_cgroup_ns=own, cgroup_ns_error=ns_error or own_error)
    code, out, err = capture(["docker", "exec", container_id, "cat", "/proc/self/cgroup"])
    row["cgroup_inside"] = str(out).strip() if code == 0 else None
    if code != 0:
        row["cgroup_inside_error"] = f"docker exec cat exited {code}: {str(err).strip()[:200]}"
    try:
        row["cgroup_host"] = read_text(f"/proc/{pid}/cgroup").strip()
    except OSError as exc:
        row["cgroup_host"] = None
        row["cgroup_host_error"] = str(exc)
    if row["cgroupns_mode"] in ("private", "host") and row["cgroup_inside"] is not None:
        row["private_cgroup_namespace"] = (row["cgroupns_mode"] == "private"
                                           and row["cgroup_inside"] != row["cgroup_host"])
        row["private_by"] = "docker exec cat /proc/self/cgroup and CgroupnsMode"
    elif ns and own:
        row["private_cgroup_namespace"] = ns != own
        row["private_by"] = "namespace link"
    else:
        row["private_cgroup_namespace"] = None
        row["private_by"] = None
    if "error" in row:
        # Not the JVM (or not known to be): no thread counts of another process.
        row["threads_total"] = None
        row["threads"] = {prefix: None for prefix in prefixes}
        return row
    names = []
    try:
        for tid in sorted(listdir(f"/proc/{pid}/task"), key=lambda t: int(t) if str(t).isdigit() else 0):
            try:
                names.append(read_text(f"/proc/{pid}/task/{tid}/comm").rstrip("\n"))
            except OSError:
                continue  # a thread that ended while the list was read
        row["threads_total"] = len(names)
        row["threads"] = {prefix: sum(1 for name in names if name.startswith(prefix)) for prefix in prefixes}
    except OSError as exc:
        row["threads_total"] = None
        row["threads"] = {prefix: None for prefix in prefixes}
        row["threads_error"] = str(exc)
    return row


def unmet_expectations(services, expect, variant):
    """[(key, expected, observed)] of every item 1a expectation the record does not meet. A per-variant count uses
    the run's variant; a service the record lacks, or an unreadable value, does not meet its expectation."""
    unmet = []
    for key, value in sorted((expect or {}).items()):
        kind, _, rest = key.partition(".")
        if kind == "cgroup_root":
            observed = (services.get(rest) or {}).get("cgroup_inside")
            if observed != value:
                unmet.append((key, value, observed))
        else:
            service, _, prefix = rest.partition(".")
            wanted = value.get(variant) if isinstance(value, dict) else value
            observed = ((services.get(service) or {}).get("threads") or {}).get(prefix)
            if wanted is None or observed != wanted:
                unmet.append((key, wanted, observed))
    return unmet


def record_jvm_checks(record, containers, java_services, override_parameters, variant=None, **readers):
    """Item 1a: fill record["jvm_checks"] for every Java application service and compare it with the preregistered
    expectations (override_parameters' thread_prefixes and expect). An unmet expectation voids the attempt: the
    record keeps the observed values, sets void true and void_reason, and CheckFailed is raised."""
    parameters = override_parameters or {}
    prefixes = list(parameters.get("thread_prefixes") or [])
    services = {}
    checks = {"method": JVM_CHECK_METHOD, "services": services}
    record["jvm_checks"] = checks
    for service in java_services:
        container = containers.get(service)
        container_id = container.get("container_id") if isinstance(container, dict) else container
        services[service] = (read_jvm_check(service, container_id, prefixes, **readers) if container_id
                             else {"error": "no container"})
    expect = parameters.get("expect")
    if expect:
        checks["expect"] = copy.deepcopy(expect)
        unmet = unmet_expectations(services, expect, variant)
        checks["unmet"] = [{"key": key, "expected": wanted, "observed": seen} for key, wanted, seen in unmet]
        if unmet:
            reason = "; ".join(f"{key}: expected {wanted!r}, observed {seen!r}" for key, wanted, seen in unmet)
            record["void"] = True
            record["void_reason"] = f"item 1a expectation not met: {reason}"
            raise CheckFailed(f"void: {record['void_reason']}")
    return checks


JVM_CHECK_AFTER_METHOD = (
    "item 1a's reading (the same method) taken once more after the measure step returns and before the JVM records "
    "are read out and the stack is taken down: a record only, no expectation is judged on it, and a failure to read "
    "is recorded, never fatal (P5-15 AM4.1). Each Java service's row also has netty_native: the sorted distinct "
    "paths, as /proc/<pid>/maps prints them, of the mapped files whose file name contains "
    "netty_transport_native_epoll, read with docker exec cat /proc/<pid>/maps where <pid> is the JVM item 1a found "
    "translated into the container's pid namespace (the last NSpid field of the host's /proc/<pid>/status); null "
    "with netty_native_error when it could not be read (P5-15 AM6.1).")

NETTY_EPOLL = "netty_transport_native_epoll"


def netty_native_paths(maps_text):
    """AM6.1: the sorted distinct paths in a /proc/<pid>/maps text whose file name contains NETTY_EPOLL. The path
    field is kept as the kernel prints it (a deleted extracted copy keeps its " (deleted)" mark)."""
    paths = set()
    for line in str(maps_text).splitlines():
        fields = line.split(None, 5)
        if len(fields) < 6:
            continue  # an anonymous mapping
        path = fields[5].strip()
        name = path[:-len(" (deleted)")] if path.endswith(" (deleted)") else path
        if NETTY_EPOLL in name.rsplit("/", 1)[-1]:
            paths.add(path)
    return sorted(paths)


def namespace_pid(host_pid, read_text):
    """The pid of host process `host_pid` in its innermost pid namespace (last field of NSpid in its status)."""
    for line in read_text(f"/proc/{host_pid}/status").splitlines():
        if line.startswith("NSpid:"):
            fields = line.split()[1:]
            if fields and fields[-1].isdigit():
                return int(fields[-1])
    raise ValueError("no NSpid line")


def read_netty_native(container_id, row, *, read_text=None, capture=None):
    """AM6.1: (paths, None) or (None, error) for one Java service whose item 1a row is `row`. Never raises."""
    read_text = read_text or read_host_text
    capture = capture or labkit.capture
    pid = row.get("pid")
    if pid is None or "error" in row:
        return None, f"no JVM process to read: {row.get('error') or 'no pid'}"
    try:
        inner = namespace_pid(pid, read_text)
    except (OSError, ValueError) as exc:
        return None, f"/proc/{pid}/status: {exc}"
    try:
        code, out, err = capture(["docker", "exec", container_id, "cat", f"/proc/{inner}/maps"])
    except Exception as exc:  # a record only
        return None, f"docker exec cat /proc/{inner}/maps: {type(exc).__name__}: {exc}"
    if code != 0:
        return None, f"docker exec cat /proc/{inner}/maps exited {code}: {str(err).strip()[:200]}"
    return netty_native_paths(out), None


def record_jvm_checks_after(record, containers, java_services, override_parameters, **readers):
    """AM4.1: fill record["jvm_checks_after"] with item 1a's cgroup and thread-prefix reading after the measurement,
    plus AM6.1's netty_native per Java service. Never raises and never voids: an error reading one service is that
    service's row, any other error the record's."""
    prefixes = list((override_parameters or {}).get("thread_prefixes") or [])
    services = {}
    after = {"method": JVM_CHECK_AFTER_METHOD, "services": services}
    record["jvm_checks_after"] = after
    try:
        for service in java_services:
            container = containers.get(service)
            container_id = container.get("container_id") if isinstance(container, dict) else container
            if not container_id:
                services[service] = {"error": "no container", "netty_native": None,
                                     "netty_native_error": "no container"}
                continue
            try:
                row = read_jvm_check(service, container_id, prefixes, **readers)
            except Exception as exc:  # a record only: a failed reading is kept, the attempt goes on
                row = {"error": f"{type(exc).__name__}: {exc}"}
            services[service] = row
            paths, error = read_netty_native(container_id, row, read_text=readers.get("read_text"),
                                             capture=readers.get("capture"))
            row["netty_native"] = paths
            if error is not None:
                row["netty_native_error"] = error
    except Exception as exc:
        after["error"] = f"{type(exc).__name__}: {exc}"
    return after


def jvm_check_services(image_set, device_side="go"):
    """The Java application services of a stack (item 1a), in APP_SERVICES order."""
    return tuple(service for service in APP_SERVICES if service_side(service, image_set, device_side) == "java")


def pids_checked_services(override_parameters):
    """The services whose cgroup pids.max a run checks: every application service when the run sets pids_limit,
    none otherwise (a run without the override reads exactly what it read before P5-15)."""
    return APP_SERVICES if (override_parameters or {}).get("pids_limit") is not None else ()


ECHO_MARKER = "Picked up JAVA_TOOL_OPTIONS:"


def tool_options_echo(container_id, capture=None):
    """The value the JVM echoed on start ("Picked up JAVA_TOOL_OPTIONS: <value>") in the container's log, or None
    when the log holds no such line or cannot be read."""
    capture = capture or labkit.capture
    code, out, err = capture(["docker", "logs", container_id])
    if code != 0:
        return None
    for text in (err, out):
        for line in str(text or "").splitlines():
            if ECHO_MARKER in line:
                return line.split(ECHO_MARKER, 1)[1].strip()
    return None


def record_tool_options_echo(records, java_tool_options, capture=None):
    """P5-15: each service that appends options records the JVM's own echo of JAVA_TOOL_OPTIONS from its container
    log in java_tool_options.<service>.echo (None when the log holds none). An echo that differs from the generated
    value is CheckFailed: the service runs with other options than the run records."""
    for service, row in sorted(java_tool_options.items()):
        container = (records.get(service) or {}).get("container_id") if isinstance(records, dict) else None
        echo = tool_options_echo(container, capture) if container else None
        row["echo"] = echo
        if echo is not None and echo != row.get("generated"):
            raise CheckFailed(f"{service} JAVA_TOOL_OPTIONS echo differs from the generated value")


def write_override(directory, document):
    """Write override.yml (JSON, which compose accepts) and return (path, sha256 of the bytes written)."""
    directory = pathlib.Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "override.yml"
    payload = json.dumps(document, indent=2, sort_keys=True) + "\n"
    path.write_text(payload)
    return path, hashlib.sha256(payload.encode()).hexdigest()


def _forbidden_in(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if key in FORBIDDEN_DIRECT:
                return key
            found = _forbidden_in(value)
            if found:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _forbidden_in(value)
            if found:
                return found
    elif isinstance(node, str):
        for name in FORBIDDEN_DIRECT:
            if node == name or node.startswith(name + "="):
                return name
    return None


def check_override_file(path):
    """Refuse a hand-written override that sets JAVA_TOOL_OPTIONS or JDK_JAVA_OPTIONS, or any key outside scope 1a.

    The file perfkit generates is the only place JAVA_TOOL_OPTIONS is set, and this function is not applied to it.
    """
    path = pathlib.Path(path)
    try:
        data = load_mapping(path.read_text())
    except (OSError, ValueError) as exc:
        raise SetupError(f"override file {path} is unreadable: {exc}")
    forbidden = _forbidden_in(data)
    if forbidden:
        raise SetupError(f"override file {path} sets {forbidden}")
    if set(data) - {"services"}:
        extra = sorted(set(data) - {"services"})[0]
        raise SetupError(f"override file {path} sets {extra}, outside the preregistered keys")
    services = data.get("services") or {}
    if not isinstance(services, dict):
        raise SetupError(f"override file {path} services is not a mapping")
    for service, body in services.items():
        if service not in HAND_SERVICE_KEYS:
            raise SetupError(f"override file {path} sets {service}, outside the preregistered keys")
        if not isinstance(body, dict):
            raise SetupError(f"override file {path} service {service} is not a mapping")
        for key in body:
            if key not in HAND_SERVICE_KEYS[service]:
                raise SetupError(f"override file {path} sets {service}.{key}, outside the preregistered keys")
    return data


# --- pairs, prereg, manifests -----------------------------------------------------------------------------------

def pairs(n, first):
    """Yield (pair_index, side) in AB/BA order. pair k starts with `first` when k is even, and the other side when k is odd.

    `first` is go or java, or the variant letter A or B.
    """
    if first not in _PAIR_OTHER:
        raise SetupError(f"first must be go, java, A or B, got {first!r}")
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        raise SetupError("n must be a non-negative int")
    other = _PAIR_OTHER[first]
    for k in range(n):
        if k % 2 == 0:
            yield k, first
            yield k, other
        else:
            yield k, other
            yield k, first


def record_order(attempt, n, first):
    order = [[k, side] for k, side in pairs(n, first)]
    attempt.record["order"] = order
    attempt.save()
    return order


def _variants():
    directory = str(pathlib.Path(__file__).resolve().parent)
    if directory not in sys.path:
        sys.path.insert(0, directory)
    import variants
    return variants


def group_services(key):
    """The services of an option-group key java_opts_append[a,b,...] (P5-15 scope 2), or None for any other key.

    One parser for perfkit, the runners and the evidence check scripts: java/perf/variants.py group_services.
    SetupError for a group key that is not canonical: fewer than two services, a service that is not an application
    service, a service named twice, white space, or names out of sorted order."""
    if not isinstance(key, str) or not key.startswith(GROUP_KEY_PREFIX):
        return None
    variants = _variants()
    try:
        return variants.group_services(key)
    except variants.VariantError as exc:
        raise SetupError(f"variant key {exc}") from exc


def group_key(services):
    """The canonical option-group key for a collection of services."""
    key = f"{GROUP_KEY_PREFIX}{','.join(sorted(services))}]"
    group_services(key)
    return key


def check_variant_key(key):
    """SetupError naming why `key` cannot be a variant key; None when it can."""
    if key in NEVER_VARIANT_KEYS:
        raise SetupError(f"{key} is never a variant key: both variants of a comparison carry the same value")
    if group_services(key) is not None:
        return None
    if not _variant_key_ok(key):
        raise SetupError(f"unknown variant key {key}")
    return None


def _variant_key_ok(key):
    if not isinstance(key, str) or key in NEVER_VARIANT_KEYS:
        return False
    if key in VARIANT_KEYS:
        return True
    if key.startswith(GROUP_KEY_PREFIX):
        try:
            return group_services(key) is not None
        except SetupError:
            return False
    service = key[len("java_opts_append."):] if key.startswith("java_opts_append.") else ""
    return bool(service) and "." not in service


def _key_services(key):
    """The services whose java_opts_append a key sets: the group's services, the one service of
    java_opts_append.<service>, or () for any other key."""
    try:
        group = group_services(key)
    except SetupError:
        return ()
    if group is not None:
        return group
    if isinstance(key, str) and key.startswith("java_opts_append."):
        return (key.split(".", 1)[1],)
    return ()


def expand_java_opts(key, value):
    """{service: options} a java_opts_append variant key's value appends (java/perf/variants.py expand_java_opts):
    the single-service key's value as given, a group's string on every named service, or a group mapping's value per
    service. SetupError for a mapping that names a service outside the group or leaves one out, or a value that is
    neither a string nor such a mapping."""
    variants = _variants()
    try:
        return variants.expand_java_opts(key, value)
    except variants.VariantError as exc:
        raise SetupError(str(exc)) from exc


def check_variant_value(key, value):
    """SetupError when a preregistered variant value cannot be applied (a group value of item 2a that is refused)."""
    if _key_services(key):
        expand_java_opts(key, value)


def check_group_variants(key, variants):
    """For a java-only option-group cell: every named service's expanded value differs between variants A and B
    (a service with one value on both sides belongs outside the group). SetupError otherwise."""
    if group_services(key) is None:
        return
    left, right = expand_java_opts(key, variants.get("A")), expand_java_opts(key, variants.get("B"))
    same = [service for service in left if json.dumps(left[service]) == json.dumps(right[service])]
    if same:
        raise SetupError(f"{same[0]} carries the same value in both variants of {key}")


def _assign_override(data, key, value):
    if key in FLAT_OVERRIDE_KEYS:
        data[key] = value
        return
    if _key_services(key):
        try:
            per_service = expand_java_opts(key, value)
        except SetupError as exc:
            raise CheckFailed(f"overrides differ: {exc}") from exc
        bucket = data.get("java_opts_append")
        if bucket is None:
            bucket = {}
            data["java_opts_append"] = bucket
        if not isinstance(bucket, dict):
            raise CheckFailed("overrides differ")
        for service, opts in per_service.items():
            bucket[service] = opts


def _image_set_entries(prereg):
    """Per-variant images.json and image ids, when variant_key is image_set.

    None when this prereg does not use that layout. Each entry is
    {"images": <path>, "image_ids": {tag: image id}}. The top-level image_ids is then null.
    """
    if not isinstance(prereg, dict):
        return None
    if prereg.get("kind") not in JAVA_KINDS or prereg.get("variant_key") != "image_set":
        return None
    variants = prereg.get("variants")
    if not isinstance(variants, dict):
        return None
    entries = {}
    for letter in ("A", "B"):
        entry = variants.get(letter)
        if not isinstance(entry, dict) or "image_ids" not in entry:
            return None
        entries[letter] = entry
    return entries


def _with_variant(prereg, run, field):
    expected = copy.deepcopy(prereg[field])
    if prereg.get("kind") not in JAVA_KINDS:
        return expected
    key = prereg.get("variant_key")
    if not key:
        return expected
    try:
        check_variant_key(key)
    except SetupError as exc:
        raise CheckFailed(f"variant_key differs: {exc}") from exc
    variants = prereg.get("variants") or {}
    variant = run.get("variant")
    if variant not in variants:
        raise CheckFailed("variant differs")
    value = variants[variant]
    if key == "gateway_cpus" and field in ("limits", "cpusets", "overrides"):
        if field == "overrides":
            _assign_override(expected, key, value)
        _gateway_cpus_variant(expected, field, value)
    elif field == "overrides" and (key in FLAT_OVERRIDE_KEYS or _key_services(key)):
        _assign_override(expected, key, value)
    elif field == "limits" and key == "gateway_mem_limit_mib":
        for service in ("gateway-a", "gateway-b"):
            if not isinstance(expected.get(service), dict) or "memory" not in expected[service]:
                raise CheckFailed(f"limits missing {service} memory")
            expected[service]["memory"] = _require_int(key, value) * 1024**2
    elif field == "limits" and key == "control_api_mem_limit_mib":
        if not isinstance(expected.get("control-api"), dict) or "memory" not in expected["control-api"]:
            raise CheckFailed("limits missing control-api memory")
        expected["control-api"]["memory"] = _require_int(key, value) * 1024**2
    elif field == "limits" and key == "dispatcher_mem_limit_mib":
        if not isinstance(expected.get("dispatcher"), dict) or "memory" not in expected["dispatcher"]:
            raise CheckFailed("limits missing dispatcher memory")
        expected["dispatcher"]["memory"] = _require_int(key, value) * 1024**2
    elif field == "parameters" and key != "image_set" and key in prereg[field]:
        expected[key] = value
    return expected


def _gateway_cpus_variant(expected, field, value):
    """gateway_cpus as a variant key carries its cpuset plan (GATEWAY_CPU_PLANS): the plan override, the two
    gateways' cpusets and their CPU limit follow the variant's value."""
    if isinstance(value, bool) or value not in GATEWAY_CPU_PLANS:
        raise CheckFailed("gateway_cpus differs")
    plan = PLANS[GATEWAY_CPU_PLANS[value]]
    if field == "overrides":
        expected["cpuset_plan"] = GATEWAY_CPU_PLANS[value]
        return
    for service in ("gateway-a", "gateway-b"):
        if field == "cpusets":
            if service not in expected:
                raise CheckFailed(f"cpusets missing {service}")
            expected[service] = plan[service]
        else:
            if not isinstance(expected.get(service), dict) or "nano_cpus" not in expected[service]:
                raise CheckFailed(f"limits missing {service} nano_cpus")
            expected[service]["nano_cpus"] = value * 1_000_000_000
            if "cpuset" in expected[service]:
                expected[service]["cpuset"] = plan[service]


def check_prereg(path, run):
    """Compare fingerprint, image ids, cpusets, limits, overrides and parameters. Return prereg.json's SHA-256.

    The first missing or differing field is named. For a java-only prereg the variant key is taken from
    variants[run["variant"]] before overrides are compared. image_set is not written into parameters:
    parameters stay the single preregistered value. When variant_key is image_set and each variant
    records its own images.json and image ids, the run's image_ids is compared with that variant's
    image_ids, and the run's images path (when the run records one) with that variant's images.
    """
    prereg, digest = read_prereg(path)
    _check_prereg_values(prereg, run)
    return digest


def read_prereg(path):
    try:
        raw = pathlib.Path(path).read_bytes()
        prereg = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise SetupError(f"prereg {path} is unreadable: {exc}") from exc
    if not isinstance(prereg, dict):
        raise SetupError("prereg must be a mapping")
    return prereg, hashlib.sha256(raw).hexdigest()


def cell_view(prereg, cell):
    """prereg.json as one cell sees it (P4-16).

    A prereg without `cells` and a run naming no cell is returned unchanged. With `cells`, the run must name one of
    them: its parameters, overrides, limits and (when the cell names them) cpusets replace the top-level values;
    fingerprint, image ids and every other key stay top-level. A cell name with a prereg without `cells`, an unknown
    cell, or a prereg with `cells` and no cell named is CheckFailed naming prereg_cell.
    """
    cells = prereg.get("cells") if isinstance(prereg, dict) else None
    if cell is None:
        if cells is not None:
            raise CheckFailed("prereg_cell differs: prereg.json has cells and the run names none")
        return prereg
    if not isinstance(cells, dict):
        raise CheckFailed(f"prereg_cell differs: prereg.json has no cells, the run names {cell}")
    entry = cells.get(cell)
    if not isinstance(entry, dict):
        raise CheckFailed(f"prereg_cell differs: prereg.json has no cell {cell}")
    view = dict(prereg)
    for field in CELL_FIELDS + CELL_VARIANT_FIELDS + ("two_commits",):
        if field in entry:
            view[field] = copy.deepcopy(entry[field])
    # A diagnostic flag belongs to this cell, with no inheritance from another cell or the document.
    view.pop("diagnostic", None)
    if "diagnostic" in entry:
        view["diagnostic"] = entry["diagnostic"]
    return view


def _check_prereg_values(prereg, run):
    if not isinstance(run, dict):
        raise CheckFailed("fingerprint differs")
    prereg = cell_view(prereg, run.get("prereg_cell"))
    entries = _image_set_entries(prereg)
    for field in PREREG_FIELDS:
        if field not in prereg or field not in run:
            raise CheckFailed(f"{field} differs")
        if entries is not None and field == "image_ids":
            entry = entries.get(run.get("variant"))
            if entry is None:
                raise CheckFailed("variant differs")
            expected = entry.get("image_ids")
        elif field in ("limits", "overrides", "parameters") or (
                field == "cpusets" and prereg.get("variant_key") == "gateway_cpus"):
            expected = _with_variant(prereg, run, field)
        else:
            expected = prereg[field]
        if run[field] != expected:
            raise CheckFailed(f"{field} differs")
    if entries is not None and run.get("images") is not None:
        entry = entries.get(run.get("variant"))
        if entry is None or run.get("images") != entry.get("images"):
            raise CheckFailed("images differs")


def image_set_identity(value):
    """(side, images.json) for an image set, a side string, or a run record.

    An image set is identified by its side and the images.json it comes from. A side string
    alone has no images.json (None).
    """
    if isinstance(value, str):
        if value not in ("go", "java"):
            raise SetupError(f"image set side must be go or java, got {value!r}")
        return (value, None)
    if isinstance(value, dict):
        if "side" in value and "image_set" not in value:
            side = value.get("side")
            source = value.get("images", value.get("images_json"))
        elif "image_set" in value:
            nested = value.get("image_set")
            if isinstance(nested, dict):
                return image_set_identity(nested)
            side = nested
            source = value.get("images", value.get("images_json"))
        else:
            raise SetupError("image set must name a side")
        if side not in ("go", "java"):
            raise SetupError(f"image set side must be go or java, got {side!r}")
        return (side, source)
    raise SetupError(f"image set must name a side, got {value!r}")


def image_set_value(run):
    """The value check_pair compares for the image_set field.

    A bare side stays a string. A named images.json is {side, images}, so two Java commits
    are not the same value.
    """
    if not isinstance(run, dict):
        return run
    side = run.get("image_set")
    if isinstance(side, dict):
        return {"side": side.get("side"), "images": side.get("images", side.get("images_json"))}
    if run.get("images") is not None:
        return {"side": side, "images": run.get("images")}
    return side


def _same_variant_value(key, a, b):
    """Variants A and B of `key` are one value: equal as written, or, for an option group (item 2a), the same
    expanded value on every named service (a string and the mapping that gives every service that string). An A/A
    cell of a group is such a pair and follows the A/A rules, not AM5.3's rule for compared pairs (P5-15 AM6.2)."""
    if a == b:
        return True
    if group_services(key) is None:
        return False
    try:
        return expand_java_opts(key, a) == expand_java_opts(key, b)
    except SetupError:
        return False


def derive_kind(variant_a_image_set, variant_b_image_set, prereg=None):
    """Kind from the two variants' image sets. A declared kind that disagrees is refused by check_pair.

    One Go set and one Java set is go-vs-java. The same set on both (the same side and the same
    named images.json, or the same Go side) is aa and follows the go-vs-java rules. Both Java
    sets are also java-only when their preregistered non-image parameter takes two distinct
    values on the same images. They are java-only when each comes from a different images.json or the
    images.json was not named (a side string does not by itself prove one shared file).
    """
    left = image_set_identity(variant_a_image_set)
    right = image_set_identity(variant_b_image_set)
    if {left[0], right[0]} == {"go", "java"}:
        return "go-vs-java"
    # P5-1: the A/A calibration of a Java-only variant is declared, never inferred: one Java image set on both
    # halves, a variant key, and variants A and B equal (the calibrated variant's value).
    if isinstance(prereg, dict) and prereg.get("kind") == "java-aa" and left == right and left[0] == "java":
        key = prereg.get("variant_key")
        variants = prereg.get("variants")
        if (isinstance(key, str) and _variant_key_ok(key) and isinstance(variants, dict)
                and "A" in variants and "B" in variants and _same_variant_value(key, variants["A"], variants["B"])):
            return "java-aa"
    # The same Java images can also carry a preregistered parameter experiment.
    if left == right and left[0] == "java" and prereg:
        key = prereg.get("variant_key")
        variants = prereg.get("variants")
        if (isinstance(key, str) and key != "image_set" and _variant_key_ok(key)
                and isinstance(variants, dict) and "A" in variants and "B" in variants
                and variants["A"] != variants["B"]):
            return "java-only"
    if left == right and left[1] is not None:
        return "aa"
    if left[0] == "java" and right[0] == "java":
        return "java-only"
    if left == right:
        return "aa"
    raise SetupError(f"cannot derive attempt kind from image sets {left[0]} and {right[0]}")


def _device_side_of(run):
    return run["device_side"] if "device_side" in run else "go"


def _matches_variant_value(run, key, entry):
    """True when this run carries the preregistered value of variant_key.

    An image_set entry that records image ids is {"images", "image_ids"}. The run matches
    when its images.json path is that entry's path and, if the run has image ids, they are
    that entry's ids. Other keys compare the flat parameter value.
    """
    if key == "image_set" and isinstance(entry, dict) and "image_ids" in entry:
        images = run.get("images")
        if images is None and isinstance(run.get("image_set"), dict):
            nested = run["image_set"]
            images = nested.get("images", nested.get("images_json"))
        if images != entry.get("images"):
            return False
        if run.get("image_ids") is not None and run.get("image_ids") != entry.get("image_ids"):
            return False
        return True
    if group_services(key) is not None:
        try:
            return _parameter_value(run, key) == expand_java_opts(key, entry)
        except SetupError:
            return False
    return _parameter_value(run, key) == entry


def _parameter_value(run, key):
    if key == "image_set":
        if "image_set" not in run and "images" not in run:
            return MISSING
        return image_set_value(run)
    overrides = run.get("overrides") or {}
    if key in FLAT_OVERRIDE_KEYS:
        return overrides[key] if key in overrides else MISSING
    services = _key_services(key)
    if services:
        bucket = overrides.get("java_opts_append") or {}
        if any(service not in bucket for service in services):
            return MISSING
        if len(services) == 1 and group_services(key) is None:
            return bucket[services[0]]
        # A group's value in a run is per service (item 2a): {service: that service's entry}.
        return {service: bucket[service] for service in services}
    parameters = run.get("parameters") or {}
    return parameters[key] if key in parameters else MISSING


def _flat(run):
    flat = {"image_set": _parameter_value(run, "image_set"), "device_side": _device_side_of(run)}
    overrides = run.get("overrides") or {}
    for key in FLAT_OVERRIDE_KEYS:
        if key in overrides:
            flat[key] = overrides[key]
    for service, opts in (overrides.get("java_opts_append") or {}).items():
        flat[f"java_opts_append.{service}"] = opts
    for key, value in (run.get("parameters") or {}).items():
        flat[key] = value
    return flat


def _first_diff(left, right):
    for key in sorted(set(left) | set(right)):
        if left.get(key, MISSING) != right.get(key, MISSING):
            return key
    return None


def _same_image_rules(run_a, run_b, *, allow_image_set_difference):
    """go-vs-java and aa: identical overrides, no java_opts_append.

    go-vs-java may differ in the image set. aa may not.
    """
    for run in (run_a, run_b):
        if (run.get("overrides") or {}).get("java_opts_append"):
            raise CheckFailed("java_opts_append is refused")
    if (run_a.get("overrides") or {}) != (run_b.get("overrides") or {}):
        raise CheckFailed("overrides differ")
    left, right = _flat(run_a), _flat(run_b)
    if allow_image_set_difference:
        sides = {image_set_identity(run_a)[0], image_set_identity(run_b)[0]}
        if sides != {"go", "java"}:
            raise CheckFailed("image_set differs")
        left.pop("image_set", None)
        right.pop("image_set", None)
    elif image_set_identity(run_a) != image_set_identity(run_b):
        raise CheckFailed("image_set differs")
    diff = _first_diff(left, right)
    if diff:
        raise CheckFailed(f"{diff} differs")


def check_pair(run_a, run_b, prereg):
    """Accept a go-vs-java or aa pair only when the runs differ in nothing but the image set (go-vs-java),
    and a java-only pair only in variant_key.

    The kind is derived from the image sets. A declared kind that disagrees is refused.
    java-only: each run's value of variant_key must equal prereg variants for that run's variant.
    go-vs-java and aa: java_opts_append on either run is refused, and so is any other difference.
    aa keeps the image set identical as well.
    """
    if not isinstance(prereg, dict):
        raise SetupError("prereg must be a mapping")
    derived = derive_kind(run_a, run_b, prereg)
    kind = prereg.get("kind")
    if kind != derived:
        raise CheckFailed("kind differs")
    if run_a.get("kind") not in (None, derived) or run_b.get("kind") not in (None, derived):
        raise CheckFailed("kind differs")
    if derived == "go-vs-java":
        _same_image_rules(run_a, run_b, allow_image_set_difference=True)
        return
    if derived == "aa":
        _same_image_rules(run_a, run_b, allow_image_set_difference=False)
        return
    if derived == "java-aa":
        _java_aa_rules(run_a, run_b, prereg)
        return
    if kind != "java-only":
        raise SetupError(f"unknown attempt kind {kind}")
    key = prereg.get("variant_key")
    if not key:
        raise SetupError(f"unknown variant key {key}")
    check_variant_key(key)
    variants = prereg.get("variants") or {}
    if not {"A", "B"} <= set(variants):
        raise SetupError("variants must name A and B")
    check_group_variants(key, variants)
    if {run_a.get("variant"), run_b.get("variant")} != {"A", "B"}:
        raise CheckFailed("variant differs")
    for run in (run_a, run_b):
        if not _matches_variant_value(run, key, variants[run["variant"]]):
            raise CheckFailed(f"{key} differs")
    left, right = _flat(run_a), _flat(run_b)
    for name in _flat_names(key):
        left.pop(name, None)
        right.pop(name, None)
    if key == "gateway_cpus":
        for run, flat in ((run_a, left), (run_b, right)):
            if flat.pop("cpuset_plan", MISSING) != GATEWAY_CPU_PLANS.get(_parameter_value(run, key)):
                raise CheckFailed("cpuset_plan differs")
    diff = _first_diff(left, right)
    if diff:
        raise CheckFailed(f"{diff} differs")


def _flat_names(key):
    """The _flat entries a variant key explains: one per service of a group or of java_opts_append.<service>, else
    the key itself."""
    services = _key_services(key)
    if services:
        return [f"java_opts_append.{service}" for service in services]
    return [key]


def _java_aa_rules(run_a, run_b, prereg):
    """java-aa: both halves carry the calibrated variant's value of the variant key (java_opts_append allowed and
    equal), on the same Java image set, and differ in nothing else."""
    key = prereg.get("variant_key")
    check_variant_key(key)
    variants = prereg.get("variants") or {}
    if {run_a.get("variant"), run_b.get("variant")} != {"A", "B"}:
        raise CheckFailed("variant differs")
    for run in (run_a, run_b):
        if not _matches_variant_value(run, key, variants[run["variant"]]):
            raise CheckFailed(f"{key} differs")
    if image_set_identity(run_a) != image_set_identity(run_b):
        raise CheckFailed("image_set differs")
    diff = _first_diff(_flat(run_a), _flat(run_b))
    if diff:
        raise CheckFailed(f"{diff} differs")


def proc_starttime(text):
    """Field 22 of a /proc/<pid>/stat line.

    The comm field is wrapped in parentheses and may contain spaces and parentheses. The closing
    parenthesis is the last one; starttime is the 20th field after it (field 22 of the whole line).
    """
    end = text.rfind(")")
    if end < 0 or "(" not in text[:end]:
        raise SetupError("stat line has no comm field")
    fields = text[end + 1:].split()
    if len(fields) < 20:
        raise SetupError("stat line has no starttime")
    return fields[19]


def read_proc_starttime(pid, read_text=None):
    if read_text is None:
        try:
            text = pathlib.Path(f"/proc/{pid}/stat").read_text()
        except OSError as exc:
            raise SetupError(f"stat of pid {pid} is unreadable: {exc}")
    else:
        text = read_text(f"/proc/{pid}/stat")
    return proc_starttime(text)


def counted_label(label):
    """A phase-4 counted label (COUNTED_LABEL_PREFIXES), or a phase-5 to phase-7 label that
    labkit.manifest_required names (every p5-, p6-, p7- label except p<n>-<k>-cal- and p<n>-<k>-st-)."""
    label = str(label)
    return label.startswith(COUNTED_LABEL_PREFIXES) or labkit.manifest_required(label)


def resolve_manifest(label, manifest, env):
    """Manifest path from an explicit argument or FRJ_PERF_MANIFEST.

    A label that begins with p4-4-, p4-5- or p4-7-, or a counted p5-/p6-/p7- label (counted_label), is refused
    when the variable is unset.
    An explicit path may override the variable once the variable is set.
    """
    env = os.environ if env is None else env
    if counted_label(label) and not env.get("FRJ_PERF_MANIFEST"):
        raise SetupError("FRJ_PERF_MANIFEST is unset")
    if manifest:
        return manifest
    return env.get("FRJ_PERF_MANIFEST") or None


def manifest_append(path, label, project, pid, utc=None, starttime=None, read_text=None):
    """Append one JSON line under an flock. Callers do this before the run starts containers.

    The line is {utc, label, project, pid, starttime}. starttime is field 22 of /proc/<pid>/stat
    of the runner process when the caller does not pass one.
    """
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if starttime is None:
        starttime = read_proc_starttime(pid, read_text)
    record = {
        "utc": utc or labkit.utc_now(),
        "label": label,
        "project": project,
        "pid": pid,
        "starttime": starttime,
    }
    line = json.dumps(record, sort_keys=False) + "\n"
    with open(path, "a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            handle.seek(0, os.SEEK_END)
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    return record


# --- images.json ------------------------------------------------------------------------------------------------

def load_images(images_json):
    if isinstance(images_json, (str, pathlib.Path)):
        try:
            data = json.loads(pathlib.Path(images_json).read_text())
        except (OSError, ValueError) as exc:
            raise SetupError(f"images.json is unreadable: {exc}")
    else:
        data = images_json
    if not isinstance(data, list):
        raise SetupError("images.json must be a list")
    return data


def docker_image_id(image, capture=None):
    capture = capture or labkit.capture
    code, out, err = capture(["docker", "image", "inspect", "--format", "{{.Id}}", image])
    if code != 0 or not out.strip():
        raise SetupError(f"docker image inspect {image} failed: {err.strip()}")
    return out.strip()


def verify_images(images_json, wanted, inspect_image=None):
    """Return {tag: image id} for wanted. Raise when inspect disagrees with images.json."""
    records = load_images(images_json)
    by_tag = {}
    for rec in records:
        if "tag" not in rec or "image_id" not in rec:
            raise SetupError("images.json record is missing tag or image_id")
        by_tag[rec["tag"]] = rec
    if inspect_image is None:
        inspect_image = docker_image_id
    found = {}
    for tag in wanted:
        if tag not in by_tag:
            raise CheckFailed(f"image {tag} is not in images.json")
        actual = inspect_image(tag)
        if actual != by_tag[tag]["image_id"]:
            raise CheckFailed(f"image {tag} id differs from images.json")
        found[tag] = actual
    return found


def index_images(images_json):
    return {(rec["service"], rec["side"]): rec for rec in load_images(images_json)}


def image_env_vars(side, device_side, images):
    """Compose image variables for one run. device_side selects the device-sim tag and defaults to go upstream."""
    if side not in ("go", "java"):
        raise SetupError(f"side must be go or java, got {side!r}")
    if device_side not in ("go", "java"):
        raise SetupError(f"device_side must be go or java, got {device_side!r}")
    index = index_images(images)

    def tag(service, which):
        rec = index.get((service, which))
        if rec is None:
            raise SetupError(f"images.json has no {service} {which} image")
        return rec["tag"]

    return {
        "CONTROL_API_IMAGE": tag("control-api", side),
        "GATEWAY_A_IMAGE": tag("stream-gateway", side),
        "GATEWAY_B_IMAGE": tag("stream-gateway", side),
        "DISPATCHER_IMAGE": tag("dispatcher", side),
        "DEVICE_SIM_IMAGE": tag("device-sim", device_side),
    }


def service_image_ids(side, device_side, verified):
    """Map each stack service built from a variant image to the id verify_images returned, keyed by tag."""
    # verified is {tag: id}; the caller passes tags via images records separately. This helper takes
    # {(service, side): image_id} so tests and up() share one shape.
    ids = {}
    for service in APP_SERVICES:
        ids[service] = verified[(SERVICE_IMAGE[service], side)]
    for service in DEVICE_SERVICES:
        ids[service] = verified[(SERVICE_IMAGE[service], device_side)]
    return ids


# --- compose commands -------------------------------------------------------------------------------------------

def _stack_path(root, stack_file):
    if stack_file is None:
        return pathlib.Path(root) / COMPOSE_PERF
    path = pathlib.Path(stack_file)
    if not path.is_absolute():
        path = pathlib.Path(root) / path
    return path


def compose_files(root, override_path=None, stack_file=None, include_stack=True):
    root = pathlib.Path(root)
    files = [root / COMPOSE_BASE]
    if include_stack:
        files.append(_stack_path(root, stack_file))
    if override_path:
        files.append(pathlib.Path(override_path))
    return files


def compose_argv(project, root, override_path=None, stack_file=None):
    argv = ["docker", "compose", "-p", project]
    for path in compose_files(root, override_path, stack_file):
        argv += ["-f", str(path)]
    return argv


def compose_up_argv(project, root, override_path=None, stack_file=None):
    return compose_argv(project, root, override_path, stack_file) + ["up", "-d", "--wait", *LONG_RUNNING_SERVICES]


def compose_down_argv(project, root, override_path=None, stack_file=None):
    return compose_argv(project, root, override_path, stack_file) + ["down", "-v", "--remove-orphans"]


def merged_config(root, override_path=None, env=None, run=None, stack_file=None, include_stack=True):
    """`docker compose config --format json` of the base file, the optional stack file and the optional override.

    Limits for a run come from the base file plus the override (`include_stack` false), not from a
    stack-file copy. Cpuset checks read the stack file and the merged config separately.
    """
    argv = ["docker", "compose"]
    for path in compose_files(root, override_path, stack_file, include_stack):
        argv += ["-f", str(path)]
    argv += ["config", "--format", "json"]
    if run is None:
        proc = subprocess.run(argv, capture_output=True, text=True, cwd=str(root), env=env)
        code, out, err = proc.returncode, proc.stdout, proc.stderr
    else:
        code, out, err = run(argv, env)
    if code != 0:
        raise SetupError(f"docker compose config failed: {err.strip()}")
    return json.loads(out)


def _service_cpusets(config):
    found = {}
    services = config.get("services") or {}
    for service in STACK_SERVICES:
        if service not in services:
            raise SetupError(f"merged config has no service {service}")
        found[service] = services[service].get("cpuset") or ""
    return found


def check_plan_cpusets(stack_config, merged_config, cpuset_plan):
    """The stack file matches PLANS['lab'], and the merged config matches PLANS[cpuset_plan].

    Both comparisons run before `up`. A mismatch is CheckFailed in the step cpuset-check.
    """
    if cpuset_plan not in PLANS:
        raise SetupError(f"unknown cpuset plan {cpuset_plan}")
    stack_sets = _service_cpusets(stack_config)
    merged_sets = _service_cpusets(merged_config)
    for service in STACK_SERVICES:
        if cpu_set(stack_sets[service]) != cpu_set(PLANS["lab"][service]):
            raise CheckFailed(f"cpuset-check: {service} stack cpuset differs from the lab plan")
        if cpu_set(merged_sets[service]) != cpu_set(PLANS[cpuset_plan][service]):
            raise CheckFailed(f"cpuset-check: {service} merged cpuset differs from plan {cpuset_plan}")


def expected_stack(config, image_ids=None, *, cpuset_plan="lab"):
    """Limits from `config` (base file plus the override). Cpusets from PLANS[cpuset_plan], not from config."""
    if cpuset_plan not in PLANS:
        raise SetupError(f"unknown cpuset plan {cpuset_plan}")
    image_ids = image_ids or {}
    plan = PLANS[cpuset_plan]
    expected = {}
    for service in STACK_SERVICES:
        if service not in config.get("services", {}):
            raise SetupError(f"merged config has no service {service}")
        item = limits_of(config["services"][service])
        item["cpuset"] = plan[service]
        if service in image_ids:
            item["image_id"] = image_ids[service]
        expected[service] = item
    return expected


# --- cgroup and verify_stack ------------------------------------------------------------------------------------

def cgroup_relative(text):
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(":", 2)
        if len(parts) == 3 and parts[0] == "0" and parts[1] == "":
            path = parts[2] or "/"
            if not path.startswith("/"):
                path = "/" + path
            return path
    raise SetupError("cgroup file has no cgroup v2 line")


def cgroup_dir(pid, read_text):
    """Host cgroup directory of a container pid, from /proc/<pid>/cgroup."""
    relative = cgroup_relative(read_text(f"/proc/{pid}/cgroup"))
    return "/sys/fs/cgroup" + relative.rstrip("/")


def read_host_text(path):
    return pathlib.Path(path).read_text()


def read_cgroup_limits(pid, read_text):
    base = cgroup_dir(pid, read_text)
    return {
        "cpuset.cpus.effective": read_text(base + "/cpuset.cpus.effective").strip(),
        "cpu.max": read_text(base + "/cpu.max").strip(),
        "memory.max": read_text(base + "/memory.max").strip(),
    }


def _pids(value):
    if value is None:
        return 0
    return int(value)


def expected_pids_max(pids_limit):
    pids = _pids(pids_limit)
    return "max" if pids <= 0 else str(pids)


def verify_container(service, info, expected, read_text, record=None, check_pids_max=False):
    """Raise CheckFailed when this container's inspect or cgroup values differ from expected.

    migrate has exited by the time the stack is up (State.Pid 0) and has no cgroup to read.
    Its HostConfig and exit code are checked; long-running services keep the cgroup check.
    Returns the values read (P4-16): HostConfig CpusetCpus, NanoCpus, Memory, PidsLimit, the image id and, for a
    running container, the cgroup's cpuset.cpus.effective, cpu.max and memory.max. When `record` is a dict, each
    value is written into it as soon as it is read, before it is compared, so a refused container leaves the
    values that refused it.
    P5-15: with check_pids_max (a run that sets the pids_limit override) the cgroup's pids.max is read too and must
    be the expected pids_limit; without it nothing more is read than before.
    """
    seen = record if isinstance(record, dict) else {}
    host = info.get("HostConfig") or {}
    seen["HostConfig"] = {
        "CpusetCpus": host.get("CpusetCpus"),
        "NanoCpus": host.get("NanoCpus"),
        "Memory": host.get("Memory"),
        "PidsLimit": host.get("PidsLimit"),
    }
    seen["image_id"] = info.get("Image")
    if service == "migrate":
        seen["exit_code"] = (info.get("State") or {}).get("ExitCode")
    seen["cgroup"] = None
    if cpu_set(host.get("CpusetCpus")) != cpu_set(expected.get("cpuset")):
        raise CheckFailed(f"{service} cpuset differs")
    if int(host.get("NanoCpus") or 0) != int(expected.get("nano_cpus") or 0):
        raise CheckFailed(f"{service} nano_cpus differs")
    if int(host.get("Memory") or 0) != int(expected.get("memory") or 0):
        raise CheckFailed(f"{service} memory differs")
    if _pids(host.get("PidsLimit")) != _pids(expected.get("pids_limit")):
        raise CheckFailed(f"{service} pids_limit differs")
    if "image_id" in expected and info.get("Image") != expected["image_id"]:
        raise CheckFailed(f"{service} image id differs")
    if service == "migrate":
        exit_code = (info.get("State") or {}).get("ExitCode")
        if exit_code != 0:
            raise CheckFailed(f"{service} exit code differs")
        return seen
    pid = (info.get("State") or {}).get("Pid")
    if not pid:
        raise SetupError(f"{service} has no pid")
    live = read_cgroup_limits(pid, read_text)
    seen["cgroup"] = dict(live)
    if cpu_set(live["cpuset.cpus.effective"]) != cpu_set(expected.get("cpuset")):
        raise CheckFailed(f"{service} cpuset.cpus.effective differs")
    if live["cpu.max"] != expected_cpu_max(expected.get("nano_cpus")):
        raise CheckFailed(f"{service} cpu.max differs")
    if live["memory.max"] != expected_memory_max(expected.get("memory")):
        raise CheckFailed(f"{service} memory.max differs")
    if check_pids_max:
        pids_max = read_text(cgroup_dir(pid, read_text) + "/pids.max").strip()
        seen["cgroup"]["pids.max"] = pids_max
        if pids_max != expected_pids_max(expected.get("pids_limit")):
            raise CheckFailed(f"{service} pids.max differs")
    return seen


def verify_stack(containers, expected, *, inspect_container, read_text, record=None, check_pids_max=()):
    """Check every started container before anything is measured. containers maps service to container id.

    Returns {service: values read} (verify_container), the record P4-16 writes into run.json as verified_stack.
    When `record` is a dict it is filled while the check runs, so a refusal keeps what was read up to it.
    check_pids_max (P5-15) names the services whose cgroup pids.max is read and checked as well.
    """
    seen = record if isinstance(record, dict) else {}
    for service, container_id in containers.items():
        if service not in expected:
            raise CheckFailed(f"{service} differs")
        info = inspect_container(container_id)
        if isinstance(info, list):
            info = info[0]
        seen[service] = {}
        if service in check_pids_max:
            verify_container(service, info, expected[service], read_text, record=seen[service], check_pids_max=True)
        else:
            verify_container(service, info, expected[service], read_text, record=seen[service])
    for service in expected:
        if service not in containers:
            raise CheckFailed(f"{service} differs")
    return seen


def docker_inspect_container(container_id, capture=None):
    capture = capture or labkit.capture
    code, out, err = capture(["docker", "inspect", container_id])
    if code != 0:
        raise SetupError(f"docker inspect {container_id} failed: {err.strip()}")
    data = json.loads(out)
    return data[0] if isinstance(data, list) else data


def inspect_project_containers(project, capture=None):
    """{service: inspect dict} for every container of the compose project."""
    capture = capture or labkit.capture
    code, out, err = capture(["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"])
    if code != 0:
        raise SetupError(f"docker ps failed: {err.strip()}")
    ids = [line.strip() for line in out.splitlines() if line.strip()]
    if not ids:
        return {}
    code, out, err = capture(["docker", "inspect", *ids])
    if code != 0:
        raise SetupError(f"docker inspect failed: {err.strip()}")
    found = {}
    for item in json.loads(out):
        service = ((item.get("Config") or {}).get("Labels") or {}).get("com.docker.compose.service")
        if service:
            found[service] = item
    return found


def container_address(info, project):
    """An address of the container on the compose project network. Published ports are not used."""
    networks = (info.get("NetworkSettings") or {}).get("Networks") or {}
    ranked = []
    for name, net in networks.items():
        ip = net.get("IPAddress")
        if not ip:
            continue
        rank = 0 if name == f"{project}_default" or name.startswith(project + "_") else 1
        ranked.append((rank, ip))
    if not ranked:
        raise SetupError("container has no address on the project network")
    ranked.sort()
    return ranked[0][1]


def http_status(url, timeout=2):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


def wait_readyz(address, port, get=None, timeout_s=180, interval_s=0.2, sleep=time.sleep, clock=time.monotonic):
    """GET http://address:port/readyz until 200. address is the container address, not a published port."""
    get = get or http_status
    deadline = clock() + timeout_s
    url = f"http://{address}:{port}/readyz"
    last = None
    while True:
        try:
            status = get(url)
        except Exception as exc:
            status = None
            last = exc
        if status == 200:
            return url
        if clock() >= deadline:
            raise SetupError(f"{url} did not return 200 ({last})")
        sleep(interval_s)


def stack_environment(base, side, device_side, images):
    env = dict(base)
    env.update(image_env_vars(side, device_side, images))
    return env


def _compose_runner_call(runner, argv, env):
    result = runner(argv, env)
    if isinstance(result, int) or result is None:
        return (0 if result is None else result), "", ""
    if not isinstance(result, tuple) or len(result) != 3:
        raise SetupError("compose runner must return an exit code or (code, out, err)")
    return result


def claim_empty_project(project, attempt):
    """Called with the lab lock held, immediately before the first creating command."""
    labkit.refuse_existing_project(project)
    if attempt is not None:
        if not hasattr(attempt, "owned_projects"):
            attempt.owned_projects = set()
        attempt.owned_projects.add(project)


# P5-15 AM2.1: what the application containers looked like when the stack did not start.
SETUP_STATE_LOG_TAIL = 400
SETUP_STATE_FIELDS = ("status", "health", "oom_killed", "exit_code", "restart_count", "oom_lines")


def container_setup_state(info, log_text):
    """One application container's setup_state row: docker inspect's State.Status, State.Health.Status (None
    without a health check), State.OOMKilled, State.ExitCode and RestartCount, and the number of log-tail lines
    that name OutOfMemoryError (None when the log was not read)."""
    state = info.get("State") or {}
    return {
        "status": state.get("Status"),
        "health": (state.get("Health") or {}).get("Status"),
        "oom_killed": state.get("OOMKilled"),
        "exit_code": state.get("ExitCode"),
        "restart_count": info.get("RestartCount"),
        "oom_lines": None if log_text is None else sum(1 for line in log_text.splitlines()
                                                       if "OutOfMemoryError" in line),
    }


def record_setup_state(attempt, project, inspect_project, capture=None):
    """AM2.1: inspect the project's application containers before cleanup and record run.json's setup_state
    {service: row} (container_setup_state). Never raises: a failure to inspect is recorded as setup_state_error,
    a log that cannot be read leaves oom_lines None with log_error. The attempt still fails at its step."""
    capture = capture or labkit.capture
    states = {}
    attempt.record["setup_state"] = states
    try:
        found = inspect_project(project)
    except Exception as exc:
        attempt.record["setup_state_error"] = f"{type(exc).__name__}: {exc}"
        return states
    for service in APP_SERVICES:
        info = found.get(service)
        if info is None:
            states[service] = {"error": "no container"}
            continue
        code, out, err = capture(["docker", "logs", "--tail", str(SETUP_STATE_LOG_TAIL), info.get("Id") or ""])
        row = container_setup_state(info, (str(out) + "\n" + str(err)) if code == 0 else None)
        if code != 0:
            row["log_error"] = f"docker logs exited {code}: {str(err).strip()[:200]}"
        states[service] = row
    return states


def up(side, label, *, root, device_side="go", override_path=None, images=None, env=None, attempt=None,
       run_compose=None, inspect_project=None, http_get=None, ready_timeout=180, capture=None,
       stack_file=None, cpuset_plan="lab", clock=time.monotonic, wall_ns=time.time_ns):
    """Start frj-<label> from an empty project and wait for /readyz on the project network.

    Refuses a project that already has resources. Does not add a published port. Records each service's
    container id, name, network address, image id and State.StartedAt on the attempt when one is given.
    A READYZ service also records ready_monotonic and ready_wall_ns immediately after its own wait_readyz.
    Before anything is started, the stack file's cpusets must equal PLANS['lab'] and the merged
    config (stack file plus the override) must equal PLANS[cpuset_plan]. `up -d --wait` lists the
    long-running services; migrate runs as their dependency and its exit code is recorded.
    images.json is required. There is no fallback tag.
    """
    if images is None:
        raise SetupError("images.json is required")
    if side not in ("go", "java"):
        raise SetupError(f"side must be go or java, got {side!r}")
    project = labkit.project_name(label)
    root = pathlib.Path(root)
    if images is not None:
        base_env = dict(os.environ if env is None else env)
        env = stack_environment(base_env, side, device_side, images)
    stage = attempt.stage("cpuset-check") if attempt is not None else contextlib.nullcontext()
    with stage:
        try:
            if run_compose is None:
                stack_cfg = merged_config(root, None, env=env, stack_file=stack_file)
                merged_cfg = merged_config(root, override_path, env=env, stack_file=stack_file)
            else:
                def _run(argv, env_arg):
                    return _compose_runner_call(run_compose, argv, env_arg)
                stack_cfg = merged_config(root, None, env=env, run=_run, stack_file=stack_file)
                merged_cfg = merged_config(root, override_path, env=env, run=_run, stack_file=stack_file)
            check_plan_cpusets(stack_cfg, merged_cfg, cpuset_plan)
        except (CheckFailed, SetupError) as exc:
            if attempt is not None:
                attempt.fail_step("cpuset-check", exc, exit_code=1 if isinstance(exc, CheckFailed) else 2)
            raise
    claim_empty_project(project, attempt)
    if inspect_project is None:
        inspect_project = lambda _project: inspect_project_containers(project, capture)
    argv = compose_up_argv(project, root, override_path, stack_file)
    if run_compose is None:
        log = (attempt.out / "compose-up.log") if attempt is not None else root / "build" / "perf" / label / "compose-up.log"
        code = labkit.run_logged(argv, log, root, env=env, timeout=900, attempt=attempt)
    else:
        code = _compose_runner_call(run_compose, argv, env)[0]
    if code not in (0, None):
        if attempt is not None:
            record_setup_state(attempt, project, inspect_project, capture)
            attempt.save()
        raise SetupError(f"compose up exited {code}")
    found = inspect_project(project)
    records = {}
    for service in STACK_SERVICES:
        info = found.get(service)
        if info is None:
            raise SetupError(f"service {service} has no container")
        if service == "migrate":
            try:
                address = container_address(info, project)
            except SetupError:
                address = None
        else:
            address = container_address(info, project)
        state = info.get("State") or {}
        records[service] = {
            "container_id": info.get("Id"),
            "name": (info.get("Name") or "").lstrip("/"),
            "address": address,
            "image_id": info.get("Image"),
            "started_at": state.get("StartedAt"),
        }
        if service == "migrate":
            records[service]["exit_code"] = state.get("ExitCode")
            if attempt is not None:
                attempt.record["migrate_exit_code"] = state.get("ExitCode")
        if service in READYZ:
            try:
                wait_readyz(address, READYZ[service], http_get or http_status, timeout_s=ready_timeout)
            except SetupError:
                if attempt is not None:
                    record_setup_state(attempt, project, inspect_project, capture)
                    attempt.save()
                raise
            records[service]["ready_monotonic"] = clock()
            records[service]["ready_wall_ns"] = wall_ns()
            records[service]["readyz_port"] = READYZ[service]
    if attempt is not None:
        attempt.record["project"] = project
        attempt.record["side"] = side
        attempt.record["device_side"] = device_side
        attempt.record["services"] = records
        attempt.save()
    return records


def down(label, root, override_path=None, *, attempt=None, run_compose=None, residual=None, env=None,
         stack_file=None):
    """Remove the project, its containers, networks and volumes, then return residual problems."""
    project = labkit.project_name(label)
    root = pathlib.Path(root)
    if attempt is not None and project not in getattr(attempt, "owned_projects", ()):
        return []
    argv = compose_down_argv(project, root, override_path, stack_file)
    if run_compose is None:
        log = (attempt.out / "compose-down.log") if attempt is not None else root / "build" / "perf" / label / "compose-down.log"
        code = labkit.run_logged(argv, log, root, env=env, timeout=900, attempt=attempt)
    else:
        code = _compose_runner_call(run_compose, argv, env)[0]
    problems = list((residual or labkit.residual_problems)(project) or [])
    if code not in (0, None):
        problems.insert(0, f"compose down exited {code}")
    if not problems and attempt is not None:
        attempt.owned_projects.discard(project)
    return problems


def _service_image_ref(service, side, device_side, images, image_tags):
    if image_tags and service in image_tags:
        return image_tags[service]
    if images is None:
        raise SetupError(f"no image for {service}")
    which = device_side if service in DEVICE_SERVICES else side
    index = index_images(images)
    key = SERVICE_IMAGE.get(service)
    rec = index.get((key, which)) if key else None
    if rec is None:
        raise SetupError(f"images.json has no {service} {which} image")
    return rec["tag"]


def flag_allowed(name, experiment_parameters):
    """A cap is named by its flag name (MaxHeapSize) or the -XX: spelling, with or without + or -."""
    allowed = set(experiment_parameters or ())
    return (name in allowed or f"-XX:{name}" in allowed
            or f"-XX:+{name}" in allowed or f"-XX:-{name}" in allowed)


def parse_flag_value(text):
    if text == "true":
        return True
    if text == "false":
        return False
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    return text


def parse_flags_final(text):
    """{name: (value, origin)} from PrintFlagsFinal output. origin is the last {...} group."""
    found = {}
    for line in text.splitlines():
        if "=" not in line or "{" not in line:
            continue
        groups = re.findall(r"\{([^{}]*)\}", line)
        if len(groups) < 1:
            continue
        left, _, right = line.partition("=")
        tokens = left.split()
        if len(tokens) < 2:
            continue
        name = tokens[-1]
        if not name[:1].isalpha():
            continue
        value_text = re.sub(r"(\s*\{[^{}]*\})+\s*$", "", right).strip()
        if value_text == "":
            continue
        found[name] = (parse_flag_value(value_text), groups[-1].strip())
    return found


# Origins JDK 25 uses for values it chose itself. Anything else is a user-given option:
# command line, environment (JAVA_TOOL_OPTIONS / JDK_JAVA_OPTIONS), or another origin a
# later JDK uses for an option given that way. See the contract's amendments.
_NON_CAP_ORIGINS = frozenset({"default", "ergonomic"})


def cap_names(image_flags):
    """User-given flags from the image-only run, plus the heap and stack caps.

    A flag is a cap when its origin is ``command line`` or ``environment``, or any other
    origin that is not ``default`` or ``ergonomic``. JDK 25 reports options set through
    JAVA_TOOL_OPTIONS as ``environment``. ALWAYS_CAPS are included even when their origin
    is ergonomic. ``default`` and ``ergonomic`` are not caps.
    """
    names = []
    for name, (_value, origin) in image_flags.items():
        if origin not in _NON_CAP_ORIGINS and name not in names:
            names.append(name)
    for name in ALWAYS_CAPS:
        if name not in names:
            names.append(name)
    return names


def compare_final_flags(image_text, generated_text, *, image_jto, appended="", experiment_parameters=None):
    """Refuse a cap whose final value changed and that prereg does not name, and a reset -D key.

    Returns the SHA-256 of each output and the caps with both values.
    """
    reject_reset_options(image_jto, appended, experiment_parameters)
    image_flags = parse_flags_final(image_text)
    generated_flags = parse_flags_final(generated_text)
    caps = []
    for name in cap_names(image_flags):
        if name not in image_flags or name not in generated_flags:
            raise SetupError(f"flag {name} is missing from PrintFlagsFinal")
        left = image_flags[name][0]
        right = generated_flags[name][0]
        caps.append({"name": name, "image": left, "generated": right})
        if left != right and not flag_allowed(name, experiment_parameters):
            raise SetupError(f"flag {name} final value differs")
    return {
        "image_sha256": hashlib.sha256(image_text.encode()).hexdigest(),
        "generated_sha256": hashlib.sha256(generated_text.encode()).hexdigest(),
        "caps": caps,
    }


def _cpus_flag(nano):
    """`--cpus` text for a NanoCpus value. 1000000000 is `1`, 500000000 is `0.5`."""
    nano = int(nano)
    whole, rem = divmod(nano, 1_000_000_000)
    if rem == 0:
        return str(whole)
    return f"{nano / 1_000_000_000:.9f}".rstrip("0").rstrip(".")


def _limit_argv(limits):
    """docker run flags for one expected_stack row. Empty cpuset, nano 0 and memory 0 add nothing."""
    argv = []
    cpuset = str(limits.get("cpuset") or "").strip()
    if cpuset:
        argv += ["--cpuset-cpus", cpuset]
    nano = int(limits.get("nano_cpus") or 0)
    if nano > 0:
        argv += ["--cpus", _cpus_flag(nano)]
    memory = int(limits.get("memory") or 0)
    if memory > 0:
        argv += ["--memory", str(memory)]
    return argv


def _limits_record(row):
    """The cpuset, CPU and memory copied into the flags report."""
    return {
        "cpuset": str(row.get("cpuset") or ""),
        "nano_cpus": int(row.get("nano_cpus") or 0),
        "memory": int(row.get("memory") or 0),
    }


def print_flags_final(image, jto, label, n, *, limits=None, attempt=None, run=None, remove=None):
    """Run java -XX:+PrintFlagsFinal -version in the image, under that service's limits.

    `limits` is the expected_stack row for the service (cpuset, nano_cpus, memory). None is a
    SetupError before a container name is registered or a command runs. The container has no
    network. Docker writes its immutable container ID to a fresh private cidfile. Only
    an ID from that file can become a cleanup target, including after a failed start.
    """
    if not isinstance(limits, dict):
        raise SetupError("print flags final requires the service limits")
    name = f"frj-{label}-flags-{n}"
    with tempfile.TemporaryDirectory() as directory:
        cidfile = pathlib.Path(directory) / "container.id"
        argv = [
            "docker", "run", "--rm", "--cidfile", str(cidfile), "--name", name, "--pull", "never",
            "--label", f"com.docker.compose.project={labkit.project_name(label)}", "--network", "none",
            *_limit_argv(limits),
            "-e", f"JAVA_TOOL_OPTIONS={jto}", "--entrypoint", "java", image,
            "-XX:+PrintFlagsFinal", "-version",
        ]
        try:
            if run is None:
                code, out, err = labkit.capture(argv, timeout=180, attempt=attempt)
            else:
                code, out, err = run(argv)
            if code != 0:
                raise SetupError(f"{name} print flags final exited {code}")
            return out
        finally:
            if cidfile.exists():
                cid = cidfile.read_text().strip()
                if cid:
                    if not re.fullmatch(r"[0-9a-f]{64}", cid):
                        raise SetupError("invalid flags container ID")
                    if attempt is not None:
                        if not hasattr(attempt, "flag_containers"):
                            attempt.flag_containers = []
                        attempt.flag_containers.append(cid)
                    problem = _remove_flag_container(cid, remove)
                    if problem:
                        raise SetupError(problem)
                    if attempt is not None:
                        attempt.flag_containers.remove(cid)


def _remove_flag_container(cid, remove):
    if not re.fullmatch(r"[0-9a-f]{64}", cid):
        return "invalid flags container ID"
    argv = ["docker", "rm", "-f", cid]
    code, _, err = labkit.capture(argv, timeout=60) if remove is None else remove(argv)
    if code and "no such container" not in (err or "").lower():
        return f"docker rm -f {cid} exited {code}"


def remove_flag_containers(attempt, remove=None):
    """Retry cleanup of IDs acquired by the flags helper."""
    problems = []
    for cid in list(getattr(attempt, "flag_containers", [])):
        problem = _remove_flag_container(cid, remove)
        if problem:
            problems.append(problem)
        else:
            attempt.flag_containers.remove(cid)
    return problems


def collect_final_flags(made, label, directory, *, side, device_side, images, image_tags,
                        experiment_parameters, print_flags, attempt, limits):
    """Write flags-image.txt and flags-generated.txt and return their hashes and cap values.

    `limits` maps each service to the expected_stack row used for both PrintFlagsFinal runs.
    The report stores that row's cpuset, nano_cpus and memory on services[<service>]["limits"].
    """
    if not isinstance(limits, dict):
        raise SetupError("limits are required")
    directory = pathlib.Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    printer = print_flags or (
        lambda image, jto, flag_label, n, row: print_flags_final(
            image, jto, flag_label, n, limits=row, attempt=attempt))
    items = list(made["java_tool_options"].items())
    services = {}
    for index, (service, row) in enumerate(items):
        service_limits = limits.get(service)
        if not isinstance(service_limits, dict):
            raise SetupError(f"no limits for {service}")
        image = _service_image_ref(service, side, device_side, images, image_tags)
        image_name = "flags-image.txt" if len(items) == 1 else f"flags-image-{service}.txt"
        generated_name = "flags-generated.txt" if len(items) == 1 else f"flags-generated-{service}.txt"
        image_text = printer(image, row["image"], label, index * 2, service_limits)
        generated_text = printer(image, row["generated"], label, index * 2 + 1, service_limits)
        (directory / image_name).write_text(image_text)
        (directory / generated_name).write_text(generated_text)
        compared = compare_final_flags(
            image_text, generated_text, image_jto=row["image"], appended=row["appended"],
            experiment_parameters=experiment_parameters)
        compared["limits"] = _limits_record(service_limits)
        services[service] = compared
    report = {"services": services}
    if len(services) == 1:
        only = next(iter(services.values()))
        report.update(image_sha256=only["image_sha256"], generated_sha256=only["generated_sha256"], caps=only["caps"])
    return report


def _pair_run(prereg, variant, letter, kind):
    """One run's parameter record from prereg.json and one variant."""
    image_set = variant.get("image_set")
    if isinstance(image_set, dict):
        side, source = image_set_identity(image_set)
    else:
        side, source = image_set_identity({"image_set": image_set, "images": variant.get("images")})
    overrides = copy.deepcopy(variant["overrides"] if "overrides" in variant else prereg.get("overrides"))
    parameters = copy.deepcopy(variant["parameters"] if "parameters" in variant else prereg.get("parameters"))
    limits = variant.get("limits", MISSING)
    if limits is MISSING:
        limits = _with_variant(prereg, {"variant": letter}, "limits")
    run = {
        "kind": kind,
        "variant": letter,
        "image_set": side,
        "device_side": variant.get("device_side", prereg.get("device_side", "go")),
        "overrides": overrides if isinstance(overrides, dict) else {},
        "parameters": parameters if isinstance(parameters, dict) else {},
        "fingerprint": variant.get("fingerprint", prereg.get("fingerprint")),
        "cpusets": copy.deepcopy(_pair_cpusets(prereg, variant, letter)),
        "limits": copy.deepcopy(limits),
    }
    if source is not None:
        run["images"] = source
        run["image_ids"] = {rec["tag"]: rec["image_id"] for rec in load_images(source)}
    else:
        run["image_ids"] = copy.deepcopy(variant.get("image_ids", prereg.get("image_ids")))
    return run


def _pair_cpusets(prereg, variant, letter):
    """The variant's cpusets, else prereg.json's; a gateway_cpus variant takes its plan's cpusets (P5-1)."""
    if "cpusets" in variant:
        return variant["cpusets"]
    if prereg.get("variant_key") == "gateway_cpus" and prereg.get("kind") in JAVA_KINDS:
        return _with_variant(prereg, {"variant": letter}, "cpusets")
    return prereg.get("cpusets")


def _only_pairs(only_pairs, n):
    """The pair indices to run: every pair when None, else a non-empty list of distinct ints in range(n)."""
    if only_pairs is None:
        return set(range(n))
    if not isinstance(only_pairs, (list, tuple)) or not only_pairs:
        raise SetupError("only_pairs must be a non-empty list of pair indices")
    chosen = set()
    for k in only_pairs:
        if isinstance(k, bool) or not isinstance(k, int) or not 0 <= k < n:
            raise SetupError(f"only_pairs index {k!r} is not a pair of 0..{n - 1}")
        if k in chosen:
            raise SetupError(f"only_pairs names pair {k} twice")
        chosen.add(k)
    return chosen


def run_pairs(prereg_path, variants, n, first, *, label_prefix, run_measurement=None, root=None, env=None,
              manifest=None, experiment_parameters=None, measure=None, set_affinity=None, get_affinity=None,
              save_host_state=None, inspect_image=None, lock=None, ledger=None, run_compose=None,
              cell=None, only_pairs=None):
    """AB/BA driver. Validate every pair before the first attempt, then run them in pairs() order.

    Labels are `<label prefix>p<k>-<letter>` with the letter in lower case (`p0-a`, `p0-b`).
    Each label is checked with labkit.project_name before the first attempt. A bad prefix
    raises SetupError and starts nothing. Every variant needs an images.json path. A refused
    plan starts nothing. Returns the exit codes. `measure` is forwarded on every runner call.
    The default runner passes that variant's images.json. When prereg.json is present, the
    allowed flag names are its experiment_parameters list.

    P4-16: `cell` names a prereg.json cell (cell_view); pairs and first are then read from the cell's
    parameters and every runner call carries prereg_cell. `only_pairs` runs only those pair indices, each
    in the order pairs(n, first) gives that pair and recording its real index; n stays the preregistered
    count. A repeat needs a new label prefix, so every attempt directory is new. Both default to the frozen
    behaviour (top-level prereg, every pair).
    """
    if not isinstance(variants, dict) or not {"A", "B"} <= set(variants):
        raise SetupError("variants must name A and B")
    path = pathlib.Path(prereg_path)
    prereg_file, digest = read_prereg(path)
    allowed_flags = _experiment_parameters(prereg_file, experiment_parameters)
    prereg = cell_view(prereg_file, cell)
    if prereg.get("kind") in JAVA_KINDS and prereg.get("variant_key") is not None:
        check_variant_key(prereg.get("variant_key"))
        for letter, value in sorted((prereg.get("variants") or {}).items()):
            check_variant_value(prereg.get("variant_key"), value)
    for letter in ("A", "B"):
        _variant_images_path(variants[letter])
    derived = derive_kind(variants["A"], variants["B"], prereg)
    if derived == "java-only" and prereg.get("variant_key") is not None:
        check_group_variants(prereg.get("variant_key"), prereg.get("variants") or {})
    if prereg.get("kind") != derived:
        raise CheckFailed("kind differs")
    schedule = prereg.get("parameters") or {}
    if type(schedule.get("pairs")) is not int or schedule["pairs"] != n or n <= 0:
        raise CheckFailed("pairs differs")
    if first not in ("A", "B") or schedule.get("first") != first:
        raise CheckFailed("first differs")
    chosen = _only_pairs(only_pairs, n)
    planned = []
    for k, letter in pairs(n, first):
        if k not in chosen:
            continue
        if letter not in variants:
            raise SetupError(f"variants has no {letter}")
        label = f"{label_prefix}p{k}-{letter.lower()}"
        _require_run_label(label)
        run = _pair_run(prereg, variants[letter], letter, derived)
        if cell is not None:
            run["prereg_cell"] = cell
        planned.append((k, letter, label, run))
    by_pair = {}
    for k, letter, _label, run in planned:
        by_pair.setdefault(k, {})[letter] = run
    for k in sorted(by_pair):
        group = by_pair[k]
        check_pair(group["A"], group["B"], prereg)
        for run in group.values():
            _check_prereg_values(prereg_file, run)
    runner = run_measurement if run_measurement is not None else _run_pair_measurement
    hooks = {
        "set_affinity": set_affinity,
        "get_affinity": get_affinity,
        "save_host_state": save_host_state,
        "inspect_image": inspect_image,
        "lock": lock,
        "ledger": ledger,
        "run_compose": run_compose,
    }
    codes = []
    for k, letter, label, run in planned:
        call = {
            "side": run["image_set"],
            "kind": run["kind"],
            "device_side": run["device_side"],
            "override_kwargs": run["overrides"],
            "prereg_path": path,
            "planned_digest": digest,
            "pair": k, "n": n, "first": first,
            "parameters": run["parameters"],
            "variant": letter,
            "images_id": run.get("images"),
            "root": root,
            "env": env,
            "manifest": manifest,
            "experiment_parameters": allowed_flags,
            "measure": measure,
        }
        if cell is not None:
            call["prereg_cell"] = cell
        for name in _PAIR_HOOKS:
            if hooks[name] is not None:
                call[name] = hooks[name]
        codes.append(runner(label, **call))
    return codes


SAMPLER_KINDS = ("cgroup", "pgconn", "host")
SAMPLER_CPUS = (28, 29, 30, 31)
# The runner, the samplers and the quiet-window monitor share these cores.
RUNNER_CPUS = (28, 29, 30, 31)
SAMPLER_SCRIPT = ROOT / "java" / "perf" / "samplers.py"
_PAIR_HOOKS = (
    "set_affinity", "get_affinity", "save_host_state", "inspect_image",
    "lock", "ledger", "run_compose",
)


def pin_runner(attempt=None, set_affinity=os.sched_setaffinity, get_affinity=os.sched_getaffinity):
    """Pin this process to RUNNER_CPUS and read the affinity back.

    A host that does not end up on exactly those CPUs raises SetupError. When an attempt
    is given, its run record stores runner_cpus as [28, 29, 30, 31]. A measure callback
    running inside this process stays on these CPUs; a load generator it starts has to
    set its own affinity to CPUs 20-27.
    """
    wanted = set(RUNNER_CPUS)
    set_affinity(0, wanted)
    got = set(get_affinity(0))
    if got != wanted:
        raise SetupError(f"runner affinity {sorted(got)} is not {list(RUNNER_CPUS)}")
    if attempt is not None and hasattr(attempt, "record"):
        attempt.record["runner_cpus"] = list(RUNNER_CPUS)
    return list(RUNNER_CPUS)


def record_host_state(attempt, root, when, save=None):
    """Write host-state-<when>.txt for this attempt. `when` is before or after.

    `save` defaults to labkit.save_host_state(root, label, path). A non-zero exit is
    SetupError. Callers record an after-failure as a cleanup problem instead of raising.
    """
    if when not in ("before", "after"):
        raise SetupError(f"host-state moment must be before or after, got {when!r}")
    path = pathlib.Path(attempt.out) / f"host-state-{when}.txt"
    saver = save or labkit.save_host_state
    code = saver(root, attempt.label, path)
    if code not in (0, None):
        raise SetupError(f"host-state {when} exited {code}")
    return path


def resolve_experiment_parameters(prereg_path, supplied):
    """Allowed flag names for the final-flag check.

    Without a prereg, the caller's list is used as given. With a prereg, the list is
    prereg.json's experiment_parameters (a list, default empty). A caller list that
    differs raises CheckFailed before anything starts.
    """
    if prereg_path is None:
        return supplied
    prereg, _ = read_prereg(prereg_path)
    return _experiment_parameters(prereg, supplied)


def _experiment_parameters(prereg, supplied):
    listed = prereg.get("experiment_parameters", [])
    if listed is None:
        listed = []
    if not isinstance(listed, list):
        raise SetupError("experiment_parameters must be a list")
    if supplied is not None and list(supplied) != list(listed):
        raise CheckFailed("experiment_parameters differs")
    return list(listed)


def _variant_images_path(variant):
    """The images.json path a variant passes to the runner. Missing is SetupError."""
    if not isinstance(variant, dict):
        raise SetupError("images.json is required")
    source = variant.get("images")
    image_set = variant.get("image_set")
    if source is None and isinstance(image_set, dict):
        source = image_set.get("images", image_set.get("images_json"))
    if not source:
        raise SetupError("images.json is required")
    return source


def _require_run_label(label):
    """Refuse a label labkit would refuse, as SetupError, before an attempt starts."""
    try:
        labkit.project_name(label)
    except SystemExit as exc:
        raise SetupError(f"label {label} is refused") from exc


def _sampler_record_path(attempt, out_dir, csv_path):
    """A path relative to the attempt directory, so the run file does not keep a local directory."""
    csv_path = pathlib.Path(csv_path)
    bases = []
    base = getattr(attempt, "out", None)
    if base is not None:
        bases.append(pathlib.Path(base))
    bases.append(pathlib.Path(out_dir))
    resolved = csv_path.resolve()
    for candidate in bases:
        try:
            return str(resolved.relative_to(candidate.resolve()))
        except ValueError:
            continue
    return csv_path.name


def start_samplers(attempt, containers, out_dir, *, inspect_container=None, popen=None, cpus=None,
                   root="/", env=None):
    """Start one sampler process per kind after the stack is up and verified.

    `containers` maps a service to a container id or to the record `up` returns
    (container_id, name, address). Each child is `python3 java/perf/samplers.py <kind>`.
    Pids are kept on the attempt so cleanup can stop them on every exit path.
    """
    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    inspect_container = inspect_container or docker_inspect_container
    described = []
    for service, item in containers.items():
        if isinstance(item, dict):
            pid = item.get("pid")
            name = item.get("name") or ""
            address = item.get("address")
            container_id = item.get("container_id") or item.get("id")
        else:
            pid, name, address, container_id = None, "", None, item
        if not pid:
            info = inspect_container(container_id)
            if isinstance(info, list):
                info = info[0]
            pid = (info.get("State") or {}).get("Pid") or 0
            name = name or (info.get("Name") or "").lstrip("/")
        described.append({
            "service": service,
            "name": name,
            "id": container_id,
            "pid": int(pid or 0),
            "address": address,
        })
    addresses = {row["address"]: row["service"] for row in described if row.get("address")}
    spec_path = out_dir / "sampler-containers.json"
    spec_path.write_text(json.dumps({"containers": described, "addresses": addresses}) + "\n")
    postgres = next((row["name"] or row["id"] for row in described if row["service"] == "postgres" and row["pid"]), "")
    chosen = tuple(cpus) if cpus is not None else SAMPLER_CPUS
    cpu_text = ",".join(str(cpu) for cpu in chosen)
    entries = list(getattr(attempt, "sampler_procs", None) or [])
    attempt.sampler_procs = entries
    launch = popen or subprocess.Popen
    for kind in SAMPLER_KINDS:
        if kind == "pgconn" and not postgres:
            continue
        csv_path = out_dir / f"{kind}.csv.gz"
        log_path = out_dir / f"{kind}.log"
        log_handle = open(log_path, "w")
        cmd = [sys.executable, str(SAMPLER_SCRIPT), kind, "--out", str(csv_path), "--spec", str(spec_path),
               "--root", root, "--cpus", cpu_text]
        if kind == "pgconn":
            cmd.extend(["--postgres", postgres])
        try:
            proc = launch(cmd, stdout=log_handle, stderr=subprocess.STDOUT, start_new_session=True, env=env)
        except Exception:
            log_handle.close()
            raise
        entries.append({"kind": kind, "proc": proc, "log": log_handle, "csv": str(csv_path)})
    if hasattr(attempt, "record"):
        attempt.record["samplers"] = [
            {"kind": entry["kind"], "pid": entry["proc"].pid,
             "csv": _sampler_record_path(attempt, out_dir, entry["csv"])}
            for entry in entries
        ]
        save = getattr(attempt, "save", None)
        if save is not None:
            save()
    return entries


def stop_samplers(attempt, timeout=10):
    """SIGTERM each sampler, wait, then SIGKILL after `timeout`. A second call is a no-op."""
    entries = list(getattr(attempt, "sampler_procs", None) or [])
    if not entries:
        return
    for entry in entries:
        proc = entry["proc"]
        if proc.poll() is None:
            try:
                proc.send_signal(signal.SIGTERM)
            except OSError:
                pass
    deadline = time.monotonic() + timeout
    for entry in entries:
        proc = entry["proc"]
        if proc.poll() is not None:
            continue
        remaining = deadline - time.monotonic()
        try:
            proc.wait(timeout=max(0.1, remaining))
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
    for entry in entries:
        log_handle = entry.get("log")
        if log_handle is not None:
            try:
                log_handle.close()
            except OSError:
                pass
    attempt.sampler_procs = []


def _jvmrec():
    directory = str(pathlib.Path(__file__).resolve().parent)
    if directory not in sys.path:
        sys.path.insert(0, directory)
    import jvmrec
    return jvmrec


def jvm_record_plan(override_parameters):
    """{service: [record kinds]} the run's java_opts_append asks for (jvmrec.plan_for); {} when it asks for none.

    A run without java_opts_append (every phase-4 run but the Java-only self-test cells) never loads jvmrec.
    """
    appended = (override_parameters or {}).get("java_opts_append")
    if not appended:
        return {}
    try:
        return _jvmrec().plan_for(appended)
    except ValueError as exc:
        # P5-15: jdk.NativeMemoryUsage events requested without native memory tracking.
        raise SetupError(str(exc)) from exc


def collect_jvm_records(attempt, plan, records, code=0, collect=None, images=None):
    """Read the planned JVM records before teardown, in the step jvm-records, into <attempt>/jvm/ and run.json's
    jvm_records; the stack's device-sim containers are passed as the clients to stop before an NMT stop. A missing or truncated record fails the attempt (CheckFailed, exit 1); when measure already
    returned a failing code, the read error is recorded as jvm_records_error and the measure failure stands.
    P5-15 AM5.1: when a service has the classload record, images (the attempt's images.json) gives each service's
    application class index (jvmrec.class_indexes, the images tool's app_class_index) to the collector."""
    jvmrec = _jvmrec()
    collect = collect or jvmrec.collect
    with attempt.stage("jvm-records"):
        try:
            # The device simulators are the stack's gRPC clients: they are stopped before an NMT stop (jvmrec).
            clients = [service for service in DEVICE_SERVICES if service in (records or {})]
            # The bounds come from the options actually appended (a cell may preregister other rotation sizes).
            appended = (attempt.record.get("overrides") or {}).get("java_opts_append") or None
            extra = {}
            if images is not None and any("classload" in kinds for kinds in plan.values()):
                services = [service for service, kinds in plan.items() if "classload" in kinds]
                extra["class_indexes"] = jvmrec.class_indexes(images, services, SERVICE_IMAGE)
            attempt.record["jvm_records"] = collect(attempt.out / "jvm", plan, records, clients=clients,
                                                    appended=appended, **extra)
            # P5-15 item 5a: the settings file each jfr record was made with, next to the record.
            for service, entry in ((attempt.record.get("overrides") or {}).get("jvm_settings") or {}).items():
                if service in attempt.record["jvm_records"]:
                    attempt.record["jvm_records"][service]["settings"] = copy.deepcopy(entry)
            if attempt.record.get("diagnostic"):
                import methodtrace
                methodtrace.collect(attempt.out / "jvm", attempt.record["jvm_records"], appended or {})
            attempt.record["jvm_records_dir"] = "jvm"
        except jvmrec.RecordError as exc:
            if code != 0:
                attempt.record["jvm_records_error"] = str(exc)
                return
            attempt.fail_step("jvm-records", exc, exit_code=1)
            raise CheckFailed(f"jvm-records: {exc}") from exc
        finally:
            attempt.save()


def _run_pair_measurement(label, **payload):
    extra = {name: payload[name] for name in _PAIR_HOOKS if payload.get(name) is not None}
    return run_measurement(
        label,
        side=payload["side"],
        kind=payload["kind"],
        device_side=payload.get("device_side", "go"),
        override_kwargs=payload.get("override_kwargs"),
        prereg_path=payload.get("prereg_path"),
        parameters=payload.get("parameters"),
        n=payload["n"], first=payload["first"], pair=payload["pair"], planned_digest=payload["planned_digest"],
        root=payload.get("root"),
        env=payload.get("env"),
        manifest=payload.get("manifest"),
        experiment_parameters=payload.get("experiment_parameters"),
        variant=payload.get("variant"),
        images=payload.get("images_id"),
        measure=payload.get("measure"),
        **({"prereg_cell": payload["prereg_cell"]} if payload.get("prereg_cell") is not None else {}),
        **extra,
    )


def run_measurement(label, *, side, root=None, kind="go-vs-java", device_side="go", override_kwargs=None,
                    prereg_path=None, parameters=None, images=None, manifest=None, n=None, first=None,
                    pair=None, planned_digest=None,
                    lock=None, lock_timeout=3600, ledger=None, env=None, experiment_parameters=None,
                    inspect_env=None, image_tags=None, body=None, stack_file=None, cpuset_plan=None,
                    print_flags=None, run_compose=None, variant=None, measure=None,
                    set_affinity=None, get_affinity=None, save_host_state=None, inspect_image=None,
                    prereg_cell=None, jvm_collect=None):
    """One perf attempt: lock, begin, optional manifest, override, prereg, up, verify_stack, samplers, down on every path.

    images.json is required unless `body` replaces the default body. The process is pinned to
    RUNNER_CPUS before the attempt starts, and the attempt records runner_cpus. host-state-before.txt is
    written after the attempt starts, and host-state-after.txt after down. A host-state failure
    after down is a cleanup problem. When prereg_path is set, the allowed flag names are
    prereg.json's experiment_parameters; a caller list that differs is refused before anything starts.
    Cpusets are checked against the named plan before up. Limits come from the base file plus the
    override. Counted labels (p4-4-, p4-5-, p4-7-, and counted p5-/p6-/p7- labels) require FRJ_PERF_MANIFEST.
    When measure is given, the default body calls measure(attempt, records) after the samplers start.
    None from that call is exit code 0; any other return value is int(code). An exception propagates
    to the attempt runner, and the cleanup still stops the samplers and takes the stack down.
    The measure callback runs on the runner's CPUs (28-31). A load generator it starts must set
    its own affinity to CPUs 20-27.
    P4-16: prereg_cell names the prereg.json cell this run is compared with (cell_view), checked when
    prereg.json is read and again before up, and recorded in run.json. The values verify_stack read are
    recorded in run.json as verified_stack.
    P5-1: when a service's java_opts_append holds the options java/perf/jvmrec.py writes (GC log, JFR, NMT), the
    default body reads those records out of the running containers after measure returns and before teardown, and
    records them in run.json as jvm_records (collect_jvm_records); `jvm_collect` replaces jvmrec.collect in tests.
    """
    if body is None and images is None:
        raise SetupError("images.json is required")
    if prereg_cell is not None and prereg_path is None:
        raise SetupError("prereg_cell needs prereg_path")
    # P5-15: an out-of-range pids_limit, native-memory events without NMT and a jvm_settings file that is not the
    # committed file named (item 5a) are refused before the attempt starts.
    if (override_kwargs or {}).get("pids_limit") is not None:
        check_pids_limit(override_kwargs["pids_limit"])
    if isinstance((override_kwargs or {}).get("java_opts_append"), dict):
        jvm_record_plan({"java_opts_append": override_kwargs["java_opts_append"]})
    if (override_kwargs or {}).get("jvm_settings") is not None:
        check_jvm_settings(override_kwargs["jvm_settings"], override_kwargs.get("java_opts_append"))
    root = pathlib.Path(root) if root is not None else ROOT
    environ = os.environ if env is None else env
    manifest_path = resolve_manifest(label, manifest, environ)
    out = labkit.default_out(root, "perf", label)
    ledger_path = labkit.resolve_ledger(label, ledger, env)
    attempt = labkit.Attempt("perf", label, out, root, ledger_path)
    project = labkit.project_name(label)
    pin_kwargs = {}
    if set_affinity is not None:
        pin_kwargs["set_affinity"] = set_affinity
    if get_affinity is not None:
        pin_kwargs["get_affinity"] = get_affinity
    prereg = None
    if prereg_path is None:
        pin_runner(attempt, **pin_kwargs)

    def prepare(current):
        nonlocal prereg, experiment_parameters
        if prereg_path is not None:
            prereg, digest = read_prereg(prereg_path)
            current.record["prereg_sha256"] = digest
            if prereg_cell is not None or prereg.get("cells") is not None:
                current.record["prereg_cell"] = prereg_cell
                try:
                    cell_view(prereg, prereg_cell)
                except CheckFailed as exc:
                    raise SetupError(str(exc)) from exc
            experiment_parameters = _experiment_parameters(prereg, experiment_parameters)
            pin_runner(current, **pin_kwargs)
        options = (override_kwargs or {}).get("java_opts_append") or {}
        if options or prereg is not None:
            _jvmrec()  # make the checkout's perf modules available
            import methodtrace
            view = cell_view(prereg, prereg_cell) if prereg is not None else {}
            try:
                if methodtrace.diagnostic_cell(view, options):
                    current.record["diagnostic"] = True
            except ValueError as exc:
                raise SetupError(str(exc)) from exc
        if n is not None and first is not None:
            current.record["order"] = [[k, letter] for k, letter in pairs(n, first)]
        if pair is not None:
            current.record.update(pair=pair, variant=variant)

    plan = cpuset_plan if cpuset_plan is not None else (override_kwargs or {}).get("cpuset_plan") or "lab"
    state = {"override": None, "stack_file": stack_file}

    def cleanup(current):
        problems = []
        try:
            stop_samplers(current)
        except Exception as exc:
            problems.append(f"sampler stop raised {type(exc).__name__}: {exc}")
        try:
            problems.extend(down(label, root, state["override"], attempt=current, env=env,
                                 stack_file=state["stack_file"], run_compose=run_compose) or [])
        except Exception as exc:
            problems.append(f"cleanup raised {type(exc).__name__}: {exc}")
        try:
            record_host_state(current, root, "after", save=save_host_state)
        except Exception as exc:
            problems.append(f"host-state after: {exc}")
        problems.extend(remove_flag_containers(current))
        return problems

    def default_body(current):
        record_host_state(current, root, "before", save=save_host_state)
        kwargs = dict(override_kwargs or {})
        kwargs.setdefault("kind", kind)
        kwargs.setdefault("image_set", side)
        kwargs.setdefault("device_side", device_side)
        if experiment_parameters is not None:
            kwargs["experiment_parameters"] = experiment_parameters
        named_flags = kwargs.get("experiment_parameters")
        if isinstance(kwargs.get("java_opts_append"), dict):
            tags = dict(kwargs.get("image_tags") or image_tags or {})
            for service in kwargs["java_opts_append"]:
                tags[service] = _service_image_ref(service, side, device_side, images, tags)
            kwargs["image_tags"] = tags
            kwargs.setdefault("inspect_env", inspect_env or docker_image_env)
        made = make_override(**kwargs)
        jvm_plan = jvm_record_plan(made["parameters"])
        if jvm_plan:
            current.record["jvm_record_plan"] = jvm_plan
        if made["document"]["services"]:
            path, digest = write_override(current.out, made["document"])
            state["override"] = path
        else:
            path, digest = None, None
        current.record["kind"] = kind
        current.record["side"] = side
        current.record["device_side"] = device_side
        if variant is not None:
            current.record["variant"] = variant
        current.record["override_sha256"] = digest
        current.record["overrides"] = made["parameters"]
        current.record["java_tool_options"] = made["java_tool_options"]
        current.record["parameters"] = parameters or {}
        current.record["cpuset_plan"] = plan
        current.save()
        compose_env = stack_environment(env or os.environ, side, device_side, images) if images else env
        records_json = load_images(images) if images is not None else []
        compose_run = None if run_compose is None else (
            lambda argv, env_arg: _compose_runner_call(run_compose, argv, env_arg))
        limits_cfg = merged_config(root, path, env=compose_env, stack_file=stack_file, include_stack=False,
                                   run=compose_run)
        limit_rows = expected_stack(limits_cfg, cpuset_plan=plan)
        if made["java_tool_options"]:
            with current.stage("flags-check"):
                try:
                    current.record["flags"] = collect_final_flags(
                        made, label, current.out, side=side, device_side=device_side, images=images,
                        image_tags=kwargs.get("image_tags"), experiment_parameters=named_flags,
                        print_flags=print_flags, attempt=current, limits=limit_rows)
                except (CheckFailed, SetupError) as exc:
                    current.fail_step("flags-check", exc, exit_code=1 if isinstance(exc, CheckFailed) else 2)
                    raise
            current.save()
        if prereg_path is not None:
            view = {
                "fingerprint": current.record["fingerprint"],
                "image_ids": {rec["tag"]: rec["image_id"] for rec in records_json},
                "cpusets": {name: limit_rows[name]["cpuset"] for name in STACK_SERVICES},
                "limits": {name: {key: limit_rows[name][key] for key in ("cpuset", "nano_cpus", "memory", "pids_limit")}
                           for name in STACK_SERVICES},
                "overrides": made["parameters"],
                "parameters": parameters or {},
                "variant": current.record.get("variant"),
            }
            if prereg_cell is not None:
                view["prereg_cell"] = prereg_cell
            if isinstance(images, (str, pathlib.Path)):
                view["images"] = images if isinstance(images, str) else str(images)
                current.record["images"] = view["images"]
            _check_prereg_values(prereg, view)
            current.record["cpusets"] = view["cpusets"]
            current.record["limits"] = view["limits"]
            current.record["image_ids"] = view["image_ids"]
            current.save()
        verified = {}
        if images is not None:
            wanted = [rec["tag"] for rec in records_json
                      if (rec["service"] != "device-sim" and rec["side"] == side)
                      or (rec["service"] == "device-sim" and rec["side"] == device_side)]
            verified = verify_images(images, wanted, inspect_image=inspect_image)
        records = up(side, label, root=root, device_side=device_side, override_path=path, images=images,
                     env=env, attempt=current, stack_file=stack_file, cpuset_plan=plan, run_compose=run_compose)
        limits_cfg = merged_config(root, path, env=compose_env, stack_file=stack_file, include_stack=False,
                                   run=compose_run)
        by_key = {(rec["service"], rec["side"]): verified[rec["tag"]]
                  for rec in records_json if rec["tag"] in verified}
        image_ids = service_image_ids(side, device_side, by_key) if by_key else {}
        expected = expected_stack(limits_cfg, image_ids, cpuset_plan=plan)
        containers = {service: row["container_id"] for service, row in records.items()}
        seen = {}
        current.record["verified_stack"] = seen
        pids_services = pids_checked_services(made["parameters"])
        try:
            if pids_services:
                verify_stack(containers, expected, inspect_container=docker_inspect_container,
                             read_text=read_host_text, record=seen, check_pids_max=pids_services)
            else:
                verify_stack(containers, expected, inspect_container=docker_inspect_container,
                             read_text=read_host_text, record=seen)
        finally:
            current.save()
        if made["java_tool_options"]:
            try:
                record_tool_options_echo(records, made["java_tool_options"])
            finally:
                current.save()
        if labkit.later_phase(label):
            # P5-15 item 1a (phase-5 to phase-7 labels): the cgroup namespace and thread record, before measuring.
            with current.stage("jvm-checks"):
                try:
                    record_jvm_checks(current.record, records, jvm_check_services(side, device_side),
                                      made["parameters"], variant=variant)
                finally:
                    current.save()
        start_samplers(current, records, current.out / "samplers", inspect_container=docker_inspect_container)
        if measure is None:
            code = 0
        else:
            code = measure(current, records)
            code = 0 if code is None else int(code)
        if labkit.later_phase(label):
            # P5-15 AM4.1: item 1a read again after the measurement, before the read-out and teardown; record only.
            record_jvm_checks_after(current.record, records, jvm_check_services(side, device_side), made["parameters"])
            current.save()
        if jvm_plan:
            # The samplers cover the measurement only: the read-out (docker exec) and the SIGTERM stop for the
            # native-memory summary come after it. stop_samplers is a no-op on cleanup's second call.
            stop_samplers(current)
            collect_jvm_records(current, jvm_plan, records, code, collect=jvm_collect,
                                images=images if isinstance(images, (str, pathlib.Path)) else None)
        return code

    def execute(current):
        if planned_digest is not None and current.record.get("prereg_sha256") != planned_digest:
            raise CheckFailed("prereg changed after scheduling")
        return (body or default_body)(current)

    if manifest_path:
        manifest_append(manifest_path, label, project, os.getpid())
    return labkit.run_attempt(
        attempt,
        execute,
        cleanup,
        lock=labkit.DEFAULT_LOCK if lock is None else lock,
        lock_timeout=lock_timeout, before_begin=prepare,
    )


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd")
    order = sub.add_parser("pairs")
    order.add_argument("--n", type=int, required=True)
    order.add_argument("--first", choices=("go", "java"), required=True)
    check = sub.add_parser("check-override")
    check.add_argument("path")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "pairs":
            for pair, side in pairs(args.n, args.first):
                print(f"{pair} {side}")
            return 0
        if args.cmd == "check-override":
            check_override_file(args.path)
            return 0
    except (SetupError, CheckFailed) as exc:
        print(f"perfkit: {exc}", file=sys.stderr)
        return 2
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
