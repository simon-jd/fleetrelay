"""Java-only variant pairs: the two variants of a comparison differ in their preregistered variant key only.

Check helpers for the phase-5 evidence check scripts and the runners (P5-1 Scope 2, invariant I3):

- `variant_key_ok(key)`: the keys a phase-5 cell may vary: `java_opts_append.<service>`, `image_set`, and the
  preregistered overrides `gateway_mem_limit_mib`, `control_api_mem_limit_mib`, `dispatcher_mem_limit_mib`,
  `control_api_cpus`, `gateway_cpus` and `cpuset_plan`.
- `allowed_paths(key)`: the run-record paths that may differ because of that key (the override itself and what it
  sets: the container limits it changes, the JAVA_TOOL_OPTIONS and final flags of the service whose options it
  appends, the images and image ids of an image_set variant). `variant` (the letter) always differs.
- `differing_paths(a, b)`: every dotted path whose value differs between two JSON values (a path present on one side
  only counts).
- `check_pair(a, b, key, ignore=(), values=None)`: VariantError unless the variant key differs and nothing outside
  `allowed_paths(key)` and `ignore` (per-run fields such as times, project names, attempt ids) differs. For a group
  key, `values` (the preregistered variants) is required; a single-service key keeps `values` optional.
- `check_runs(a, b, key, ignore=(), values=None)`: check_pair on two whole run.json records, with PER_RUN added to
  `ignore`: what
  every attempt has of its own (label, project, times, containers, addresses, sampler pids, the published copy's
  note), the run's results (exit codes, verdicts, the JVM records, a mode's result summary), the containers' values
  verify_stack read (verified_stack; the limits and cpusets it checked are compared through limits and cpusets) and
  the SHA-256 of the whole PrintFlagsFinal text (it differs between two runs of one image: SharedBaseAddress is
  randomised), so flags are compared by their capped values and limits.
- `check_aa(a, b, ignore=())`: the two halves of an A/A calibration pair (variant A against itself) differ in nothing
  but PER_RUN, the variant letter and `ignore`; VariantError otherwise.
- `check_images_variants(a, b, services)`: for an image_set pair, the two images.json files (P4-17's per-variant
  image sets, P5-2's variant images) were built from one commit and fingerprint, and only the named services'
  entries differ.

P5-15 adds the multi-service option group `java_opts_append[<service>,<service>,...]`: two or more distinct
application services (control-api, dispatcher, gateway-a, gateway-b) in sorted order, no spaces (`group_services`
refuses any other spelling). A group's value is one string appended to every named service or a mapping whose keys
are exactly the named services, each value appended to that service only; `expand_java_opts(key, value)` is the one
function that parses a group key and expands its value into per-service options (perfkit and the runners call it).
Its allowed paths are the single-service key's paths for every named service. For a group key `values` (the
preregistered variants) is required: `check_pair` raises VariantError naming the key when it is omitted, because a
pair that only swaps the named services' values would otherwise pass. With the values, every named service must
differ between the two runs and carry its own expanded value of its run's variant. A single-service key keeps
`values` optional. `pids_limit`, `thread_prefixes`, `expect`
(item 1a) and `jvm_settings` (item 5a) are never variant keys.

A pair that differs in two keys, or in nothing, is refused. The helpers take parsed JSON and never read files.
"""
import fnmatch
import json

SCALAR_KEYS = ("gateway_mem_limit_mib", "control_api_mem_limit_mib", "dispatcher_mem_limit_mib",
               "control_api_cpus", "gateway_cpus", "cpuset_plan")
LIMIT_SERVICES = {"gateway_mem_limit_mib": ("gateway-a", "gateway-b"),
                  "control_api_mem_limit_mib": ("control-api",),
                  "dispatcher_mem_limit_mib": ("dispatcher",)}
