# P3-7 mixed Go and Java gateways: SIGKILL failover with exactly-once execution (2026-12-03)

These are the published attempts of the two mixed lab cells and the four failover runs of
`docs/java-port/phase3/P3-7.md`. Gateway A runs one implementation and gateway B the other, sharing one PostgreSQL and
one Redis; gateway A is killed with SIGKILL and the devices move to gateway B. Every attempt was made on the package's
final code: each run file records the code fingerprint, the git HEAD SHA and `git status --porcelain`, and
`java/scripts/evidence-complete p3-7- docs/evidence/2026-12-03-phase3-mixed-gateways` ties them to the current tree.

`check.py` recomputes every verdict, the crossing counts and the exactly-once check from the raw files in this
directory: `python3 -B docs/evidence/2026-12-03-phase3-mixed-gateways/check.py` (from the repository root).

## Machine and versions

From each attempt's `host-state.txt` (`java/scripts/host-state`, taken before the run): machine label `home-ubuntu`,
x86_64, 32 CPUs (13th Gen Intel Core i9-13900K), 123 GiB memory, kernel 7.0.0-42-generic, a shared host whose other
containers are listed as anonymous neighbours; load averages (1, 5 and 15 minutes) 9.91 5.69 4.51 before
p3-7-fo-go-java-restjava-1, 6.07 6.22 5.42 before p3-7-fo-java-go-restjava-1, 5.06 5.72 5.39 before
p3-7-fo-go-java-restgo-1, 3.62 5.09 5.19 before p3-7-fo-java-go-restgo-1, 3.81 4.91 5.13 before p3-7-a-go-1 and 2.79
4.29 4.88 before p3-7-a-java-1. Docker 29.10.1, Docker Compose 5.3.1, OpenJDK 25.0.5.1, Go 1.26.8, Maven 3.9.16, Python
3.14.4. git HEAD `af5609370109f24ced88f4f64bcc78855397e9c7` with this package's document uncommitted (`git status
--porcelain` is in each run file); code fingerprint `4dec8c48ea2e976f7bc2af753e143b2638e50415a62e0980851ac09a503b138c`
for every counted attempt.

## Commands

In the package's worktree, with the default attempt ledger, in this order:

```
java/scripts/lab-failover --label p3-7-fo-go-java-restjava-1 --gateway-a go --gateway-b java --rest java --build --lock-timeout 14400
java/scripts/lab-failover --label p3-7-fo-java-go-restjava-1 --gateway-a java --gateway-b go --rest java --build --lock-timeout 14400
java/scripts/lab-failover --label p3-7-fo-go-java-restgo-1 --gateway-a go --gateway-b java --rest go --build --lock-timeout 14400
java/scripts/lab-failover --label p3-7-fo-java-go-restgo-1 --gateway-a java --gateway-b go --rest go --build --lock-timeout 14400
java/scripts/lab-run --label p3-7-a-go-1 --image-set java --service gateway-a=go --build --lock-timeout 14400
java/scripts/lab-run --label p3-7-a-java-1 --image-set java --service gateway-b=go --build --lock-timeout 14400
```

`--build` rebuilds, inside Docker from the current files, every image the selection needs (`scripts/build-docker-lab.py
--only <service> --image-set <set>`); each run file lists the build commands, exit codes, logs and image ids under
`image_builds`, and the provenance record lists every container with the image and id it ran. The failover runs use the
default pace: one submission every 250 ms, the kill after 20 accepted submissions, 20 more submissions after the last
device has a session on the surviving gateway. Each attempt directory was copied here with `java/scripts/lab-run publish
--from build/<runner>/<label> --to docs/evidence/2026-12-03-phase3-mixed-gateways/<runner>/<label>`: no symbolic link,
executable or jar is copied, the repository root is written `<repo>` and other home directories `~`, and the attempt's
ledger lines are in `ledger.jsonl`. `--lock-timeout 14400` only lets each attempt wait up to four hours for the
host-wide lab lock, which other packages' runs held at the same time.

## Cells and runs

| cell or run | runner | gateway-a | gateway-b | control-api, dispatcher, device-sim |
|---|---|---|---|---|
| a-go | lab-run | Go | Java | Java |
| a-java | lab-run | Java | Go | Java |
| fo-go-java-restjava | lab-failover | Go | Java | Java |
| fo-java-go-restjava | lab-failover | Java | Go | Java |
| fo-go-java-restgo | lab-failover | Go | Java | Go |
| fo-java-go-restgo | lab-failover | Java | Go | Go |

Go images are `fleetrelay-lab-<service>:candidate`, Java images `fleetrelay-java-<service>:candidate`.

## What check.py recomputes

| check | raw files |
|---|---|
| eight scenario statuses, seven-table equality, runtime image ids, killed (`from`) and surviving (`to`) gateway | `lab-run/<label>/raw/reliability.json` |
| every submission 2xx, every accepted command SUCCEEDED, attempts per command and their target gateways | `lab-failover/<label>/submissions.json` (the runner merged the `commands` and `command_attempts` rows into it) |
| crossing counts (kind 1 tied to the killed gateway, kind 2), every device's newest session on the surviving gateway | `submissions.json`, `sessions-after.json`, `sessions-at-kill.json`, the kill in `run.json` |
| exactly-once: every command id in its device's `executed` map, no other new key, `simulated_effects` increase equal to the distinct executed commands | `journals-before.json`, `journals-after.json` |
| images of the table, rebuilt with `--build`, provenance of every application container | `run.json` (`services`, `images`, `image_builds`, `provenance`), `image-build/*.log` |
| attempt list, verdicts, causes, superseded attempts, fingerprint | `run.json`, `ledger.jsonl`, this README |

An attempt counts for its cell or run only when the killed gateway is gateway-a. An attempt that otherwise passed but
killed gateway-b has the verdict wrong-direction: it stays in the list and the counts, it is neither a pass nor a
failure, and a new attempt follows.

## Attempts

| Runner | Label | Start (UTC) | run.json verdict | Verdict | Cause |
|---|---|---|---|---|---|
| lab-failover | p3-7-fo-go-java-restjava-1 | 2026-12-03T16:48:02.404172Z | passed | passed |  |
| lab-failover | p3-7-fo-java-go-restjava-1 | 2026-12-03T16:56:41.522235Z | passed | passed |  |
| lab-failover | p3-7-fo-go-java-restgo-1 | 2026-12-03T17:00:30.783420Z | passed | passed |  |
| lab-failover | p3-7-fo-java-go-restgo-1 | 2026-12-03T17:01:58.160428Z | passed | passed |  |
| lab-run | p3-7-a-go-1 | 2026-12-03T17:03:03.457292Z | passed | passed |  |
| lab-run | p3-7-a-java-1 | 2026-12-03T17:04:36.246051Z | passed | passed |  |

## Lab cells

| Label | Killed (from) | Surviving (to) | Scenarios passed | Seven tables equal |
|---|---|---|---|---|
| p3-7-a-go-1 | gateway-a | gateway-b | 8/8 | yes |
| p3-7-a-java-1 | gateway-a | gateway-b | 8/8 | yes |

## Failover runs

| Label | N | Killed | Kill time (UTC) | Surviving | Kind 1 | Kind 2 |
|---|---|---|---|---|---|---|
| p3-7-fo-go-java-restjava-1 | 45 | gateway-a | 2026-12-03T16:49:00.010783Z | gateway-b | 0 | 4 |
| p3-7-fo-java-go-restjava-1 | 45 | gateway-a | 2026-12-03T16:57:15.932749Z | gateway-b | 1 | 4 |
| p3-7-fo-go-java-restgo-1 | 45 | gateway-a | 2026-12-03T17:01:19.164383Z | gateway-b | 0 | 4 |
| p3-7-fo-java-go-restgo-1 | 45 | gateway-a | 2026-12-03T17:02:43.009738Z | gateway-b | 0 | 4 |

## Device moves

| Label | Device | Session at the kill | First session on the surviving gateway (UTC) | Seconds after the kill |
|---|---|---|---|---|
| p3-7-fo-go-java-restjava-1 | lab-device-1 | gateway-a (gen 1) | 2026-12-03T16:49:01.137868Z (gen 2) | 1.127 |
| p3-7-fo-go-java-restjava-1 | lab-device-2 | gateway-a (gen 1) | 2026-12-03T16:49:01.137084Z (gen 2) | 1.126 |
| p3-7-fo-go-java-restjava-1 | lab-device-3 | gateway-a (gen 1) | 2026-12-03T16:49:01.138980Z (gen 2) | 1.128 |
| p3-7-fo-go-java-restjava-1 | lab-device-4 | gateway-a (gen 1) | 2026-12-03T16:49:01.138336Z (gen 2) | 1.128 |
| p3-7-fo-java-go-restjava-1 | lab-device-1 | gateway-a (gen 1) | 2026-12-03T16:57:16.988003Z (gen 2) | 1.055 |
| p3-7-fo-java-go-restjava-1 | lab-device-2 | gateway-a (gen 1) | 2026-12-03T16:57:16.984172Z (gen 2) | 1.051 |
| p3-7-fo-java-go-restjava-1 | lab-device-3 | gateway-a (gen 1) | 2026-12-03T16:57:16.980688Z (gen 2) | 1.048 |
| p3-7-fo-java-go-restjava-1 | lab-device-4 | gateway-a (gen 1) | 2026-12-03T16:57:16.983438Z (gen 2) | 1.051 |
| p3-7-fo-go-java-restgo-1 | lab-device-1 | gateway-a (gen 1) | 2026-12-03T17:01:20.307110Z (gen 2) | 1.143 |
| p3-7-fo-go-java-restgo-1 | lab-device-2 | gateway-a (gen 1) | 2026-12-03T17:01:20.307322Z (gen 2) | 1.143 |
| p3-7-fo-go-java-restgo-1 | lab-device-3 | gateway-a (gen 1) | 2026-12-03T17:01:20.307198Z (gen 2) | 1.143 |
| p3-7-fo-go-java-restgo-1 | lab-device-4 | gateway-a (gen 1) | 2026-12-03T17:01:20.307000Z (gen 2) | 1.143 |
| p3-7-fo-java-go-restgo-1 | lab-device-1 | gateway-a (gen 1) | 2026-12-03T17:02:44.064881Z (gen 2) | 1.055 |
| p3-7-fo-java-go-restgo-1 | lab-device-2 | gateway-a (gen 1) | 2026-12-03T17:02:44.064903Z (gen 2) | 1.055 |
| p3-7-fo-java-go-restgo-1 | lab-device-3 | gateway-a (gen 1) | 2026-12-03T17:02:44.064920Z (gen 2) | 1.055 |
| p3-7-fo-java-go-restgo-1 | lab-device-4 | gateway-a (gen 1) | 2026-12-03T17:02:44.064621Z (gen 2) | 1.055 |

## Commands with more than one attempt

| Label | Command | Device | Attempt targets, in order |
|---|---|---|---|
| p3-7-fo-go-java-restjava-1 | `dc365553-f935-46e0-a8f8-9efa6e104007` | lab-device-1 | gateway-a, gateway-b |
| p3-7-fo-go-java-restjava-1 | `56f9b16f-6ba4-40b0-a691-f0bf75ee4e7d` | lab-device-2 | gateway-a, gateway-b |
| p3-7-fo-go-java-restjava-1 | `0edcd64a-df1e-428c-b808-532902d9799c` | lab-device-3 | gateway-a, gateway-b |
| p3-7-fo-go-java-restjava-1 | `55cfe129-b783-42c9-853f-199e1ee70fb0` | lab-device-4 | gateway-a, gateway-b |
| p3-7-fo-java-go-restjava-1 | `8d2fadd0-dc01-4f8a-8a70-63eda61905c5` | lab-device-1 | gateway-a, gateway-b |
| p3-7-fo-java-go-restjava-1 | `498585bc-46cd-470e-8da7-e12e4bf92ded` | lab-device-2 | gateway-a, gateway-b |
| p3-7-fo-java-go-restjava-1 | `4d74e871-e92a-4b1d-96db-cd708053a00e` | lab-device-3 | gateway-a, gateway-b |
| p3-7-fo-java-go-restjava-1 | `9030bd85-3a33-42f9-a4ab-0c046252cf45` | lab-device-4 | gateway-a, gateway-b |
| p3-7-fo-go-java-restgo-1 | `a84a9456-d580-4b36-82ea-072a7634575d` | lab-device-1 | gateway-a, gateway-b |
| p3-7-fo-go-java-restgo-1 | `fc980557-8289-4efb-9f5e-47edd8878149` | lab-device-2 | gateway-a, gateway-b |
| p3-7-fo-go-java-restgo-1 | `9658af58-4d74-49df-ae42-582e43cae498` | lab-device-3 | gateway-a, gateway-b |
| p3-7-fo-go-java-restgo-1 | `89e28c5a-6cab-40fb-bdb0-4adb1c1d0656` | lab-device-4 | gateway-a, gateway-b |
| p3-7-fo-java-go-restgo-1 | `040c9077-d5b2-4ac0-bcfd-e0903562338b` | lab-device-1 | gateway-a, gateway-b |
| p3-7-fo-java-go-restgo-1 | `11c4f00f-156b-4251-955b-7cef4031a40e` | lab-device-2 | gateway-a, gateway-b |
| p3-7-fo-java-go-restgo-1 | `b2d9ba77-ee4d-4c29-a644-e833806ea7e7` | lab-device-3 | gateway-a, gateway-b |

## Images

| Label | Service | Image | Id |
|---|---|---|---|
| p3-7-fo-go-java-restjava-1 | control-api | `fleetrelay-java-control-api:candidate` | `sha256:f18ab61762152de0843394187e90bd6f6cbb1fca48269e83d49c089545b7b4bd` |
| p3-7-fo-go-java-restjava-1 | device-sim | `fleetrelay-java-device-sim:candidate` | `sha256:06e0ea3d64be1c3d0d802fffe98226cc7917c667d71abadcda57866062bf2d8c` |
| p3-7-fo-go-java-restjava-1 | dispatcher | `fleetrelay-java-dispatcher:candidate` | `sha256:f7a7a2d00185005d0d08c6761fb7929afcf48f7b0e5052151efd6a4972ce0ec1` |
| p3-7-fo-go-java-restjava-1 | gateway-a | `fleetrelay-lab-stream-gateway:candidate` | `sha256:d4c4faed62df1631f31604f0245f32485d8a783800a928110b97ef6b0b02eccf` |
| p3-7-fo-go-java-restjava-1 | gateway-b | `fleetrelay-java-stream-gateway:candidate` | `sha256:f96271117d12058833792a7592ace444c6c98587285f74e1e25529bcf0e05ef4` |
| p3-7-fo-java-go-restjava-1 | control-api | `fleetrelay-java-control-api:candidate` | `sha256:1f1d4f431352df7071d6e856c05ae52aa9d9c2190e2eee73c7f79e710e03f391` |
| p3-7-fo-java-go-restjava-1 | device-sim | `fleetrelay-java-device-sim:candidate` | `sha256:c76f50b6ee9619a934c60b655c97e1505d01082a8debad7e05d7516f4e8b3c3e` |
| p3-7-fo-java-go-restjava-1 | dispatcher | `fleetrelay-java-dispatcher:candidate` | `sha256:b9fe73fffbdc492e04f770b0751cb3d27d03e22276d0a4ca942cffb99af2da4b` |
| p3-7-fo-java-go-restjava-1 | gateway-a | `fleetrelay-java-stream-gateway:candidate` | `sha256:5b7ca50d83ecb8d83798f9fb9f5af883c7f836ed5bdb8d93478e887b3782d63f` |
| p3-7-fo-java-go-restjava-1 | gateway-b | `fleetrelay-lab-stream-gateway:candidate` | `sha256:2cd1d397154a7b6037a89c6935b389841a0799e33878835a575bc9cb030b6195` |
| p3-7-fo-go-java-restgo-1 | control-api | `fleetrelay-lab-control-api:candidate` | `sha256:28ba96bac77e725a737f4d78aa6939cc4fa4a7c1f27e9016ab19588e923ed0ea` |
| p3-7-fo-go-java-restgo-1 | device-sim | `fleetrelay-lab-device-sim:candidate` | `sha256:ef5d81ef58432ec26144b057be31dbc6b10ae6a41eee70366f289cf4ad88e2e6` |
| p3-7-fo-go-java-restgo-1 | dispatcher | `fleetrelay-lab-dispatcher:candidate` | `sha256:b60f6e29333a1e459cfcb63c9873ec070e5909d48d26a740afde0977008a0a8e` |
| p3-7-fo-go-java-restgo-1 | gateway-a | `fleetrelay-lab-stream-gateway:candidate` | `sha256:8e9f348a82ce9b8b56e3006e68c45d7af19b0e0afc84fcaca46d4925a0f74702` |
| p3-7-fo-go-java-restgo-1 | gateway-b | `fleetrelay-java-stream-gateway:candidate` | `sha256:16831daef88bf31ca817964f9f8966b277445fbd36b967192431259dd7a8d073` |
| p3-7-fo-java-go-restgo-1 | control-api | `fleetrelay-lab-control-api:candidate` | `sha256:683143a6f614af3865a32ab358f1ac043356dcf8109383ff3cf9ddc0075f04f6` |
| p3-7-fo-java-go-restgo-1 | device-sim | `fleetrelay-lab-device-sim:candidate` | `sha256:41af722929f21adde32118ee4e78013ddde94fee0805541d4fa1592ed62f6a0e` |
| p3-7-fo-java-go-restgo-1 | dispatcher | `fleetrelay-lab-dispatcher:candidate` | `sha256:a41a6b4e980d98d191bda8644a31b6a4430eed0c6d8131d4f11693954d4fefc0` |
| p3-7-fo-java-go-restgo-1 | gateway-a | `fleetrelay-java-stream-gateway:candidate` | `sha256:8bbd0d3d7ca34be788f6180b154fabc3f4d3d6765260eddf56b7b86c7e2f0ee5` |
| p3-7-fo-java-go-restgo-1 | gateway-b | `fleetrelay-lab-stream-gateway:candidate` | `sha256:1d99d76a46246e8c77e793ad63ed261c2123cac97a161add50a4c82a1e1097df` |
| p3-7-a-go-1 | control-api | `fleetrelay-java-control-api:candidate` | `sha256:e8079258b37520c1a64f4e4c16faeff38c352cce79c1c50bc46c106700995ab4` |
| p3-7-a-go-1 | device-sim | `fleetrelay-java-device-sim:candidate` | `sha256:8da35f615e5b3dfe6a138a7231ccd3a0133466d6fbb329bd9b5d507aa7101dac` |
| p3-7-a-go-1 | dispatcher | `fleetrelay-java-dispatcher:candidate` | `sha256:b55c537a3fd5c4c2b2275345edea7b576fc4fcda1261bf3a61196772e3e051b6` |
| p3-7-a-go-1 | gateway-a | `fleetrelay-lab-stream-gateway:candidate` | `sha256:aa780275648ca56419a9d338b015c45e77e4e65df60314970d756ac1cbd50f25` |
| p3-7-a-go-1 | gateway-b | `fleetrelay-java-stream-gateway:candidate` | `sha256:a2b7deba0cd7389035f79480045c0df67e97f91e3a6d2758005f4f3be6f4db3e` |
| p3-7-a-java-1 | control-api | `fleetrelay-java-control-api:candidate` | `sha256:a42b2a365f9cef2f8e06014111b656d0da8b0e6a242b3d82b05136d1cdc0825d` |
| p3-7-a-java-1 | device-sim | `fleetrelay-java-device-sim:candidate` | `sha256:18684d5bc2fb7477341c684f770df2e5e9a99a2d9cc3dccad29485acce07b047` |
| p3-7-a-java-1 | dispatcher | `fleetrelay-java-dispatcher:candidate` | `sha256:a762a518c418cca039b472322d67cb369677c3c4eb834d2445ed09146991e509` |
| p3-7-a-java-1 | gateway-a | `fleetrelay-java-stream-gateway:candidate` | `sha256:f0a400850be461f97c752a69d7203ef98603dabf85c08c7fec433daa49b47220` |
| p3-7-a-java-1 | gateway-b | `fleetrelay-lab-stream-gateway:candidate` | `sha256:49237eafeef44ea84067ac5a01eea31db54d7f23e9c50e6878775cc6a31f69f8` |

## Superseded attempts

None.
