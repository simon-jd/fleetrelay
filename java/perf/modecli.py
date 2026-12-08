"""Runner entry shared by the failover timer and the header load (P5-1 scope 6; for P5-9 and P5-11).

`java/perf/failover.py run ...` and `java/perf/headerload.py perf ...` each make one perfkit attempt with
perfkit.run_measurement, so they follow the phase-4 runner rules: the host-wide lab lock, an attempt record in the
default ledger (build/perf/<label>/run.json), every image id checked against images.json, services reached at their
container addresses on the project network, cpusets, limits and cgroups verified, samplers, host-state before and
after, and the stack taken down on every path. They take the phase-5 label rules:

- a label that labkit.manifest_required names (every p5-/p6-/p7- label but p<n>-<k>-cal- and the -st- labels of
  tooling and code packages) needs --prereg, and perfkit then requires FRJ_PERF_MANIFEST (the quiet window's
  manifest) as for every counted label;
- with --prereg P [--cell C], the attempt's fingerprint, image ids, cpusets, limits, overrides and parameters (the
  mode's parameters below, with the side) are compared with prereg.json, or with its cell C, before anything starts;
  run.json records prereg_sha256 and prereg_cell.

Overrides (each named in prereg.json when one is used; perfkit records them in run.json and checks them against the
containers): --java-opts SERVICE=OPTIONS and --jvm-record SERVICE=KINDS (the options java/perf/jvmrec.py appends for
gc, jfr and nmt records, which perfkit reads out of the running containers before teardown), --gateway-mem-limit-mib,
--control-api-mem-limit-mib, --dispatcher-mem-limit-mib and --gateway-cpus (1 with cpuset plan lab, 2 with plan
gateways-2cpu). --java-opts and --jvm-record need --side java; the attempt kind is then java-only, else go-vs-java.

P5-15 item 4 adds what a phase-5 measuring package needs beyond one attempt with these overrides (each absent option
leaves the attempt exactly as above):
- --variant A|B: one run of one variant of a Java-only prereg cell (--prereg required); perfkit compares the run with
  that variant's value of the cell's variant key (a single-service key java_opts_append.<service>, an option group
  java_opts_append[<service>,...] with a string or a per-service mapping value, a memory limit, gateway_cpus, or
  image_set with the variant's own --images), and the attempt kind is the cell's (java-only or java-aa);
- `failover.py pairs` and `headerload.py pairs`: the AB/BA schedule of one prereg cell through perfkit.run_pairs
  (--label-prefix, --prereg, --cell, --images-a/--images-b with --image-set-a/--image-set-b, --only-pair K). The
  mode's parameters, pairs and first are the cell's (its parameters must be the mode's parameters with mode and side,
  plus pairs and first); an override variant key gives each half the cell's overrides with that variant's value;
- --pids-limit N (perfkit's pids_limit), --jvm-record SERVICE=nmt,native with --native-period S (the native-memory
  JFR events), --jvm-record SERVICE=classload (the class-load log, P5-15 AM5.1; its tag set follows the Java
  feature of the images given), --jvm-settings SERVICE=PATH (a committed .jfc for that service's jfr record),
  --thread-prefix PREFIX and --expect KEY=VALUE (the item 1a record and the expectations that void an attempt),
  --experiment-parameter FLAG (a JVM flag whose final value may change, as in the loadgen runner).

Exit codes: the attempt's (0 passed, 1 the measurement or a check failed, 2 setup or a residual resource); 2 when the
arguments are refused before an attempt starts. pairs: 0 when every half passed, 1 when one failed, 2 when the
schedule was refused.
"""
import argparse
import contextlib
import json
import os
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
for _path in (HERE, HERE.parent / "scripts"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import labkit  # noqa: E402
import perfkit  # noqa: E402

SERVICES = ("control-api", "dispatcher", "gateway-a", "gateway-b")
LIMIT_FLAGS = (("gateway_mem_limit_mib", "--gateway-mem-limit-mib"),
               ("control_api_mem_limit_mib", "--control-api-mem-limit-mib"),
               ("dispatcher_mem_limit_mib", "--dispatcher-mem-limit-mib"))


def _service_value(text):
    service, sep, value = str(text).partition("=")
    if not sep or service not in SERVICES or not value.strip():
        raise argparse.ArgumentTypeError(f"expected SERVICE=VALUE with SERVICE one of {', '.join(SERVICES)}")
    return service, value.strip()


def add_arguments(parser):
    """The arguments every mode shares; the mode adds its own."""
    parser.add_argument("--label", required=True)
    parser.add_argument("--images", required=True, help="the stack's images.json")
    parser.add_argument("--side", choices=("go", "java"), default="java")
    parser.add_argument("--prereg", default=None, help="prereg.json to compare with before anything starts")
    parser.add_argument("--cell", default=None, help="the prereg.json cell this attempt is compared with")
    parser.add_argument("--manifest", default=None, help="the quiet window's manifest (else FRJ_PERF_MANIFEST)")
    parser.add_argument("--lock", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--java-opts", type=_service_value, action="append", default=None,
                        metavar="SERVICE=OPTIONS")
    parser.add_argument("--jvm-record", type=_service_value, action="append", default=None,
                        metavar="SERVICE=gc,jfr,nmt")
    for _key, flag in LIMIT_FLAGS:
        parser.add_argument(flag, type=int, default=None)
    parser.add_argument("--gateway-cpus", type=int, choices=sorted(perfkit.GATEWAY_CPU_PLANS), default=None)
    add_p515_arguments(parser)
    parser.add_argument("--variant", choices=VARIANTS, default=None,
                        help="P5-15: the variant of the Java-only --prereg cell this run measures")


def add_p515_arguments(parser):
    """The P5-15 options a single run and (through the cell) a pair schedule share."""
    parser.add_argument("--pids-limit", type=int, default=None, help="P5-15: pids_limit of every application service")
    parser.add_argument("--native-period", type=int, default=None,
                        help="P5-15: period in seconds of the native-memory record (--jvm-record SERVICE=...,native)")
    parser.add_argument("--jvm-settings", type=_service_value, action="append", default=None,
                        metavar="SERVICE=PATH", help="P5-15: committed .jfc for SERVICE's jfr record")
    parser.add_argument("--thread-prefix", action="append", default=None, dest="thread_prefixes", metavar="PREFIX",
                        help="P5-15: thread-name prefix counted on every Java application service")
    parser.add_argument("--expect", type=_expect_value, action="append", default=None, metavar="KEY=VALUE",
                        help="P5-15: cgroup_root.<service>=TEXT or threads.<service>.<prefix>=N (or a JSON "
                             "per-variant count); an unmet expectation voids the attempt")
    parser.add_argument("--experiment-parameter", action="append", default=None, metavar="FLAG",
                        help="P5-15: a JVM flag whose final value may change")


VARIANTS = ("A", "B")
SCHEDULE_KEYS = ("pairs", "first")


def _expect_value(text):
    key, sep, value = str(text).partition("=")
    if not sep or not key or not value:
        raise argparse.ArgumentTypeError(f"expected KEY=VALUE, got {text!r}")
    try:
        parsed = json.loads(value)
    except ValueError:
        parsed = value
    return key, parsed if isinstance(parsed, (int, dict)) and not isinstance(parsed, bool) else value


def override_kwargs(args):
    """perfkit's override keywords from the arguments, or None when none is given. ValueError on a bad value."""
    override = {}
    for key, flag in LIMIT_FLAGS:
        value = getattr(args, key)
        if value is not None:
            if value <= 0:
                raise ValueError(f"{flag} must be greater than 0")
            override[key] = value
    if args.gateway_cpus is not None:
        override.update(gateway_cpus=args.gateway_cpus, cpuset_plan=perfkit.GATEWAY_CPU_PLANS[args.gateway_cpus])
    appended = {}
    for service, options in args.java_opts or ():
        if service in appended:
            raise ValueError(f"--java-opts names {service} twice")
        appended[service] = options
    seen = set()
    period = getattr(args, "native_period", None)
    settings = {}
    for service, path in getattr(args, "jvm_settings", None) or ():
        if service in settings:
            raise ValueError(f"--jvm-settings names {service} twice")
        perfkit._jvmrec().check_settings_file(path)
        settings[service] = path
    recorded = {}
    for service, kinds in args.jvm_record or ():
        if service in seen:
            raise ValueError(f"--jvm-record names {service} twice")
        seen.add(service)
        names = [k.strip() for k in kinds.split(",") if k.strip()]
        recorded[service] = names
        extra = {}
        if period is not None:
            extra["native_period_s"] = period
        if service in settings:
            extra["settings"] = str(perfkit._jvmrec().REPO_ROOT / settings[service])
        if "classload" in names:
            # P5-15 AM5.1: the tag set follows the Java features of the run's images.
            paths = [p for p in (getattr(args, "images", None), getattr(args, "images_a", None),
                                 getattr(args, "images_b", None)) if p]
            extra["classload_features"] = perfkit._jvmrec().java_features(paths)
        options = perfkit._jvmrec().options_text(names, **extra)
        appended[service] = f"{appended[service]} {options}" if service in appended else options
    if period is not None and not any("native" in kinds for kinds in recorded.values()):
        raise ValueError("--native-period goes with --jvm-record SERVICE=...,native")
    if appended:
        if args.side != "java":
            raise ValueError("--java-opts and --jvm-record need --side java")
        for service, text in appended.items():
            perfkit._jvmrec().requested(text)
        override["java_opts_append"] = appended
    p515_overrides(args, override, settings, recorded)
    return override or None


def p515_overrides(args, override, settings, recorded):
    """The P5-15 overrides (pids_limit, jvm_settings, thread_prefixes, expect) into override; ValueError when one
    cannot run. Nothing is added when none of the options is given."""
    pids = getattr(args, "pids_limit", None)
    if pids is not None:
        try:
            override["pids_limit"] = perfkit.check_pids_limit(pids)
        except perfkit.SetupError as exc:
            raise ValueError(str(exc)) from exc
    if settings:
        entries = {}
        for service, path in sorted(settings.items()):
            if "jfr" not in recorded.get(service, []):
                raise ValueError(f"--jvm-settings {service} goes with --jvm-record {service}=jfr[,...]")
            entries[service] = perfkit._jvmrec().check_settings_file(path)
        override["jvm_settings"] = entries
    prefixes = getattr(args, "thread_prefixes", None)
    expect = dict(getattr(args, "expect", None) or ()) or None
    if prefixes is not None or expect is not None:
        try:
            perfkit.check_jvm_expectations(prefixes, expect)
        except perfkit.SetupError as exc:
            raise ValueError(str(exc)) from exc
        if prefixes is not None:
            override["thread_prefixes"] = list(prefixes)
        if expect is not None:
            override["expect"] = expect


def run(args, mode, parameters, measure, run_measurement=None):
    """One attempt of `mode` with the measure callback; parameters are the mode's own (side and mode are added).
    Returns the exit code; refusals before the attempt print the reason and return 2."""
    try:
        labkit.project_name(args.label)
    except SystemExit as exc:
        print(f"{mode}: {exc}", file=sys.stderr)
        return 2
    if args.prereg is None and labkit.manifest_required(args.label):
        print(f"{mode}: label {args.label} is a counted label (p5-/p6-/p7- outside the calibration and self-test "
              "forms labkit.manifest_required names) and needs --prereg", file=sys.stderr)
        return 2
    if args.cell is not None and args.prereg is None:
        print(f"{mode}: --cell needs --prereg", file=sys.stderr)
        return 2
    try:
        override = override_kwargs(args)
    except (ValueError, perfkit.SetupError) as exc:
        print(f"{mode}: {exc}", file=sys.stderr)
        return 2
    kind = "java-only" if override and override.get("java_opts_append") else "go-vs-java"
    extra = {}
    variant = getattr(args, "variant", None)
    if variant is not None:
        # P5-15: one variant of a Java-only cell; perfkit compares the run with that variant's value.
        if args.prereg is None:
            print(f"{mode}: --variant needs --prereg (the variant of a Java-only prereg cell)", file=sys.stderr)
            return 2
        try:
            view = perfkit.cell_view(perfkit.read_prereg(args.prereg)[0], args.cell)
        except (perfkit.SetupError, perfkit.CheckFailed) as exc:
            print(f"{mode}: {exc}", file=sys.stderr)
            return 2
        if view.get("kind") not in perfkit.JAVA_KINDS:
            print(f"{mode}: --variant needs a java-only or java-aa cell", file=sys.stderr)
            return 2
        kind = view["kind"]
        extra["variant"] = variant
    if getattr(args, "experiment_parameter", None) is not None:
        extra["experiment_parameters"] = list(args.experiment_parameter)
    recorded = dict({"mode": mode, "side": args.side}, **parameters)
    try:
        return (run_measurement or perfkit.run_measurement)(
            args.label, side=args.side, kind=kind, images=args.images, measure=measure, override_kwargs=override,
            parameters=recorded, prereg_path=args.prereg, manifest=args.manifest, lock=args.lock,
            **({"prereg_cell": args.cell} if args.cell is not None else {}), **extra)
    except perfkit.SetupError as exc:
        print(f"{mode}: {exc}", file=sys.stderr)
        return 2
    except perfkit.CheckFailed as exc:
        print(f"{mode}: {exc}", file=sys.stderr)
        return 1


# --- P5-15 item 4: the AB/BA schedule of one prereg cell ---------------------------------------------------------

def add_pair_arguments(parser):
    parser.add_argument("--label-prefix", required=True, help="pair labels are <prefix>p<k>-a and <prefix>p<k>-b")
    parser.add_argument("--prereg", required=True)
    parser.add_argument("--cell", default=None)
    parser.add_argument("--images-a", required=True, help="variant A's images.json")
    parser.add_argument("--images-b", required=True, help="variant B's images.json")
    parser.add_argument("--image-set-a", choices=("go", "java"), default="java")
    parser.add_argument("--image-set-b", choices=("go", "java"), default="java")
    parser.add_argument("--only-pair", type=int, action="append", default=None,
                        help="repeat only this pair index (a new label prefix)")
    parser.add_argument("--manifest", default=None, help=argparse.SUPPRESS)


def handed_images(images, label, root):
    """The images path perfkit is handed: repository-relative inside the repository; absolute outside it, which a
    counted label refuses. ValueError for a missing file."""
    absolute = pathlib.Path(images).expanduser().resolve()
    if not absolute.is_file():
        raise ValueError(f"images file {images} is not a file")
    try:
        return absolute.relative_to(pathlib.Path(root).resolve()).as_posix()
    except ValueError:
        if labkit.manifest_required(label):
            raise ValueError(f"label {label} is counted and images file {absolute} lies outside the repository")
        return str(absolute)


@contextlib.contextmanager
def in_root(root, paths):
    """perfkit opens a relative images path as given: while it runs, the working directory is the repository root."""
    if all(pathlib.Path(p).is_absolute() for p in paths):
        yield
        return
    before = os.getcwd()
    os.chdir(root)
    try:
        yield
    finally:
        os.chdir(before)


def run_pairs(args, mode, measure_for, kit=None, root=None):
    """The AB/BA schedule of one prereg cell. measure_for(parameters) builds the mode's measure callback from the
    cell's parameters (ValueError when they cannot run). Returns the exit code; a refused schedule is 2."""
    kit = kit or perfkit
    root = pathlib.Path(root) if root is not None else HERE.parents[1]
    prefix = args.label_prefix
    try:
        labkit.project_name(f"{prefix}p0-a")
    except SystemExit as exc:
        print(f"{mode}: {exc}", file=sys.stderr)
        return 2
    try:
        prereg_doc, _digest = kit.read_prereg(args.prereg)
        view = kit.cell_view(prereg_doc, args.cell)
    except (kit.SetupError, kit.CheckFailed) as exc:
        print(f"{mode}: pairs refused: {exc}", file=sys.stderr)
        return 2
    cell_parameters = view.get("parameters")
    if not isinstance(cell_parameters, dict) or cell_parameters.get("mode") != mode:
        print(f"{mode}: pairs refused: the cell's parameters are not a {mode} cell", file=sys.stderr)
        return 2
    if {args.image_set_a, args.image_set_b} != {cell_parameters.get("side")}:
        # Every half records the cell's parameters, side included: both variants run on that side's images.
        print(f"{mode}: pairs refused: the cell's side {cell_parameters.get('side')!r} is not the image set of both "
              f"variants ({args.image_set_a}, {args.image_set_b})", file=sys.stderr)
        return 2
    parameters = {key: value for key, value in cell_parameters.items() if key not in SCHEDULE_KEYS + ("mode", "side")}
    try:
        measure = measure_for(parameters)
        variants = {}
        for letter, path, image_set in (("A", args.images_a, args.image_set_a), ("B", args.images_b, args.image_set_b)):
            variants[letter] = {"image_set": image_set, "images": handed_images(path, prefix, root)}
    except ValueError as exc:
        print(f"{mode}: pairs refused: {exc}", file=sys.stderr)
        return 2
    kind, key = view.get("kind"), view.get("variant_key")
    if kind in kit.JAVA_KINDS and key not in (None, "image_set"):
        for letter in VARIANTS:
            try:
                variants[letter]["overrides"] = kit._with_variant(view, {"variant": letter}, "overrides")
            except (kit.SetupError, kit.CheckFailed) as exc:
                print(f"{mode}: pairs refused: {exc}", file=sys.stderr)
                return 2
    n, first = cell_parameters.get("pairs"), cell_parameters.get("first")
    with in_root(root, [v["images"] for v in variants.values()]):
        try:
            codes = kit.run_pairs(str(pathlib.Path(args.prereg).expanduser().resolve()), variants, n, first,
                                  label_prefix=prefix, root=root, measure=measure, cell=args.cell,
                                  only_pairs=args.only_pair)
        except (kit.SetupError, kit.CheckFailed) as exc:
            print(f"{mode}: pairs refused: {exc}", file=sys.stderr)
            return 2
    labels = [f"{prefix}p{k}-{letter.lower()}" for k, letter in kit.pairs(n, first)
              if args.only_pair is None or k in args.only_pair]
    for label, code in zip(labels, codes):
        print(f"{label:<44} {code:6d}  {'passed' if code == 0 else 'failed'}")
    return 0 if all(code == 0 for code in codes) else 1