CPU_SERVICES = {"control_api_cpus": ("control-api",), "gateway_cpus": ("gateway-a", "gateway-b")}
ALWAYS_DIFFERENT = ("variant",)
# Run-record paths that differ between any two attempts (check_runs, check_aa).
PER_RUN = (
    # identity, times and the containers of this attempt
    "label", "project", "out", "ledger", "start", "end", "published", "steps", "samplers", "services",
    "services_observed", "addresses", "loadgen_argv", "loadgen_parameters.label", "parameters.label",
    # values read from this attempt's containers; the limits and cpusets verify_stack checked are compared elsewhere
    "verified_stack",
    # the whole PrintFlagsFinal text differs between two runs of one image (SharedBaseAddress is randomised)
    "flags.image_sha256", "flags.generated_sha256", "flags.services.*.image_sha256",
    "flags.services.*.generated_sha256",
    # results, not configuration
    "exit_code", "verdict", "failure", "failed_step", "cause", "signal", "loadgen_exit_code", "migrate_exit_code",
    "instrument_verdict", "jvm_records", "jvm_records_error", "failover", "headerload",
    # P5-15: the item 1a record (namespace links, pids, thread counts) and its outcome are this attempt's own, and so
    # are its reading after the measurement (AM4.1, AM6.1) and the containers' state on a failed start (AM2.1)
    "jvm_checks", "void", "void_reason", "jvm_checks_after", "setup_state",
)
APP_SERVICES = ("control-api", "dispatcher", "gateway-a", "gateway-b")
GROUP_PREFIX = "java_opts_append["
NEVER_VARIANT_KEYS = ("pids_limit", "thread_prefixes", "expect", "jvm_settings")


class VariantError(Exception):
    """Two variants differ in more than their variant key, or not in it."""


def group_services(key):
    """The services of an option group java_opts_append[a,b,...], or None for any other key. VariantError for a group
    that is not canonical: fewer than two services, an unknown or repeated service, white space, or not sorted."""
    if not isinstance(key, str) or not key.startswith(GROUP_PREFIX):
        return None
    if not key.endswith("]"):
        raise VariantError(f"{key!r}: an option group ends with ]")
    names = key[len(GROUP_PREFIX):-1].split(",")
    if any(not name or name != name.strip() for name in names):
        raise VariantError(f"{key!r}: empty name or white space in the group")
    unknown = [name for name in names if name not in APP_SERVICES]
    if unknown:
        raise VariantError(f"{key!r}: {unknown[0]} is not an application service")
    if len(set(names)) != len(names):
        raise VariantError(f"{key!r}: a service is named twice")
    if len(names) < 2:
        raise VariantError(f"{key!r}: a group names two or more services")
    if names != sorted(names):
        raise VariantError(f"{key!r}: name the services in sorted order, "
                           f"the canonical form is {GROUP_PREFIX}{','.join(sorted(names))}]")
    return tuple(names)


def key_services(key):
    """The services whose JVM options the key appends: a group's services, the one service of
    java_opts_append.<service>, or ()."""
    group = group_services(key)
    if group is not None:
        return group
    if isinstance(key, str) and key.startswith("java_opts_append."):
        return (key.split(".", 1)[1],)
    return ()


def variant_key_ok(key):
    if key in NEVER_VARIANT_KEYS:
        return False
    if key in SCALAR_KEYS or key == "image_set":
        return True
    if isinstance(key, str) and key.startswith(GROUP_PREFIX):
        try:
            return group_services(key) is not None
        except VariantError:
            return False
    if isinstance(key, str) and key.startswith("java_opts_append."):
        service = key[len("java_opts_append."):]
        return bool(service) and "." not in service and "*" not in service
    return False


def allowed_paths(key):
    """fnmatch patterns of the dotted paths that may differ because of key."""
    if key in NEVER_VARIANT_KEYS:
        raise VariantError(f"{key} is never a variant key: both variants carry the same value")
    group_services(key)
    if not variant_key_ok(key):
        raise VariantError(f"{key!r} is not a variant key")
    patterns = list(ALWAYS_DIFFERENT)
    services = key_services(key)
    if services:
        for service in services:
            patterns += [f"overrides.java_opts_append.{service}", f"java_tool_options.{service}",
                         f"java_tool_options.{service}.*", f"flags.{service}", f"flags.{service}.*",
                         f"flags.services.{service}", f"parameters.java_opts.{service}"]
        patterns.append("override_sha256")
    elif key == "image_set":
        patterns += ["images", "image_ids", "image_ids.*", "images_file", "images_sha256", "images_ids",
                     "service_image_ids", "flags.services"]
    else:
        patterns += [f"overrides.{key}", f"parameters.{key}", "override_sha256"]
        for service in LIMIT_SERVICES.get(key, ()):
            # The memory limit is the JVM's MaxRAM: the service's final flags follow it.
            patterns += [f"limits.{service}.memory", f"flags.services.{service}"]
        for service in CPU_SERVICES.get(key, ()):
            patterns += [f"limits.{service}.nano_cpus", f"limits.{service}.cpuset", f"cpusets.{service}"]
        if key in ("cpuset_plan", "gateway_cpus", "control_api_cpus"):
            patterns += ["cpuset_plan", "overrides.cpuset_plan", "cpusets.*", "limits.*.cpuset"]
    return patterns


