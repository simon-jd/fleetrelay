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

Exit codes: the attempt's (0 passed, 1 the measurement or a check failed, 2 setup or a residual resource); 2 when the
arguments are refused before an attempt starts.
"""
import argparse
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
    for service, kinds in args.jvm_record or ():
        if service in seen:
            raise ValueError(f"--jvm-record names {service} twice")
        seen.add(service)
        options = perfkit._jvmrec().options_text([k.strip() for k in kinds.split(",") if k.strip()])
        appended[service] = f"{appended[service]} {options}" if service in appended else options
    if appended:
        if args.side != "java":
            raise ValueError("--java-opts and --jvm-record need --side java")
        override["java_opts_append"] = appended
    return override or None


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
    except ValueError as exc:
        print(f"{mode}: {exc}", file=sys.stderr)
        return 2
    kind = "java-only" if override and override.get("java_opts_append") else "go-vs-java"
    recorded = dict({"mode": mode, "side": args.side}, **parameters)
    try:
        return (run_measurement or perfkit.run_measurement)(
            args.label, side=args.side, kind=kind, images=args.images, measure=measure, override_kwargs=override,
            parameters=recorded, prereg_path=args.prereg, manifest=args.manifest, lock=args.lock,
            **({"prereg_cell": args.cell} if args.cell is not None else {}))
    except perfkit.SetupError as exc:
        print(f"{mode}: {exc}", file=sys.stderr)
        return 2
    except perfkit.CheckFailed as exc:
        print(f"{mode}: {exc}", file=sys.stderr)
        return 1
