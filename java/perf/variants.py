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
- `check_pair(a, b, key, ignore=())`: VariantError unless the variant key differs and nothing outside
  `allowed_paths(key)` and `ignore` (per-run fields such as times, project names, attempt ids) differs. With
  `per_variant` a mapping of run-record fields holding per-variant values, each is compared after removing the
  allowed paths.
- `check_runs(a, b, key, ignore=())`: check_pair on two whole run.json records, with PER_RUN added to `ignore`: what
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
)


class VariantError(Exception):
    """Two variants differ in more than their variant key, or not in it."""


def variant_key_ok(key):
    if key in SCALAR_KEYS or key == "image_set":
        return True
    if isinstance(key, str) and key.startswith("java_opts_append."):
        service = key[len("java_opts_append."):]
        return bool(service) and "." not in service and "*" not in service
    return False


def allowed_paths(key):
    """fnmatch patterns of the dotted paths that may differ because of key."""
    if not variant_key_ok(key):
        raise VariantError(f"{key!r} is not a variant key")
    patterns = list(ALWAYS_DIFFERENT)
    if key.startswith("java_opts_append."):
        service = key.split(".", 1)[1]
        patterns += [f"overrides.java_opts_append.{service}", f"java_tool_options.{service}",
                     f"java_tool_options.{service}.*", f"flags.{service}", f"flags.{service}.*",
                     f"flags.services.{service}", f"parameters.java_opts.{service}", "override_sha256"]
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


def check_pair(a, b, key, ignore=()):
    """Return the differing paths the key explains; VariantError for any other difference or none at all."""
    allowed = allowed_paths(key)
    paths = differing_paths(a, b)
    extra = [p for p in paths if not _covered(p, allowed) and not _covered(p, ignore)]
    if extra:
        raise VariantError(f"variants differ outside the variant key {key}: {extra[:10]}"
                           + (f" and {len(extra) - 10} more" if len(extra) > 10 else ""))
    keyed = [p for p in paths if _covered(p, allowed) and not _covered(p, ALWAYS_DIFFERENT)
             and not _covered(p, ignore)]
    if not keyed:
        raise VariantError(f"the two variants do not differ in the variant key {key}")
    return keyed


def check_runs(a, b, key, ignore=()):
    """check_pair of two whole run.json records (PER_RUN ignored)."""
    return check_pair(a, b, key, ignore=tuple(PER_RUN) + tuple(ignore))


def check_aa(a, b, ignore=()):
    """The halves of an A/A pair differ only in PER_RUN, the variant letter and ignore; VariantError otherwise."""
    skip = tuple(PER_RUN) + ALWAYS_DIFFERENT + tuple(ignore)
    extra = [p for p in differing_paths(a, b) if not _covered(p, skip)]
    if extra:
        raise VariantError(f"the A/A halves differ in {extra[:10]}"
                           + (f" and {len(extra) - 10} more" if len(extra) > 10 else ""))
    return []


def check_images_variants(a, b, services):
    """For two images.json documents (java/perf/images writes a list of entries with service, side, tag, image_id,
    git_sha and fingerprint; a mapping with an "images" list is read the same way): every entry of both was built
    from one commit and one fingerprint, both name the same service/side entries, and only the named services'
    entries differ. Returns the changed service/side keys."""
    entries_a, entries_b = _entries(a), _entries(b)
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