def flatten(node, prefix=""):
    """{dotted path: leaf value}; an empty mapping or list is a leaf. List items are indexed: a.0.b."""
    found = {}
    if isinstance(node, dict) and node:
        for k, v in node.items():
            found.update(flatten(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(node, list) and node:
        for i, v in enumerate(node):
            found.update(flatten(v, f"{prefix}.{i}" if prefix else str(i)))
    else:
        found[prefix] = node
    return found


_MISSING = object()


def differing_paths(a, b):
    left, right = flatten(a), flatten(b)
    paths = []
    for path in sorted(set(left) | set(right)):
        x, y = left.get(path, _MISSING), right.get(path, _MISSING)
        if x is _MISSING or y is _MISSING or json.dumps(x, sort_keys=True) != json.dumps(y, sort_keys=True):
            paths.append(path)
    return paths


def _covered(path, patterns):
    return any(fnmatch.fnmatchcase(path, p) or path.startswith(p + ".") for p in patterns)


def check_pair(a, b, key, ignore=(), values=None):
    """Return the differing paths the key explains; VariantError for any other difference or none at all.

    A group key requires `values`, the preregistered variants ({letter: value}). Without them the named services can
    swap values and still differ, so `values` None raises VariantError naming the key and saying the preregistered
    values are needed. A single-service key keeps `values` optional."""
    allowed = allowed_paths(key)
    if group_services(key) is not None and values is None:
        raise VariantError(f"{key}: the preregistered values are needed")
    paths = differing_paths(a, b)
    extra = [p for p in paths if not _covered(p, allowed) and not _covered(p, ignore)]
    if extra:
        raise VariantError(f"variants differ outside the variant key {key}: {extra[:10]}"
                           + (f" and {len(extra) - 10} more" if len(extra) > 10 else ""))
    keyed = [p for p in paths if _covered(p, allowed) and not _covered(p, ALWAYS_DIFFERENT)
             and not _covered(p, ignore)]
    if not keyed:
        raise VariantError(f"the two variants do not differ in the variant key {key}")
    group = group_services(key)
    if group is not None:
        _check_group(a, b, key, group, values)
    return keyed


def check_runs(a, b, key, ignore=(), values=None):
    """check_pair of two whole run.json records (PER_RUN ignored). A group key requires `values`, as check_pair does."""
    return check_pair(a, b, key, ignore=tuple(PER_RUN) + tuple(ignore), values=values)


def check_aa(a, b, ignore=()):
    """The halves of an A/A pair differ only in PER_RUN, the variant letter and ignore; VariantError otherwise."""
    skip = tuple(PER_RUN) + ALWAYS_DIFFERENT + tuple(ignore)
    extra = [p for p in differing_paths(a, b) if not _covered(p, skip)]
    if extra:
        raise VariantError(f"the A/A halves differ in {extra[:10]}"
                           + (f" and {len(extra) - 10} more" if len(extra) > 10 else ""))
    return []


def expand_java_opts(key, value):
    """{service: options} that a java_opts_append variant key's value appends (P5-15 items 2 and 2a): the one parser
    of a group key and its value, for perfkit, the runners and the evidence check scripts.

    java_opts_append.<service>: {service: value}, the value as given (P5-1's single-service key, unchanged).
    java_opts_append[<a>,<b>,...]: a string is appended to every named service; a mapping must name exactly the
    group's services, each with a string appended to that service only. VariantError for a key that is not a
    java_opts_append key, a group that is not canonical, a mapping that names a service outside the group or leaves
    one out, and a value that is neither a string nor such a mapping."""
    group = group_services(key)
    if group is None:
        if isinstance(key, str) and key.startswith("java_opts_append.") and variant_key_ok(key):
            return {key.split(".", 1)[1]: value}
        raise VariantError(f"{key!r} is not a java_opts_append key")
    if isinstance(value, str):
        return {service: value for service in group}
    if isinstance(value, dict):
        outside = sorted(str(name) for name in value if name not in group)
        if outside:
            raise VariantError(f"the value of {key} names {outside[0]}, which is not in the group")
        missing = [service for service in group if service not in value]
        if missing:
            raise VariantError(f"the value of {key} leaves out {missing[0]}")
        wrong = [service for service in group if not isinstance(value[service], str)]
        if wrong:
            raise VariantError(f"the value of {key} for {wrong[0]} is not a string")
        return {service: value[service] for service in group}
    raise VariantError(f"the value of {key} is a string or a mapping of its services, not {type(value).__name__}")


def run_java_opts(run, services):
    """{service: overrides.java_opts_append.<service>} of a run record; VariantError when one is missing."""
    bucket = ((run or {}).get("overrides") or {}).get("java_opts_append") if isinstance(run, dict) else None
    if not isinstance(bucket, dict) or any(service not in bucket for service in services):
        raise VariantError(f"a run does not set java_opts_append on every service of {sorted(services)}")
    return {service: bucket[service] for service in services}


def _check_group(a, b, key, group, values=None):
    """Every named service differs between the two runs (so no named service carries the other variant's value or
    the same value on both sides), and each carries its own expanded value of the run's variant. `values`
    ({letter: preregistered value}) is required: without it the check cannot tell a swapped pair from a real one."""
    if values is None:
        raise VariantError(f"{key}: the preregistered values are needed")
    left, right = run_java_opts(a, group), run_java_opts(b, group)
    same = [service for service in group
            if json.dumps(left[service], sort_keys=True) == json.dumps(right[service], sort_keys=True)]
    if same:
        raise VariantError(f"{same[0]} carries the same value in both variants of {key}")
    for run, seen in ((a, left), (b, right)):
        letter = run.get("variant") if isinstance(run, dict) else None
        if letter not in values:
            raise VariantError(f"a run of {key} records no preregistered variant")
        wanted = expand_java_opts(key, values[letter])
        for service in group:
            if seen[service] != wanted[service]:
                raise VariantError(f"{service} does not carry variant {letter}'s value of {key}")


def check_images_variants(a, b, services=(), *, two_commits=False):
    """For two images.json documents (java/perf/images writes a list of entries with service, side, tag, image_id,
    git_sha and fingerprint; a mapping with an "images" list is read the same way): every entry of both was built
    from one commit and one fingerprint, both name the same service/side entries, and only the named services'
    entries differ. Returns the changed service/side keys."""
    entries_a, entries_b = _entries(a), _entries(b)
    if two_commits:
        proof = {}
        for letter, entries in (("A", entries_a), ("B", entries_b)):
            origins = {(e.get("git_sha"), e.get("fingerprint")) for e in entries}
            if len(origins) != 1:
                raise VariantError(f"{letter}: entries must have one commit and fingerprint")
            sha, fingerprint = origins.pop()
            if not all(isinstance(v, str) and v.strip() for v in (sha, fingerprint)):
                raise VariantError(f"{letter}: missing commit or fingerprint")
            proof[letter] = {"git_sha": sha, "fingerprint": fingerprint}
        if proof["A"]["git_sha"] == proof["B"]["git_sha"]:
            raise VariantError("confirming comparison requires different commits")
        if _by_service(entries_a).keys() != _by_service(entries_b).keys():
            raise VariantError("the two image sets name different services")
        return proof
    origins = {(e.get("git_sha"), e.get("fingerprint")) for e in entries_a + entries_b}
    if len(origins) != 1 or None in next(iter(origins)):
        raise VariantError("the two image sets were not built from one commit and fingerprint: "
                           f"{sorted(map(str, origins))}")
    by_a, by_b = _by_service(entries_a), _by_service(entries_b)
    if sorted(by_a) != sorted(by_b):
        raise VariantError(f"the two image sets name different services: {sorted(by_a)} and {sorted(by_b)}")
    changed = sorted(s for s in by_a if json.dumps(by_a[s], sort_keys=True) != json.dumps(by_b[s], sort_keys=True))
    outside = [s for s in changed if s.split("/")[0] not in services]
    if outside:
        raise VariantError(f"images of {outside} differ, but the variant names only {sorted(services)}")
    if not changed:
        raise VariantError("the two image sets are identical")
    return changed


def _entries(document):
    images = document.get("images") if isinstance(document, dict) else document
    if not isinstance(images, list) or not images or not all(isinstance(e, dict) for e in images):
        raise VariantError("images.json must hold a list of image entries")
    return images


def _by_service(images):
    found = {}
    for entry in images:
        if not isinstance(entry, dict) or "service" not in entry:
            raise VariantError("an images.json entry has no service")
        key = entry["service"] + ("" if "side" not in entry else f"/{entry['side']}")
        if key in found:
            raise VariantError(f"images.json names {key} twice")
        found[key] = entry
    return found
