#!/usr/bin/env python3
"""P5-7 design and preregistration (thread model: virtual threads against platform thread pools, memory per session
and sessions held before p99 crosses a threshold, Java only).

  make-prereg.py design --out DIR
      write DIR/design.json: every rule of the package fixed before the first p5-7-cal- attempt (variant key and
      values, P5-3's variant parameters and pool formula, the pids override, the item 1a expectations per mode, the
      sweep, the threshold, the memory fit, the calibration procedure, cells, statistics, decision and conclusion
      rules, repeat rule)
  make-prereg.py prereg --evidence DIR --images IMAGES --cal-steps window/cal-steps.jsonl [--runs build/perf]
      write DIR/prereg.json from design.json and the calibration ledger; refuses when calibration is not complete
      or escalated, or when the evidence directory lacks common.py (shared code, copied at staging); prereg.json is
      never edited, except that window s4's superseded one (kept as superseded/prereg-s4.json) gives way to one that
      differs from it only as P5-7 AM5.2 says
  make-prereg.py sweep-try --prereg DIR/prereg.json --cell CELL --pair K
      print the try number a counted sweep pair starts at (past window s4's void sides, P5-7 AM5.4)
  make-prereg.py show-recording
      print the recording options of the sweep cells (P5-1's default settings file, JFR only)

The rules are this file's DESIGN; check.py loads this file and applies the same rules to the evidence.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import importlib.util
import json
import math
import os
import pathlib
import re
import subprocess
import sys

PACKAGE = "P5-7"
GROUP_SERVICES = ("control-api", "dispatcher", "gateway-a", "gateway-b")
GROUP_KEY = "java_opts_append[" + ",".join(sorted(GROUP_SERVICES)) + "]"  # P5-15 AM5.3: sorted
GATEWAYS = ("gateway-a", "gateway-b")
PROPERTY = "fleetrelay.threads"
MODES = {"virtual": f"-D{PROPERTY}=virtual", "platform": f"-D{PROPERTY}=platform"}
VARIANT_A, VARIANT_B = "virtual", "platform"
LAB_MIB = 256
LAB_PIDS = 128
CEILING_MIB = 1024
STEP_MIB = 64                    # Common to phase 5: phase 4's 64 MiB steps
MAX_ATTEMPTS = 6                 # per mode and calibration step
# P5-7 AM2.1: the 100-session step's memory limits, per service; rows written before AM2 carry no dispatcher key
LIMIT_KEYS = ("gateway_mem_limit_mib", "control_api_mem_limit_mib", "dispatcher_mem_limit_mib")
SERVICE_LIMIT_KEY = {"gateway-a": "gateway_mem_limit_mib", "gateway-b": "gateway_mem_limit_mib",
                     "control-api": "control_api_mem_limit_mib", "dispatcher": "dispatcher_mem_limit_mib"}
# P5-7 AM2.4: design.json before AM2; segment s1's calibration attempts ran under it
SUPERSEDED_DESIGN_SHA256 = "9c7ce6d9f121cbe4592138fd9bdaa9ab7f04c6a80f78ed44cc7802e611c07a17"
SUPERSEDED_DESIGN_FILE = "superseded/design-s1.json"
# P5-7 AM3.5: the design window s2 ran under (before AM3), kept byte-identical; its six calibration sweeps stay in
# the ledger and the denominator and do not enter AM1.9 or AM1.10
SUPERSEDED_S2_SHA256 = "93d348037335ec6b75ce3085614777e0b6ee536771bc4b591bde560da56a1a59"
SUPERSEDED_S2_FILE = "superseded/design-s2.json"
SUPERSEDED_SWEEPS = tuple(f"p5-7-cal-csw-{mode}-h{h}-t1-" for h in (0, 1, 2) for mode in ("virtual", "platform"))
JVM_RECORDS_REPEATS = 3          # P5-7 AM3.3: a sweep stopped on a failed JVM recording read runs again at most 3 times
# P5-7 AM4.3: the design window s3 ran under (before AM4), kept byte-identical; AM4.2: its fit attempts from step 1
# on were placed by a 64 MiB step per killed gateway, so the step number in their labels is not their step in the
# amended search; each counts in the step whose limits it ran at, if the search reaches them, and their labels stay
# taken
SUPERSEDED_S3_SHA256 = "ca264ce625bafeecec0fb8a6d1e9945f2826572a34d727815f8ddebbcd4aab62"
SUPERSEDED_S3_FILE = "superseded/design-s3.json"
S3_FIT_LABELS = ("p5-7-cal-fit-virtual-n2500-s1-t1", "p5-7-cal-fit-platform-n2500-s1-t1",
                 "p5-7-cal-fit-virtual-n2500-s2-t1", "p5-7-cal-fit-platform-n2500-s2-t1",
                 "p5-7-cal-fit-virtual-n2500-s2-t2")
FIT_STEPPED = ("control-api", "gateway-a", "gateway-b")   # design fit.limit_rule: the services a fit step raises

# P5-7 AM5: window s4's preregistration, superseded because its two sweep cells carried the fit cells' pair-schedule
# keys (pairs, first), which a counted sweep level never records, so the runner refused every sweep level at setup.
# Kept byte-identical; the next prereg.json is written from the same calibration ledger and differs from it only in
# created_utc and those four keys (AM5.2)
SUPERSEDED_PREREG_SHA256 = "4d1b0a8686d8b64b5cbfb266ab0cd9ec44218fe8bb095bc7a1fe5f428f4d9a04"
SUPERSEDED_PREREG_FILE = "superseded/prereg-s4.json"
SUPERSEDED_PREREG_SEGMENT = "s4"
AM5_SWEEP_CELLS = ("sweep", "aa-sweep")
AM5_DROPPED_KEYS = ("first", "pairs")
# AM5.4: the 80 sweep sides window s4 ran under it, each refused at setup on its first level (no service started,
# no load, no sample): void, published, in the denominator, no pair's try; their labels stay taken. A closed list
# (label: run_digest of its run.json), not a rule: any other setup refusal is a failed try as before
AM5_VOID_SWEEP_RUNS = {
    "p5-7-sw-p0-a-s100": "a37eed26e6e96f159ec746dd53fb2fcb9c824939a41b1c281a498662cfb4c7de",
    "p5-7-sw-p0-b-s100": "1ad7b7c1b354e5e732016aac8b6ab2fee4b493619e489dfb79a490cd43200385",
    "p5-7-sw-p1-a-s100": "2df5400666161a8dd537fc8886a8c34f7d6856f58bbb98e830e435514e75b820",
    "p5-7-sw-p1-b-s100": "d6d7546ce9ed520de582ea246a232e2270f2ef7199321a0e025e024f45837c2e",
    "p5-7-sw-p2-a-s100": "be404fbf164c864add3735b24cceb4772c59c56209978e7d11095bdb5ba11b84",
    "p5-7-sw-p2-b-s100": "d3b47b36c077c0675e7b495e0ab11cdaf1e00e55c455430e604ea3d51611513a",
    "p5-7-sw-p3-a-s100": "431f46c06af29a4c5e7fa42af4fe178f16dac4787d067d8f3915419005bb5110",
    "p5-7-sw-p3-b-s100": "4e307b6948e934df20b505f77cab6c790dac15bec18c31c3ccea39d249e76ad6",
    "p5-7-sw-p4-a-s100": "25198df771eb19b34019c903b317f620d8493b1f4eb2a78c31e09186a3491562",
    "p5-7-sw-p4-b-s100": "ee8a16eb1417a4892e84bfc30865415bc804b9c8ad9f95e3454d507b706c8413",
    "p5-7-sw-t2-p0-a-s100": "739ae2bf04ee9e2937fa94f465e0244649d71416bbb8252a372537e1b409b760",
    "p5-7-sw-t2-p0-b-s100": "ab3d0e8fbb616c9196e1e7e63e4cb622316722cd505ffb753fc5b973c84b5cca",
    "p5-7-sw-t2-p1-a-s100": "1880fed38f41fa8e828cc06f09c8e4457a3480fe2ea45d4b2e12d09efb8ee263",
    "p5-7-sw-t2-p1-b-s100": "4391a00efb3ec501dd9b6c46fdb798141db7d6019a223d3b06d0e13dd69c7ebb",
    "p5-7-sw-t2-p2-a-s100": "61f508f8902463ca787222e11b22dfe782bbebf5c12189a223dd5906f5b405c5",
    "p5-7-sw-t2-p2-b-s100": "7ea466c1c4de4eda6950c6f3a15e90527c24302ec9de2f05488c3f4409e19d3d",
    "p5-7-sw-t2-p3-a-s100": "ceedc7abea5c27991cdd8031d9e09e872702582c59697fe8c434311bb0c9d760",
    "p5-7-sw-t2-p3-b-s100": "05a682ed22981b864cfe3dc513b1923d061445cec0b4bd980005451c806a6ecf",
    "p5-7-sw-t2-p4-a-s100": "2ce68a7c24571d2f1871e4c5d3de033899a0a77960272ace602df7e69e0a9187",
    "p5-7-sw-t2-p4-b-s100": "281ba9c3b2b0fcf8f0daa4d6ba69a51d75176cd0d492d69fc0c269d6afd0f9a2",
    "p5-7-sw-t3-p0-a-s100": "3ff78a53b03368c10c5a3a9ee240d7c518c948f4661cdad074f2cee18ec46b2a",
    "p5-7-sw-t3-p0-b-s100": "53994786a298eb7a98d141b180de71777462d080f6dbc74768ac38c9e249bb81",
    "p5-7-sw-t3-p1-a-s100": "bf76f47e01479fba5c86c4f8ca9b8bb624690712d18f13463ecfce4514a5cab2",
    "p5-7-sw-t3-p1-b-s100": "fc8526e1890feb87a8b17dbe2e8d6ee2d82e1d2b59218a958f47fc31072fc6a1",
    "p5-7-sw-t3-p2-a-s100": "da410299f58ecf213e12bd21b8675c0705b53c0a0ee06bd2de356a8bbc333732",
    "p5-7-sw-t3-p2-b-s100": "ca1ffe606ed8c951c04179a43c1f1dfcbfb9e59df237aa6c0f6ba808623b96e1",
    "p5-7-sw-t3-p3-a-s100": "c5c63418bfecf53b41ea463c0dbd20d65016a36d93bddc8fa9a92e60adea1757",
    "p5-7-sw-t3-p3-b-s100": "c9224bd5ba263becfe236a78b1b0f13ec60e64e0849ea1526f97279d8c9d1e7b",
    "p5-7-sw-t3-p4-a-s100": "6411ef2caa4a4f30ecf61e9aad3e66ac16e6133678a1e0a999747ba58b0cc5ed",
    "p5-7-sw-t3-p4-b-s100": "0634f0ee4f2ec79059dbb7fdff637b459dac7ff0a1c94908a5c23003fb277cff",
    "p5-7-sw-t4-p0-a-s100": "fbadc60ef346334e6ca424fc9ffdf59b2d457dbb088ae4764f5f77acebce5c40",
    "p5-7-sw-t4-p0-b-s100": "681ad0bb96f609ab34236b5d0f4cbc673faa931056b8b85b1117d5263b496ecd",
    "p5-7-sw-t4-p1-a-s100": "12a7e48bb14901370a850bda8752e80cacc7a113a8976114e78070d61d858bb1",
    "p5-7-sw-t4-p1-b-s100": "61bb09b9588a32c0ab2c783c8b3567e726869eace21a94efa0aa8e9635cfed81",
    "p5-7-sw-t4-p2-a-s100": "bc78296a166317f246d98a76376fc0efae2f79d8a81f08f1df400d5917c81f77",
    "p5-7-sw-t4-p2-b-s100": "e3a4d7174ac4490c8d6d4541e901b794d1d6ea33b42852e12c12160c3f1c090b",
    "p5-7-sw-t4-p3-a-s100": "1b65003e1c12c99db408cc1f904b596b56c081eb785d385f2f494316803a5ccc",
    "p5-7-sw-t4-p3-b-s100": "8b6bd6a6bf22ff8a11d4c9387981969653f3a8ad2bb4c5ab5de72a1b16e8bbb3",
    "p5-7-sw-t4-p4-a-s100": "83848e8d560199967d6795ab6986421911bb15080d21fab1d837f7c3eb089107",
    "p5-7-sw-t4-p4-b-s100": "ad1a1ff994e29ef35f0215ea829658febe942e265dab8f553b07c93308cffb80",
    "p5-7-swaa-p0-a-s100": "a9233926ded8687c0e4801914b5b7a919531305d80b6d6537909d416e0676ea3",
    "p5-7-swaa-p0-b-s100": "fddd1a7669c88f6dca9ac742704207b62b791367435ddeb97a951a3a73b41c46",
    "p5-7-swaa-p1-a-s100": "b4b0ebad191eee2cfca8d3aaf084137332ff1548bfd07377de228fe0f675f877",
    "p5-7-swaa-p1-b-s100": "1786fbe482a6d1b33fa02ab55ae799981678607802be543a4755aa4890c0e336",
    "p5-7-swaa-p2-a-s100": "081c9b176d09ece5d976dadbf4470fe3a87e62fb944d0a886c69995a655c5ebb",
    "p5-7-swaa-p2-b-s100": "b4160daf8a627557575108f6ba6dbf21264c5886fd647d89b293b16390dbd9d3",
    "p5-7-swaa-p3-a-s100": "d392e8e4bb4377c7d359da73f5980ba1786977bb7bcadaa399051b404c9a04ef",
    "p5-7-swaa-p3-b-s100": "de47142f41dc4adec0d77c93be92775b71bcae0743b69f3891a6575e8d6b417d",
    "p5-7-swaa-p4-a-s100": "9b500748b62a9ac1a932e262ee8475f50632f378d6dde045317558a91ed06769",
    "p5-7-swaa-p4-b-s100": "c068b099cdf7174370215785aec7a97f17592cd40488355506b6cb4445dca20a",
    "p5-7-swaa-t2-p0-a-s100": "b97c4d0bb5050adbef8077553232f8fcf939024fad4cf91f3d1a09e1a6b13d75",
    "p5-7-swaa-t2-p0-b-s100": "c0537972bf1ce51d32148a1fee90847c6af2bf580642a09c44cb601d1be68500",
    "p5-7-swaa-t2-p1-a-s100": "29d9d550841b892cde778d90a6327dc17d62c6371e74fe13e24d293a048dddf9",
    "p5-7-swaa-t2-p1-b-s100": "4f08518ffd23b3256617ef5bbdcf4c7f4c1bbb156bc1c6bcb0351451afb66359",
    "p5-7-swaa-t2-p2-a-s100": "718a6545816210fd5cbacac82cf075a8735e7038cb05c3ae3ba336406b3eaa88",
    "p5-7-swaa-t2-p2-b-s100": "781be498d2d17bcdca7165f476a2e3b031d328f533bad78e6d262109bd6617c4",
    "p5-7-swaa-t2-p3-a-s100": "7f9fc9ddf0e01f8d4385a792170373ebae50ffabbc29c04dc2c20cca705dc731",
    "p5-7-swaa-t2-p3-b-s100": "17483dcc31fc4607795332b73a46a6485cf0c48d0430d1df80dfd7d4e18c9ead",
    "p5-7-swaa-t2-p4-a-s100": "91b4c184d0f8c6f11b7f07ffe1993d35064b0054895e2d8306760abbb04fdf46",
    "p5-7-swaa-t2-p4-b-s100": "09ee6327e3032ca9b2744a64a25784d78089ca7e70598c4ad9df4d1901a60ba4",
    "p5-7-swaa-t3-p0-a-s100": "11eb74c8be4fae380ae3fd7e84d56a658afa95922fc3127e6c4e410402048ca7",
    "p5-7-swaa-t3-p0-b-s100": "2d966c29ddf28f05c2ff8181650a691f4dba9fa8a82239acc96ebe4c38bfa1eb",
    "p5-7-swaa-t3-p1-a-s100": "1428daa632466334dec80b2fa6a37133d7f37e2eac17642d95bedb7e18f1ae20",
    "p5-7-swaa-t3-p1-b-s100": "a5efabdbb06461374b2e663ac41b5a15f8f31bf5aa3334d98b27bcad9461ccee",
    "p5-7-swaa-t3-p2-a-s100": "e71bfd26acb31f849b2225c38d1db7a1922d4c43a818f6d9584a05fa39331246",
    "p5-7-swaa-t3-p2-b-s100": "18228a5a8662545a2f9b14703da799ee69481dc46aa8cfce65415f559998a50d",
    "p5-7-swaa-t3-p3-a-s100": "39aa411b4c7a2ba1169c396e9aa954b20150527a6655010ecae018b64cf5bf30",
    "p5-7-swaa-t3-p3-b-s100": "197696ae09aaeb828411b2c1a949862f0221c23b31569ff70104b24555b326c2",
    "p5-7-swaa-t3-p4-a-s100": "0d625cc1fbf386d9286980bb2c8f35e18b5b17e828e8f89e87b44a95ba620891",
    "p5-7-swaa-t3-p4-b-s100": "98ce8b3826fbd98bf7b95da6727079a1c0abe1b706b467830e68470829321497",
    "p5-7-swaa-t4-p0-a-s100": "3a4a46e91003f7db17532814456ab92ab7fd42e24597c45369f9c28abcf9f286",
    "p5-7-swaa-t4-p0-b-s100": "45ad40a4969c9526c14c907e70bec497724362f6029311ef824264ad1a9102a1",
    "p5-7-swaa-t4-p1-a-s100": "a4b60683a286a545d42c91d861f02c0744f715a0342c494f1a1830f85358c06b",
    "p5-7-swaa-t4-p1-b-s100": "c6aa418abc0545da66ecbd9255028602bf35af6d901d79745b30018a854ea7c5",
    "p5-7-swaa-t4-p2-a-s100": "0d4b9860f20531e6ea97721bb6c9f642f113055ab4e7436acc00d0bb78664933",
    "p5-7-swaa-t4-p2-b-s100": "5c964c23d188c6199804778320b298473329bd8ef3b8f82d065e7f37c4de2dc3",
    "p5-7-swaa-t4-p3-a-s100": "81b3ad1fae51220011ff6187ed2256409e7c59a4f2b9677a88b9c800b4180963",
    "p5-7-swaa-t4-p3-b-s100": "4d81d722f640c1e0afb6fd17c48b41ecbac97495a5ad471ac201f641c735aaf0",
    "p5-7-swaa-t4-p4-a-s100": "9bc5d5cc5bbaea5b179e8c8857cbf5a21cb5a599351f190ba0dba1b61d4b80b5",
    "p5-7-swaa-t4-p4-b-s100": "d9d38c5457943c1621abc149cb9ad8bd3bc3ef54f089d9231712f28491d87e13",
}
# AM5.3: the 40 fit runs window s4 ran under it, kept: each records its digest and is accepted against the current
# prereg.json when its cell is the same in both documents and every other counted-run check passes. A closed list
AM5_KEPT_FIT_RUNS = {
    "p5-7-f0-p0-a": "6684b26c3aebd170641dd2f6339578fc115be390952fca814db50ba920787e16",
    "p5-7-f0-p0-b": "421b319797ae76f74cfeebc724000234e7aaeb2f8c98332d693f2230b9f0a3f3",
    "p5-7-f0-p1-a": "01bbb9a10d1593843e36e0f0fd22b1881fda18287606c26f8361ce7084b99fcc",
    "p5-7-f0-p1-b": "b546f79c24b3d366f38a07c50a65c9d083d223fab925b7ef77f5341177be04c9",
    "p5-7-f0-p2-a": "ecdab09a0052c0d593e2c815ebe048e96959edaeaace0b093db040372f25b4a6",
    "p5-7-f0-p2-b": "dbeac99c46e08f4aa97fee52db648b2e5b3389d6dc26db4a1a60bc3cae767b29",
    "p5-7-f0-p3-a": "0f98e11231e34f3b30ede610480a204ecf2305f1293f8befe34effe9d97a875f",
    "p5-7-f0-p3-b": "622c31a0bfd207f11fdc699517e319177d347151c0c8454babe5faf8fa90cc91",
    "p5-7-f0-p4-a": "92b5ce9974c4250f43e8a629b43c0db82b1a2aabd3497f7a9e4d862a02bc2a06",
    "p5-7-f0-p4-b": "f421e7a4f20362e7fe15c2ccb77b13d9f6dfd19a5fb37f2b4fd2e919e591727a",
    "p5-7-f100-p0-a": "5e6a0a4b1d08393d255c420e6ab208fb084eae3c77dcbc78e8a829763a83137d",
    "p5-7-f100-p0-b": "e213204243c0402924fde2dd579c3787ac2b8879e2531941a1f0b8db9f2f514c",
    "p5-7-f100-p1-a": "d66601ab597e45865745e64bf60a94b890f5b2ca5e8586b5cd59ecbd068ad4ca",
    "p5-7-f100-p1-b": "41e42f6970f2077b9edd35e57b0e2dd7ba12e3a7cf486f584a100140c5527173",
    "p5-7-f100-p2-a": "4879fb4f4b6c17907c05052729772ff6fa78fb2899c315dcd3eecfa5f120e0d3",
    "p5-7-f100-p2-b": "574c995d2a71bd484b40fd69b93fcdd522bc167c56d4a08ce5cbd9676685ca10",
    "p5-7-f100-p3-a": "eae2f63a199fd0af0dfe035907805b9788b95fb0816818af3e5383b4bef443b5",
    "p5-7-f100-p3-b": "b33a255c70ef2ec8f6cf8669d94af8d300cf4d901270c944682462e40ac82851",
    "p5-7-f100-p4-a": "c3c9fa92eb46c2f9ef75382661301aeedec6e2b4d4958b1dd4d3c49070f35b2a",
    "p5-7-f100-p4-b": "d310f8fe79669f03a3ebc0b256dae69d817b8b57809bb63a14fa5c28c80c0241",
    "p5-7-f1000-p0-a": "5c18480b7000eb3855f63499bd106b0b94a04703db08b7195885c8e20d1ad9c7",
    "p5-7-f1000-p0-b": "be8bcf8c80875460b92297c71050979ad90bcb0984fae1ec63615d7914d25b2b",
    "p5-7-f1000-p1-a": "86f187212d1881e2c5bed4f4bc4a3de77112a278fce84dcb751a9e674e0820ec",
    "p5-7-f1000-p1-b": "14ff939ddb07ad0c764b8c4ca08db343af19e489b3342cc948038bedcc78983d",
    "p5-7-f1000-p2-a": "2b003309ccaac191856ffeb4c4a7b9ce6c4bd73f0da8536fe8785f69b583ecb1",
    "p5-7-f1000-p2-b": "daf330934396322440a62587d8dfa6829d3ef2197ec4e4c69a5e9aa35055357b",
    "p5-7-f1000-p3-a": "69245b6f5993bfb595422f4f3e66a7eb5cc2365e48926d55881b85aa89c55b6f",
    "p5-7-f1000-p3-b": "a806625dbe5d40c45a0f86995aaa5e4061306c88e9b5ab4660db87bab892ff07",
    "p5-7-f1000-p4-a": "54335591a6c8b439badb45fd300c7e980e77cb757a8630b0b88ed072b4d16773",
    "p5-7-f1000-p4-b": "4f7907b5f23e7f1919923ec7fd9f6697bb70a1d7c1623719dbfc8e2954f6b14f",
    "p5-7-f2500-p0-a": "ae91d84344bfa9eb01eef8b4ba1f01d0996ff9b05dd89eedfab222b723042a86",
    "p5-7-f2500-p0-b": "032fbbf736b9652875bbaedb829aacf61661f5b785d2cd3462711e144bc328cb",
    "p5-7-f2500-p1-a": "2d7546273ff4d98e484058dff36a01df5960b2020d74105bcd3cbc059a928a05",
    "p5-7-f2500-p1-b": "0930814a4fda8d079f6621b4d9cf9a617169bcf1e73e5245d924f4a315839c49",
    "p5-7-f2500-p2-a": "47d3e6ec73f1017dfda42b8452450474ec4d73f77e5708537ae8ccf50123e438",
    "p5-7-f2500-p2-b": "4581ee8e13459847ae778e133d2aa0327f0df952dcfa737d4bb3c087da4d0b0b",
    "p5-7-f2500-p3-a": "c65fa6a97d1294371b3ca9690ab2bc1e8f4d551321dd7bc59440beaadffe3e5b",
    "p5-7-f2500-p3-b": "3a5a05f3558c0f6eb3d6ae13533bdd157e470eaf16bbdbb77d8af8c735289519",
    "p5-7-f2500-p4-a": "124d0dd613cb204a8d35330069013159561a4f9fbc6e0a527b556ccabf8104e5",
    "p5-7-f2500-p4-b": "a2201344e2d0e0deb09e4e592648bb61dc4ed9fa93ba46682a7bc14146eb3836",
}


def run_digest(run):
    """SHA-256 of a run.json's content without the `published` block lab-run publish adds, as sorted compact JSON
    (P5-7 AM5's closed lists): the same for a published copy and for the attempt directory after publish's path
    rewriting."""
    body = {key: value for key, value in run.items() if key != "published"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def sweep_side_prefix(cell_prefix, pair, side, try_=1):
    """A counted sweep side's label prefix: <cell prefix>[t<r>-]p<k>-<a|b>-."""
    return f"{cell_prefix}{'' if try_ == 1 else f't{try_}-'}p{pair}-{side.lower()}-"


def am5_void_side(prefix):
    """P5-7 AM5.4: whether a counted sweep side's label prefix is taken by one of window s4's void sides."""
    return any(label.startswith(prefix) and re.fullmatch(r"s\d+", label[len(prefix):])
               for label in AM5_VOID_SWEEP_RUNS)


def am5_void_try(cell_prefix, pair, try_):
    """P5-7 AM5.4: a sweep pair try whose labels window s4's void sides took (either side): no try of the pair."""
    return any(am5_void_side(sweep_side_prefix(cell_prefix, pair, side, try_)) for side in ("A", "B"))


def am5_active(evidence):
    """P5-7 AM5 holds in an evidence directory that keeps window s4's superseded preregistration."""
    return (pathlib.Path(evidence) / SUPERSEDED_PREREG_FILE).is_file()


def first_sweep_try(cell_prefix, pair, am5):
    """The try number a counted sweep pair starts at: 1, or under AM5 past the tries window s4's void sides took
    (AM5.4)."""
    try_ = 1
    while am5 and am5_void_try(cell_prefix, pair, try_):
        try_ += 1
    return try_


def am5_prereg_difference(old, new):
    """P5-7 AM5.2: the problems with a preregistration that replaces the superseded one. Every field is equal except
    created_utc (later in the new one) and, in the two sweep cells' parameters, the keys pairs and first, which the
    superseded document has and the new one has not. Returns [] when that is the only difference."""
    problems = []
    dropped = {("cells", cell, "parameters", key) for cell in AM5_SWEEP_CELLS for key in AM5_DROPPED_KEYS}
    canon = lambda value: json.dumps(value, sort_keys=True)

    def walk(a, b, path):
        if isinstance(a, dict) and isinstance(b, dict):
            for key in sorted(set(a) | set(b)):
                sub = path + (key,)
                if sub == ("created_utc",):
                    continue
                if sub in dropped:
                    if key not in a or key in b:
                        problems.append(f"{'.'.join(sub)}: the superseded document has it and the new one has not")
                    continue
                if key not in a or key not in b:
                    problems.append(f"{'.'.join(sub)} is only in the {'new' if key in b else 'superseded'} document")
                    continue
                walk(a[key], b[key], sub)
        elif canon(a) != canon(b):
            problems.append(f"{'.'.join(path) or 'the document'} differs")

    walk(old, new, ())
    if not str(new.get("created_utc") or "") > str(old.get("created_utc") or ""):
        problems.append("created_utc is not later than the superseded document's")
    return problems


def am5_replacement(evidence):
    """(superseded document or None, refusal or None) for `prereg` in EVIDENCE: prereg.json is never edited, except
    that window s4's superseded preregistration, kept byte-identical in superseded/prereg-s4.json, gives way to a
    new one from the same ledger (P5-7 AM5.2)."""
    evidence = pathlib.Path(evidence)
    target, kept = evidence / "prereg.json", evidence / SUPERSEDED_PREREG_FILE
    old = None
    if kept.is_file():
        if sha256_bytes(kept.read_bytes()) != SUPERSEDED_PREREG_SHA256:
            return None, f"{kept} is not the superseded preregistration {SUPERSEDED_PREREG_SHA256[:12]}"
        old = json.loads(kept.read_text(encoding="utf-8"))
    if target.exists() and (old is None or target.read_bytes() != kept.read_bytes()):
        return old, f"{target} exists: prereg.json is never edited"
    return old, None

# P5-3 design section 3.1 and GatewayThreads (constants, not configuration): the platform variant's parameters.
FIXED_TASKS = 82
MIN_CALLBACK_THREADS = 16
CALLBACK_DIVISOR = 17
MIN_SESSION_PERMITS = 9
UNLIMITED_F = 1024
FIXED_POOLS = {
    "gateway": {"tomcat (http-pt-)": 24, "heartbeat (connect-heartbeat)": 1, "watch tick (ws-watch-tick)": 1,
                "watch GETs (ws-watch-get-)": 8},
    "control-api": {"tomcat (http-pt-)": 32},
    "dispatcher": {"http (dispatcher-http-)": 8, "probe workers (dispatcher-probe-)": 8},
}
PIDS_ROUND = 64

SCHEDULE = [100, 250, 500, 1000, 2000, 3000, 5000]
RATE_PER_SESSION = 0.05          # P4-5's 1,000-session rate (50 commands/s) divided per session
RATE_HALVINGS_MAX = 4
THRESHOLD_US = 3_000_000         # the ACK deadline (contract-inventory section 7)
THRESHOLD_MULTIPLE = 10          # the other proposal, kept for the record; not used unless the design says so
METRIC = "ack"
DURATIONS = {"warmup_seconds": 60, "steady_seconds": 120, "timeout_ms": 10000, "pre_idle_seconds": 30,
             "hold_seconds": 60}
FIT_COUNTS = [0, 100, 1000, 2500]
THROTTLE_SHARE = 0.10
PAIRS = 5
THREAD_PREFIXES = ["grpc-pt-", "connect-", "http-pt-", "ForkJoinPool-"]
SWEEP_RECORDS = {"kinds": ["jfr"], "jfr_maxsize_mib": 16, "settings": "java/perf/jvmrec-default.jfc"}


def budget(pids_max):
    """(C, A) of the platform gateway for a container pids.max (P5-3 section 3.1, GatewayThreads.Budget)."""
    if pids_max is None:
        f = UNLIMITED_F
    else:
        f = int(pids_max) - FIXED_TASKS
    c = max(MIN_CALLBACK_THREADS, -(-f // CALLBACK_DIVISOR) if f > 0 else 0)
    return c, f - c


def pids_needed(sessions):
    """The smallest pids.max whose session permits A hold `sessions` streams on one gateway."""
    pids = FIXED_TASKS + MIN_CALLBACK_THREADS + MIN_SESSION_PERMITS
    while budget(pids)[1] < sessions:
        pids += 1
    return pids


def pids_override(schedule=None):
    """The preregistered pids_limit: pids_needed of the schedule's largest level, every session on one gateway (the
    loadgen spreads sessions over both gateways, but a gateway that restarts or is slow to accept can take more than
    half), rounded up to a multiple of PIDS_ROUND as P5-3's suggested values are."""
    top = max(schedule or SCHEDULE)
    need = pids_needed(top)
    return int(math.ceil(need / PIDS_ROUND) * PIDS_ROUND)


PIDS_LIMIT = pids_override()
C_AT_OVERRIDE, A_AT_OVERRIDE = budget(PIDS_LIMIT)


def expectations(pids_limit=PIDS_LIMIT, kind="java-only"):
    """The item 1a expectations of a cell: each gateway's cgroup path read inside is 0::/, and its started grpc-pt-
    threads are 0 in virtual mode and C at the override in platform mode (per variant; an A/A cell of the virtual
    mode expects 0 on both sides)."""
    c = budget(pids_limit)[0]
    expect = {}
    for gateway in GATEWAYS:
        expect[f"cgroup_root.{gateway}"] = "0::/"
        expect[f"threads.{gateway}.grpc-pt-"] = ({"A": 0, "B": 0} if kind == "java-aa" else {"A": 0, "B": c})
    return expect


_DESIGN_BASE = {
    "package": PACKAGE,
    "schema": "p5-7-design-1",
    "amendments": "P5-7 AM1 (AM1.1-AM1.15), AM2 (AM2.1-AM2.5: the 100-session step's memory limit found by "
                  "Common to phase 5's 64 MiB steps; the calibration and counted sweeps run at that limit), AM3 "
                  "(AM3.1-AM3.8: how a sweep level is read; see sweep.level_reading) and AM4 (AM4.1-AM4.4: the "
                  "fit calibration's 64 MiB step and window s3's fit attempts; see fit.step and "
                  "calibration.s3_fit)",
    "superseded_designs": [
        {"sha256": SUPERSEDED_DESIGN_SHA256, "segments": ["s1"], "file": SUPERSEDED_DESIGN_FILE,
         "why": "design.json before P5-7 AM2: segment s1's six calibration attempts (p128 and c100 at the lab's "
                "256 MiB) ran under it; AM2 changes no rule those attempts were run or classified by, so they stay "
                "valid under this design (P5-7 AM2.3, AM2.4)"},
        {"sha256": SUPERSEDED_S2_SHA256, "segments": ["s2"], "file": SUPERSEDED_S2_FILE,
         "why": "design.json before P5-7 AM3: segment s2's four 100-session attempts and its c100-held decision (L = "
                "320 MiB) stand, AM3 changes no rule they were run or classified by; its six calibration sweeps "
                "stay in the ledger, the evidence and the denominator but do not enter AM1.9 or AM1.10 "
                "(calibration.superseded_sweeps; P5-7 AM3.5)"},
        {"sha256": SUPERSEDED_S3_SHA256, "segments": ["s3"], "file": SUPERSEDED_S3_FILE,
         "why": "design.json before P5-7 AM4: segment s3's four calibration sweeps, its csw-held decision and its "
                "fit attempts stand, AM4 changes no rule they were run or classified by; its five fit attempts from "
                "step 1 on count in the fit search at the limits they ran at, not at the step number in their labels "
                "(calibration.s3_fit; P5-7 AM4.2)"},
    ],
    "variant_key": GROUP_KEY,
    "variant_key_note": "P5-15's canonical spelling of the contract's group (services in sorted order)",
    "modes": dict(MODES),
    "A": VARIANT_A, "B": VARIANT_B,
    "variant_rule": "the two modes differ only in -Dfleetrelay.threads, appended to all four Java services; the "
                    "virtual arm sets it explicitly so both arms carry one option; both carry the same pids_limit, "
                    "memory limits, thread prefixes and item 1a expectations (per-variant counts are the only "
                    "mode-dependent value, implied by the variant key)",
    "platform_variant": {
        "source": "P5-3 design section 3.1 and docs/java-port/phase5/P5-3.md (constants in GatewayThreads and "
                  "StoreThreads)",
        "fixed_tasks": FIXED_TASKS, "min_callback_threads": MIN_CALLBACK_THREADS,
        "callback_divisor": CALLBACK_DIVISOR, "min_session_permits": MIN_SESSION_PERMITS,
        "unlimited_f": UNLIMITED_F, "fixed_pools": copy.deepcopy(FIXED_POOLS),
        "formula": "F = pids.max - 82; C = max(16, ceil(F / 17)) gRPC callback threads (grpc-pt-), prestarted; "
                   "A = F - C session permits (one platform thread per Connect stream or console writer)",
        "left_virtual": "Ctx.call I/O workers (P5-3 AM1), the pgjdbc connect executor and Hikari's maintenance "
                        "threads (P5-3 AM2) stay virtual in the platform mode",
        "platform_only": "the 10 ms interrupt bridge on the store deadline timer (P5-3 AM2, design section 3.4)",
    },
    "pids": {
        "lab": LAB_PIDS, "override": PIDS_LIMIT, "c_at_override": C_AT_OVERRIDE, "a_at_override": A_AT_OVERRIDE,
        "rule": "pids_limit = the smallest pids.max whose A holds the schedule's largest level on one gateway, "
                f"rounded up to a multiple of {PIDS_ROUND} (P5-3 AM4: >= 1,145 for 1,000 sessions, >= 5,395 for "
                "5,000); one value for every application service and both modes (P5-15 item 1), never a variant key",
        "binds_check": "calibration phase p128 runs 100 sessions at the lab's pids_limit 128 once per mode and "
                       "records whether the platform mode's session permits (A = 30 per gateway at 128) refuse "
                       "streams; the outcome is reported, it does not change the override",
        "c_note": "C follows the override (a higher pids_limit prestarts more callback threads); the platform "
                  "variant's idle memory therefore depends on the preregistered override, a limit of the comparison",
    },
    "jvm_checks": {
        "thread_prefixes": list(THREAD_PREFIXES),
        "expect": "cgroup_root.<gateway> = 0::/ for both gateways; threads.<gateway>.grpc-pt- = {A: 0, B: C} in a "
                  "virtual-against-platform cell and {A: 0, B: 0} in the virtual A/A cell",
        "rule": "P5-15 item 1a, run by the frozen runners before every attempt's measure step; an unmet expectation "
                "voids the attempt, which stays in the evidence and in the denominator",
        "never": "no JVM and no jcmd is started inside any container; thread counts come from the host's /proc "
                 "(item 1a) and from the JFR records the sweep cells carry",
    },
    "sweep": {
        "schedule": list(SCHEDULE),
        "rate_per_session": RATE_PER_SESSION,
        "rate_rule": "P4-5's 1,000-session rate (50 commands/s) divided per session; calibration halves it (at most "
                     f"{RATE_HALVINGS_MAX} times) only when a calibration sweep level shows the load generator beyond "
                     "its self-saturation limits in a way that counts (sweep.level_reading: not beside a break on a "
                     "Java service's memory limit or a stream refusal, not in the warm-up only)",
        "metric": METRIC,
        "threshold_us": THRESHOLD_US,
        "threshold_rule": "absolute: 3 s, the ACK deadline (contract-inventory section 7); fixed here, before any "
                          "calibration, the same for both modes (the other proposal, a multiple of the virtual "
                          "mode's 100-session p99, would depend on a calibration figure)",
        "level_holds": "P5-1 sweep.py: attempt exit 0, summary not void and without failure, steady-window ack p99 "
                       "at most the threshold, no timeout, no receipt-less failure and no error",
        "lower_bound": "a sweep whose schedule is exhausted reports its last level as a lower bound",
        "level_reading": {
            "basis": "P5-7 AM3.1-AM3.4, applied identically by check.py (read_sweep, next_action, sweep_side, "
                     "sweep_status, the held values) and cal.py (run_sweep) to calibration and counted sweeps in both "
                     "modes",
            "beyond_at_break": "a level's instrument_verdict beyond counts as the load generator beyond its limits "
                               "(AM1.8's Escalate in counted sweeps, AM1.10's halving in calibration) only when the "
                               "level is not a break of the measured system: one of the four Java services "
                               "(control-api, the dispatcher, the gateways) killed at or exiting on its memory limit, "
                               "or a gateway refusing streams for want of a session thread (the platform mode's permit "
                               "refusal, gRPC RESOURCE_EXHAUSTED \"stream thread limit reached\" in the load "
                               "generator's grpc_status_details; another RESOURCE_EXHAUSTED description is not a "
                               "refusal; the by-kind count stands in only for details capped under \"other\"); at "
                               "such a break the beyond is recorded beside it, the level's kind is the break's, and "
                               "nothing else follows from it; device reconnections alone are not a refusal (the "
                               "load generator's own sessions reconnect when it saturates) and leave the beyond "
                               "counting (AM3.1)",
            "beyond_warm_up": "a beyond whose reasons in loadgen/check.json all concern the warm-up window (the "
                              "steady window within the load generator's limits) does not count for AM1.8 and "
                              "AM1.10; it is recorded and P5-7.md lists the level with its warm-up sample count and "
                              "value; a beyond with any other reason still counts, subject to AM3.1 (AM3.2)",
            "jvm_records": "a stopping level whose runner failure is the jvm-records step, at which no service was "
                           "killed or restarted and the load metrics are within the level rule, is not a "
                           "thread-model break: in counted sweeps the side is failed (both sides of the pair run "
                           "again, at most three repetitions per pair, a fourth failure is an Escalate); a "
                           "calibration sweep stopped this way runs again at the same rate, at most "
                           f"{JVM_RECORDS_REPEATS} times, a fourth is an Escalate; with a service killed it is a "
                           "memory break (AM3.3)",
            "memory_kill": "a level at which one of the four Java services was killed at or exited on its "
                           "memory limit (check.py killed_at_limit, the test cal.py's classify_attempt applies at the "
                           "100-session step) does not hold, with kind memory and the killed services named, even when the runner's "
                           "level rule passed it; the sweep's held value is the highest level below the first such "
                           "level; levels the runner ran above it are recorded as run after the break and count for "
                           "nothing (AM3.4)",
            "outside_kill": "a level at or below the sweep's stopping level at which a service outside the four "
                            "Java services (postgres, redis, a device) was killed at or exited on its memory limit "
                            "is not a break of the measured system: it is AM2.1's Escalate, in calibration and "
                            "counted sweeps alike (AM3.1, AM3.4)",
        },
        "memory": "the sweep runs at the memory limits the 100-session calibration step found (P5-7 AM2.2: "
                  "calibration.c100_memory_step), the same in both modes: a level that breaks because a service is "
                  "killed at its memory limit is a result (cause memory), never stepped, so both modes break under "
                  "one rule",
        "records": None,   # design_for fills it (P5-7 AM1.6)
    },
    "durations": dict(DURATIONS),
    "fit": {
        "counts": list(FIT_COUNTS),
        "top_rule": "plus the largest sweep level both modes held in every calibration sweep, when it is above 2,500",
        "mode": "idle: sessions connected and held, no commands; gateway memory (memory.current of each gateway "
                "and their sum) and control-api memory at the end of the 60 s hold",
        "limit_rule": "every count of the fit runs at one memory limit and the same heap options: the largest "
                      "limit any count needs, found in calibration on the largest count by 64 MiB steps of both "
                      "gateways (and of control-api when control-api is the service killed), both modes alike, up "
                      f"to {CEILING_MIB} MiB",
        "step": "P5-7 AM4.1: a fit calibration step adds 64 MiB once to the gateways' limit (one limit for both "
                "gateways) when a gateway was killed, and 64 MiB once to control-api's limit when control-api was "
                "killed; none named: the gateways (limit_rule as written; the 100-session step's rule)",
        "count_search": "the largest count first; each count starts at the lab's limits and steps up; a count left "
                        "out at the bound passes to the next smaller count, which starts again at the lab's limits",
        "left_out": "a count that does not hold at the bound in calibration, or at the fit limit in every pair of "
                    "one mode, is left out of that fit and reported with its cause; it is never fitted at another "
                    "limit",
        "statistic": "per mode and pair: least-squares slope (bytes per session) and intercept over the counts, "
                     "with every residual published",
    },
    "throttle": {
        "share": THROTTLE_SHARE,
        "rule": "per gateway and level: the nr_throttled increase over the steady window divided by the number of "
                "CFS periods in the window (period from the verified cgroup cpu.max, else 100 ms recorded as the "
                "default), as P5-6 AM1.6; a breaking level whose gateway exceeds the share (strictly) is reported as "
                "CPU-bound, not as a thread-model limit",
    },
    "calibration": {
        "labels": "p5-7-cal-<phase>-<virtual|platform>-[s<step>-]t<try>[-s<sessions> for a sweep level]; c100 at "
                  "the lab's limits carries no s<step>, c100 at its k-th memory step s<k>",
        "published_under": "calibration/",
        "phases": [
            "p128: 100 sessions, the sweep's rate per session and durations, lab limits with pids_limit 128 (no "
            "override), one attempt per mode: records whether 128 binds the platform mode",
            "c100: 100 sessions with the pids override and the item 1a expectations, from the lab's memory limits "
            "up by c100_memory_step; each mode holds in two consecutive attempts at one limit; records the limits "
            "found and the pool sizes in effect (item 1a thread counts)",
            "csw: the counted sweep's parameters as calibration sweeps at the limits c100 found, virtual then "
            "platform, each mode twice; the rate per session holds when no level of the four sweeps shows the load "
            "generator beyond its limits in a way that counts (sweep.level_reading); a sweep stopped by host "
            "interference or a failed JVM recording read runs again; a service outside the four Java services "
            "killed on the memory limit at a level up to the stop escalates (sweep.level_reading.outside_kill)",
            "fit: idle holds at the largest fit count, both modes, two consecutive holds each at one limit",
        ],
        "consecutive": 2,
        "memory_step": "fit: an attempt that does not hold because a service was killed at or exited on its "
                       "memory limit, or did not become healthy at start-up (P5-6 AM1.4 (a)), raises both gateways' "
                       "limit by 64 MiB (control-api's when control-api is the service) in both modes and repeats "
                       "the phase; an attempt that names a killed service other than the gateways and control-api "
                       "(the dispatcher, postgres, redis, a device) is an Escalate; limits only rise; c100 steps by c100_memory_step (P5-7 AM2.1), and the sweep "
                       "runs at the limits c100 found",
        "c100_memory_step": {
            "basis": "P5-7 AM2.1 (Common to phase 5: the smallest limit both variants pass, found by phase 4's 64 MiB "
                     "steps, both compared at that same limit; the limit found is a result)",
            "start_mib": LAB_MIB + STEP_MIB, "step_mib": STEP_MIB, "cap_mib": CEILING_MIB,
            "services": "an attempt of either mode that does not hold with kind memory raises, by 64 MiB, the "
                        "limit of every service it names as killed (the two gateways together, one limit for "
                        "both; control-api and the dispatcher each their own), or the gateways' when it names "
                        "none; an attempt that names a killed service outside these four (postgres, redis, a "
                        "device) is not a step and is AM1.1's Escalate; the other services keep their limits (control-api and the dispatcher stay at 256 "
                        "MiB unless killed); the limits are equal in both modes and only rise",
            "consecutive": "at each limit both modes run, alternating, until each mode has held two consecutive "
                           "attempts at that limit (P4-5 AM6); the attempts at a lower limit count for nothing at "
                           "a higher one",
            "repeat": "a host-interference attempt runs again at the same limit and moves nothing",
            "escalate": "a break of any other kind (pids, rate, unclassified, an unmet item 1a expectation) at the "
                        "override is AM1.1's Escalate; a limit above 1,024 MiB is Common to phase 5's Escalate (a "
                        "variant cannot run within any limit up to 1 GiB)",
            "heap": "MaxRAMPercentage and every other JVM option stay as they are, so the heap grows with the limit "
                    "equally in both modes; prereg.json's experiment_parameter_values records the limits found and "
                    "each mode's MaxHeapSize (PrintFlagsFinal of the held attempts), equal in both modes",
            "settled": "an escalate row that the design before AM2 wrote for a c100 attempt of kind memory at the "
                       "lab's limits (its reason names that attempt and says it does not hold 100 sessions within "
                       "the lab limits) is settled by AM2 (that break is now a step) and does not stop the "
                       "preregistration; every other escalate row does",
        },
        "escalate": "c100: either mode does not hold 100 sessions with the override for a reason other than memory "
                    "or host interference, or its memory limit would pass 1,024 MiB, or a memory break names a "
                    "killed service outside the four Java services; fit: a memory break names a killed service "
                    "other than the gateways and control-api; p128 or c100: an unmet item 1a "
                    "expectation (the cgroup namespace is "
                    "not private or C is not the formula's); csw: the load generator is beyond its limits (in a "
                    "way that counts, sweep.level_reading) at the fourth halving, a fourth failed JVM recording "
                    "read of one mode at one rate, a service outside the four Java services killed on the memory limit at a "
                    "level up to the stop (sweep.level_reading.outside_kill), or "
                    "both modes exhaust the schedule in every calibration sweep with the load generator beyond its "
                    "limits at the top level (the load generator saturates before either mode breaks); any phase: "
                    "an attempt that does not hold for a reason that is neither memory, rate, host interference nor "
                    "a sweep stop; more than six attempts of one mode in one step",
        "host_interference": "an attempt classified as host interference (java/scripts/lab_signatures.py) does not "
                             "hold; the mode runs again at the same step, and the attempt neither counts nor breaks "
                             "the consecutive run (held, host, held is two consecutive held attempts)",
        "max_attempts_per_mode_step": MAX_ATTEMPTS,
        "jvm_records_repeats": JVM_RECORDS_REPEATS,
        "superseded_sweeps": {
            "basis": "P5-7 AM3.5",
            "segment": "s2",
            "label_prefixes": list(SUPERSEDED_SWEEPS),
            "rule": "window s2's six calibration sweeps ran under the design before AM3; they stay in the ledger, the "
                    "evidence and the denominator and are reported, but do not enter AM1.9 or AM1.10: the "
                    "calibration sweeps start again at the full rate per session (halving 0) in a later segment; "
                    "their labels stay taken, so the next try of a mode and halving is numbered after them",
        },
        "s3_fit": {
            "basis": "P5-7 AM4.2",
            "segment": "s3",
            "labels": list(S3_FIT_LABELS),
            "rule": "window s3's step-0 fit attempt counts at step 0, its memory break read under fit.step as one "
                    "step of both limits (gateways 320, control-api 320 MiB); its fit attempts from step 1 on (these "
                    "labels) were placed by a 64 MiB step per killed gateway, so each counts in the step whose "
                    "gateway and control-api limits are the ones it ran at, when the search reaches that step, as "
                    "that step's first attempts in ledger order, held and break alike (no step is run again where "
                    "s3 already ran it); a limit the search does not reach leaves them out of it; they stay in the "
                    "ledger, the evidence and the denominator and are reported; every other fit row counts in the "
                    "step it records and ran at that step's limits; a new attempt's label takes the first try "
                    "number not used by any ledger row of the same mode, count and step (nor by these labels)",
        },
    },
    "cells": {
        "sweep": {"kind": "java-only", "A": VARIANT_A, "B": VARIANT_B, "label_prefix": "p5-7-sw-"},
        "aa-sweep": {"kind": "java-aa", "A": VARIANT_A, "B": VARIANT_A, "label_prefix": "p5-7-swaa-"},
        "fit-<n>": {"kind": "java-only", "A": VARIANT_A, "B": VARIANT_B, "label_prefix": "p5-7-f<n>-"},
    },
    "window_order": "fit cells in ascending count, then sweep and aa-sweep pair by pair (sweep p0, aa-sweep p0, "
                    "sweep p1, ...)",
    "pairs": PAIRS,
    "pair_order": "pair k runs A first when k is even and B first when k is odd (first = A); a sweep pair is two "
                  "sweeps (one per side) run through the frozen runner's sweep mode with --prereg, --cell and "
                  "--variant, labels <prefix>[t<r>-]p<k>-<a|b>-s<sessions>",
    "statistics": {
        "held": "per sweep: the largest level that held (sessions; a lower bound when the schedule is exhausted), "
                "the level that broke it and its causes, classified in the order memory, pids, CPU-bound, errors "
                "(timeouts, receipt-less failures, errors, loadgen failure), latency",
        "threads": "per service and level: the JFR peak and largest active platform thread count, the thread "
                   "starts; per service and attempt: the item 1a counts per prefix and the total from /proc before "
                   "the measure step",
        "cpu": "gateway CPU seconds per 1,000 acknowledged commands of the steady window (both gateways summed), "
               "per level, and the gateways' throttle share",
        "memory": "per fit count and mode: gateway memory at the end of the hold (sum and each), control-api memory",
    },
    "decision_rule": {
        "held": "per mode the median of the five per-pair held values; noise = the largest |A - B| over the five "
                "pairs of the aa-sweep cell; B median minus A median is a difference only when its magnitude is "
                "strictly greater than the noise",
        "fit": "per mode the median of the five per-pair slopes (and intercepts); noise = the larger of the two "
               "modes' ranges (max - min) of the per-pair values (as P4-5); a difference only when strictly greater",
        "lower_bound": "a mode whose median held value is a lower bound is compared as at least that value; when "
                       "both are lower bounds the comparison is not decided",
        "after_data": "the rule is not changed after seeing the data",
    },
    "conclusion_rule": "keep virtual threads as the default unless the platform mode holds more sessions than the "
                       "virtual mode by a difference (rule above) and its per-session gateway memory slope is not "
                       "larger by a difference; in every other case, a within-noise result included, keep virtual "
                       "threads; the conclusion names the limits of the comparison",
    "thread_comparison": {
        "basis": "P5-7 AM1.13 (one level, its figure, the case without a level); AM1.12 at that level (gaps)",
        "level": "the highest schedule level that every counted sweep of both modes held (the minimum of the "
                 "counted sweeps' held-sessions results), computed by check.py from the counted sweeps; when a "
                 "counted sweep held no level the conclusion makes no thread comparison and says why (P5-7 AM1.13)",
        "figure": "per Java service, each mode's median over its counted sweeps of the thread count under load at "
                  "that level (the design's thread-count source); stated in the conclusion next to the decision, "
                  "never part of the decision rule (P5-7 AM1.13)",
        "gaps": "a service and level without a count (the reading after the measurement failed, P5-15 AM4.1) shows "
                "no number in the table, with the recorded reason; the level is not voided or repeated and its held "
                "result stands; the doc lists every such gap; a gap at the comparison level means that service is "
                "not compared, the conclusion says so, and no other level is used in its place (P5-7 AM1.12, "
                "AM1.13)",
        "fixed": "this rule is part of design.json, written before calibration, and prereg.json copies it unchanged "
                 "(P5-7 AM1.13)",
    },
    "limits": [
        "the platform mode keeps Ctx.call I/O workers, the pgjdbc connect executor and Hikari's maintenance threads "
        "virtual (P5-3 AM1, AM2)",
        "only the platform mode carries the store deadline's 10 ms interrupt bridge",
        "C follows the pids override; the platform mode's idle memory includes C prestarted callback threads",
        "the sweep's memory limit is the one the 100-session step found (P5-7 AM2); part of the platform mode's "
        "memory at the pids override is the C grpc-pt- threads P5-3's formula derives from pids.max, so its cost "
        "there is not its cost at the lab's pids_limit 128 (where it cannot hold 100 sessions on pids)",
        "the sweep carries JFR on all four services in both modes (its own cost is on both sides)",
        "a sweep's held value is the whole lab's at these limits, not a gateway's capacity alone: P5-7.md names, for "
        "every sweep, the service that broke it and the limit it broke at (control-api keeps 256 MiB unless the "
        "100-session step stepped it; P5-7 AM3.6)",
        "P5-14's shared request-close poller runs in both modes alike",
        "session setup and teardown churn is not measured; control-api runs the same mode as the gateways",
    ],
    "repeat": {
        "sweep_void": "a sweep with a level in a quiet-window void group (quiet.voided_groups) is void as a whole "
                      "and repeated whole (both sides of the pair); every attempt is kept",
        "sweep_failed": "a sweep whose stopping level failed for a reason other than the thread model (setup "
                        "failure, host interference, runner exit 2, an unmet item 1a expectation, a failed JVM "
                        "recording read under sweep.level_reading.jvm_records) is failed and its pair repeated whole",
        "escalate_rate": "a counted level at or below the sweep's stopping level with the load generator beyond its "
                         "limits in a way that counts (sweep.level_reading) escalates (the load generator saturates)",
        "escalate_outside": "a counted level at or below the sweep's stopping level at which a service outside the "
                            "four Java services was killed on the memory limit escalates "
                            "(sweep.level_reading.outside_kill)",
        "fit_failed": "a fit run with runner exit not 0, instrument failure, a service event or restart, or an "
                      "unmet item 1a expectation fails; its pair is repeated (P5-6 AM1.5 for outcomes inside a run)",
        "label": "<cell prefix>t<r>-p<k>-<a|b> (fit) and <cell prefix>t<r>-p<k>-<a|b>-s<n> (sweep), r = 2, 3, 4",
        "max_repeats_per_pair": 3,
        "escalate": "a fourth failure or void of one pair",
    },
    "shared_code": {"files": {"common.py": "P5-6's check.py (the shared counted-run bookkeeping)"},
                    "rule": "copied into this evidence directory at staging, never loaded by path from P5-6's "
                            "evidence directory; its SHA-256 is written in prereg.json's shared_code next to "
                            "design_sha256 (as P5-8 AM1.9)"},
    "host": {"marker": "the host-marker rules (a) to (d) of Common to phase 5",
             "quiet_window": "java/perf/quietwatch with prefix p5-7- for every segment, the manifest exported",
             "summaries": "window/hostyield-<segment>.jsonl and window/quiet-<segment>.jsonl (neutral summaries)"},
}


# --- repository ---------------------------------------------------------------------------------------------------

# P5-7 AM1.6: where the sweep's thread counts come from, fixed in the design before calibration from the merged
# tree. "after": a /proc reading of item 1a taken while the level's sessions are still held (the count under load),
# and the sweep cells carry no JFR. "jfr": the tree has no such reading, so the sweep cells record JFR on the four
# services and the counts come from jdk.JavaThreadStatistics and jdk.ThreadStart. P5-15's reading after the
# measurement (AM4.1, run.json jvm_checks_after) is taken once the measure step has returned, when the load generator
# has closed its sessions (P5-15.md, Instrument limits: a thread count that rises and falls within the measurement
# is seen in neither reading), so it is not a count under load: on that tree the source is "jfr", and the reading
# after the measurement is kept as a record of the count after the load.
THREAD_SOURCES = {
    "after": "item 1a's /proc reading after the measurement of every sweep level (run.json "
             "jvm_checks_after.services.<service>: threads_total and the per-prefix counts, P5-15 AM4.1), the count "
             "under load; the reading before the measurement (jvm_checks) stays the item 1a check. The sweep cells "
             "carry no JFR. A level whose reading after the measurement is missing or has an error is reported "
             "with that error and no count; it is not a failed level (the reading is a record, never fatal) and "
             "it is not repeated; the doc lists every such gap (P5-7 AM1.12)",
    "jfr": "JFR with P5-1's default settings file on all four Java services, equal in both modes, for the thread "
           "counts under load (jdk.JavaThreadStatistics peak and largest active count, jdk.ThreadStart), because "
           "the tree has no /proc reading while the sessions are held: item 1a's reading after the measurement "
           "(run.json jvm_checks_after, P5-15 AM4.1) is taken once the measure step has returned, after the load "
           "generator has closed its sessions, and is reported as the count after the load. A level whose JFR "
           "thread statistics are missing for a service is reported with that reason and no count; it is not a "
           "failed level and it is not repeated; the doc lists every such gap (P5-7 AM1.12 applied to this "
           "source)",
}

# The text P5-15's perfkit gives its reading after the measurement: taken after the measure step returns, so the
# load generator has closed its sessions (see THREAD_SOURCES).
AFTER_LOAD_MARK = "after the measure step returns"


def design_for(source):
    """The design with the thread-count source of P5-7 AM1.6 ("after" or "jfr") filled in."""
    if source not in THREAD_SOURCES:
        raise ValueError(f"unknown thread-count source {source!r}")
    design = copy.deepcopy(_DESIGN_BASE)
    design["sweep"]["thread_counts"] = {"source": source, "rule": THREAD_SOURCES[source],
                                        "fixed": "from the merged tree, before calibration (P5-7 AM1.6)"}
    if source == "after":
        design["sweep"]["records"] = None
        design["statistics"]["threads"] = (
            "per service and level: the /proc thread count (total and per prefix) read while the level's sessions "
            "are held; per service and attempt: the item 1a counts per prefix and the total from /proc before the "
            "measure step")
        design["jvm_checks"]["never"] = ("no JVM and no jcmd is started inside any container; thread counts come "
                                         "from the host's /proc (item 1a)")
        design["limits"] = [("the sweep records nothing; thread counts come from the host's /proc"
                             if item.startswith("the sweep carries JFR") else item) for item in design["limits"]]
    else:
        design["sweep"]["records"] = dict(SWEEP_RECORDS, services=list(GROUP_SERVICES),
                                          note="the fit cells record nothing (their subject is memory)")
    return design


DESIGN = design_for("jfr")   # the merged P5-15 reads after the load; design_for(thread_source(root)) decides


def thread_source(root):
    """"after" when the tree's perfkit records item 1a again while the sessions are held, else "jfr". P5-15's
    reading after the measurement (record_jvm_checks_after, AM4.1) says it is taken after the measure step returns
    (AFTER_LOAD_MARK): the load generator has closed its sessions by then, so that tree gives "jfr"."""
    text = (pathlib.Path(root) / "java" / "perf" / "perfkit.py").read_text(encoding="utf-8")
    has_after = "def record_jvm_checks_after" in text and '"jvm_checks_after"' in text
    return "after" if has_after and AFTER_LOAD_MARK not in text else "jfr"


def sweep_recording(design, root):
    """The sweep cells' recording options under the design's thread-count source (None for "after")."""
    return recording_options(root) if design["sweep"]["thread_counts"]["source"] == "jfr" else None


def find_root(start=None):
    here = pathlib.Path(start or os.environ.get("P57_ROOT") or pathlib.Path.cwd()).resolve()
    for candidate in [here, *here.parents]:
        if (candidate / "java" / "perf" / "perfkit.py").is_file():
            return candidate
    raise SystemExit("run from inside the repository (or give --root)")


def _load(root, name, rel):
    path = pathlib.Path(root) / rel
    if str(path.parent) not in sys.path:
        # labkit imports its sibling harness module, as the tools do when run from java/scripts.
        sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def recording_options(root):
    """The sweep cells' recording tokens (jvmrec.options_for, JFR only, P5-1's default settings file)."""
    jvmrec = _load(root, "p57_jvmrec", "java/perf/jvmrec.py")
    tokens = jvmrec.options_for(SWEEP_RECORDS["kinds"], settings=pathlib.Path(root) / SWEEP_RECORDS["settings"],
                                jfr_maxsize_mib=SWEEP_RECORDS["jfr_maxsize_mib"])
    return " ".join(tokens)


def mode_value(mode, recording=None):
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    return MODES[mode] if not recording else f"{MODES[mode]} {recording}"


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def read_jsonl(path):
    text = pathlib.Path(path).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def level_rate(sessions, rate_per_session):
    return round(sessions * rate_per_session, 9)


# --- calibration results ------------------------------------------------------------------------------------------

def decided(rows, kind):
    found = [r for r in rows if r.get("kind") == kind]
    if len(found) != 1:
        raise ValueError(f"expected one {kind} row in the calibration ledger, found {len(found)}")
    return found[0]


def fit_counts(top, base=None):
    counts = list(FIT_COUNTS if base is None else base)
    if isinstance(top, int) and top > max(counts):
        counts.append(top)
    return counts


def lab_limits():
    return {key: LAB_MIB for key in LIMIT_KEYS}


def row_limits(row):
    """The memory limits a ledger row records; a key the row lacks is the lab's (rows before P5-7 AM2 carry no
    dispatcher key)."""
    return {key: int(row.get(key, LAB_MIB)) for key in LIMIT_KEYS}


VARIANTS = (VARIANT_A, VARIANT_B)


def two_held(tries):
    """Two consecutive held attempts (host interference neither counts nor breaks the run)."""
    good = [r for r in tries if r.get("kind") != "host"]
    return len(good) >= 2 and bool(good[-1]["held"]) and bool(good[-2]["held"])


def c100_label(mode, step, attempt):
    return f"p5-7-cal-c100-{mode}-{'' if step == 0 else f's{step}-'}t{attempt}"


def outside_services(killed):
    """The services named as killed that are not one of the four Java services (postgres, redis, a device)."""
    return sorted(s for s in killed or [] if s not in SERVICE_LIMIT_KEY)


def c100_step_up(limits, killed):
    """P5-7 AM2.1: every service named as killed steps by 64 MiB (both gateways together); none named: the gateways.
    None when it names a service outside the four Java services (not a step: the caller escalates)."""
    if outside_services(killed):
        return None
    keys = {SERVICE_LIMIT_KEY[s] for s in killed or []} or {"gateway_mem_limit_mib"}
    new = dict(limits)
    for key in keys:
        new[key] += STEP_MIB
    return new


def c100_outcome(tries, cap=MAX_ATTEMPTS):
    """P5-7 AM1.1 with AM2.1: the 100-session step from its attempt rows in ledger order (row "step" absent = 0, the
    lab's limits). Returns {"action": "run", "mode", "attempt", "step", "limits"}, {"action": "held", "step",
    "limits", "held": {mode: [two rows]}} or {"action": "escalate", "reason"}."""
    step, limits = 0, lab_limits()
    while True:
        at = [r for r in tries if int(r.get("step", 0)) == step]
        for row in at:
            if row_limits(row) != limits:
                return {"action": "escalate", "reason": f"{row.get('label')}: ran at {row_limits(row)}, not at step "
                                                        f"{step}'s {limits}"}
        failed = [r for r in at if not r["held"] and r.get("kind") != "host"]
        if failed:
            first = failed[0]
            if first.get("kind") != "memory":
                return {"action": "escalate", "reason": f"{first['label']}: the {first['mode']} mode does not hold "
                                                        f"100 sessions at the pids override ({first.get('kind')}: "
                                                        f"{first.get('cause')})"}
            new = c100_step_up(limits, first.get("killed"))
            if new is None:
                return {"action": "escalate", "reason": f"{first['label']}: the {first['mode']} mode lost "
                                                        f"{', '.join(outside_services(first.get('killed')))} on the "
                                                        "memory limit, a service outside the four Java services "
                                                        "(not a memory step)"}
            if max(new.values()) > CEILING_MIB:
                return {"action": "escalate", "reason": f"{first['label']}: the {first['mode']} mode does not hold "
                                                        f"100 sessions within any limit up to {CEILING_MIB} MiB "
                                                        f"(next {new})"}
            step, limits = step + 1, new
            continue
        later = [r for r in tries if int(r.get("step", 0)) > step]
        if later:
            return {"action": "escalate", "reason": f"{later[0].get('label')}: step {later[0].get('step')} without a "
                                                    f"memory break at step {step}"}
        counts = {m: len([r for r in at if r["mode"] == m]) for m in VARIANTS}
        for mode in VARIANTS:
            if counts[mode] > cap:
                return {"action": "escalate", "reason": f"c100 step {step}: {mode} ran {counts[mode]} times"}
        pending = [m for m in VARIANTS if not two_held([r for r in at if r["mode"] == m])]
        if pending:
            mode = min(pending, key=lambda m: (counts[m], VARIANTS.index(m)))
            return {"action": "run", "mode": mode, "attempt": counts[mode] + 1, "step": step, "limits": dict(limits)}
        return {"action": "held", "step": step, "limits": dict(limits),
                "held": {m: [r for r in at if r["mode"] == m][-2:] for m in VARIANTS}}


SUPERSEDED_ESCALATE_TEXT = "does not hold 100 sessions within the lab limits"


def settled_escalation(row, rows):
    """P5-7 AM2.4: an escalate row the design before AM2 wrote for a c100 attempt of kind memory (AM2 makes that
    break a step): its reason names a c100 attempt at the lab's limits (step 0) of kind memory, with the design
    before AM2's text. An escalate row the amended rules write (the 1,024 MiB cap, a service outside the four Java
    services) is not settled."""
    reason = str(row.get("reason") or "")
    label = reason.split(":", 1)[0]
    return SUPERSEDED_ESCALATE_TEXT in reason and any(
        r.get("phase") == "c100" and r.get("label") == label and r.get("kind") == "memory"
        and int(r.get("step", 0)) == 0 for r in rows)


def c100_recomputed(rows):
    """(c100-held row, its recomputation from the attempt rows before it) or raise ValueError."""
    index = [i for i, r in enumerate(rows) if r.get("kind") == "c100-held"]
    if len(index) != 1:
        raise ValueError(f"expected one c100-held row in the calibration ledger, found {len(index)}")
    held = rows[index[0]]
    replay = c100_outcome([r for r in rows[:index[0]] if r.get("phase") == "c100" and r.get("kind") != "decision"])
    if replay["action"] != "held":
        raise ValueError(f"c100-held: the attempts before it give {replay['action']} "
                         f"({replay.get('reason') or replay.get('mode')})")
    want_labels = [r["label"] for m in VARIANTS for r in replay["held"][m]]
    if row_limits(held) != replay["limits"] or int(held.get("step", 0)) != replay["step"] \
            or list(held.get("labels") or []) != want_labels:
        raise ValueError(f"c100-held records {row_limits(held)} step {held.get('step', 0)} {held.get('labels')}, the "
                         f"attempts give {replay['limits']} step {replay['step']} {want_labels}")
    return held, replay


def fit_label(mode, count, step, attempt):
    return f"p5-7-cal-fit-{mode}-n{count}-s{step}-t{attempt}"


def fit_try(tries, mode, count, step):
    """P5-7 AM4.2: the first try number that no fit ledger row of this mode, count and step has used (its try or its
    label) and that none of s3's five fit labels takes. `tries` is every fit attempt row."""
    taken = {r.get("label") for r in tries} | set(S3_FIT_LABELS)
    used = {int(r["try"]) for r in tries if r.get("try") is not None and r.get("mode") == mode
            and r.get("count") == count and int(r.get("step", 0)) == step}
    n = 1
    while n in used or fit_label(mode, count, step, n) in taken:
        n += 1
    return n


def fit_limits_of(row):
    return {"gateway_mem_limit_mib": int(row["gateway_mem_limit_mib"]),
            "control_api_mem_limit_mib": int(row["control_api_mem_limit_mib"])}


def fit_step_up(limits, killed):
    """P5-7 AM4.1 (design fit.limit_rule): one 64 MiB step of both gateways together (one limit for the two) when a
    gateway was killed, and of control-api when it was killed; each limit steps once however many of its services
    were killed (as c100_step_up); none named: the gateways."""
    keys = {"control_api_mem_limit_mib" if service == "control-api" else "gateway_mem_limit_mib"
            for service in killed or []} or {"gateway_mem_limit_mib"}
    new = dict(limits)
    for key in keys:
        new[key] += STEP_MIB
    return new


def fit_at_step(rows, step, limits):
    """P5-7 AM4.2: the fit rows of one count that count in the search's step `step` (at `limits`), in ledger order:
    one of window s3's five fit attempts when it ran at these gateway and control-api limits (the step number in its
    label is not its step here), every other row when it records this step."""
    return [r for r in rows
            if (fit_limits_of(r) == limits if r.get("label") in S3_FIT_LABELS else int(r.get("step", 0)) == step)]


def fit_outcome(tries, top, cap=MAX_ATTEMPTS, base=None):
    """design fit (limit_rule, count_search) with P5-7 AM4: the fit calibration from its attempt rows in ledger order.
    Each count, largest first, walks its steps from the lab's limits; a memory break steps each limit it names once by
    64 MiB (AM4.1), so every step's limits follow from the breaks before it, and a row at a step must have run at
    them (AM4.3); window s3's five fit attempts count where their limits fall (AM4.2, fit_at_step). Returns
    {"action": "run", "mode", "count", "step", "attempt", "limits"}, {"action": "held", "count", "limits", "labels",
    "left_out"} or {"action": "escalate", "reason"}."""
    lab = {"gateway_mem_limit_mib": LAB_MIB, "control_api_mem_limit_mib": LAB_MIB}
    left_out = {}
    for count in sorted(fit_counts(top, base), reverse=True):
        # each count finds its own smallest holding limit from the lab's (a larger count left out at the bound says
        # nothing about a smaller count's need)
        mine = [r for r in tries if r["count"] == count]
        step, limits = 0, dict(lab)
        while True:
            at = fit_at_step(mine, step, limits)
            for row in at:
                if fit_limits_of(row) != limits:
                    return {"action": "escalate", "reason": f"{row['label']}: ran at {fit_limits_of(row)}, not at "
                                                            f"step {step}'s {limits}"}
            failed = [r for r in at if not r["held"] and r["kind"] != "host"]
            if failed:
                first = failed[0]
                after = at[at.index(first) + 1:]
                if after:
                    return {"action": "escalate", "reason": f"{after[0]['label']}: ran at step {step} after its "
                                                            f"break ({first['label']})"}
                if first["kind"] != "memory":
                    return {"action": "escalate", "reason": f"{first['label']}: {first['kind']}: "
                                                            f"{first.get('cause')}"}
                other = sorted(set(first.get("killed") or []) - set(FIT_STEPPED))
                if other:
                    # design fit.limit_rule: the fit steps the gateways and control-api only; another service killed on
                    # its memory limit is not a step
                    return {"action": "escalate", "reason": f"{first['label']}: {', '.join(other)} killed on the "
                                                            "memory limit (the fit steps only the gateways and "
                                                            "control-api)"}
                new = fit_step_up(limits, first.get("killed"))
                if max(new.values()) > CEILING_MIB:
                    left_out[count] = f"does not hold at {CEILING_MIB} MiB ({first['label']})"
                    break
                step, limits = step + 1, new
                continue
            later = [r for r in mine if r.get("label") not in S3_FIT_LABELS and int(r.get("step", 0)) > step]
            if later:
                return {"action": "escalate", "reason": f"{later[0]['label']}: step {later[0].get('step')} without a "
                                                        f"memory break at step {step}"}
            for mode in VARIANTS:
                if len([r for r in at if r["mode"] == mode]) > cap:
                    return {"action": "escalate", "reason": f"fit n{count} s{step}: {mode} ran too often"}
            pending = [m for m in VARIANTS if not two_held([r for r in at if r["mode"] == m])]
            if pending:
                counts_m = {m: len([r for r in at if r["mode"] == m]) for m in VARIANTS}
                mode = min(pending, key=lambda m: (counts_m[m], VARIANTS.index(m)))
                return {"action": "run", "mode": mode, "count": count, "step": step,
                        "attempt": fit_try(tries, mode, count, step), "limits": dict(limits)}
            # the two consecutive holds per mode (host interference neither counts nor breaks them, two_held)
            return {"action": "held", "count": count, "limits": dict(limits),
                    "labels": [r["label"] for m in VARIANTS
                               for r in [x for x in at if x["mode"] == m and x["kind"] != "host"][-2:]],
                    "left_out": {str(k): v for k, v in left_out.items()}}
    return {"action": "escalate", "reason": "no fit count holds at the bound"}


def fit_recomputed(rows, base=None):
    """(fit-held row, its recomputation from the fit attempt rows before it) or raise ValueError (P5-7 AM4.3: the
    fit decision behind prereg.json's limits, with window s3's fit attempts placed by their limits, AM4.2). `base`:
    the design's fit counts (default FIT_COUNTS)."""
    index = [i for i, r in enumerate(rows) if r.get("kind") == "fit-held"]
    if len(index) != 1:
        raise ValueError(f"expected one fit-held row in the calibration ledger, found {len(index)}")
    held = rows[index[0]]
    before = rows[:index[0]]
    csw = [r for r in before if r.get("kind") == "csw-held"]
    if len(csw) != 1:
        raise ValueError(f"fit-held: expected one csw-held row before it, found {len(csw)}")
    replay = fit_outcome([r for r in before if r.get("phase") == "fit" and r.get("kind") != "decision"],
                         csw[0].get("top"), base=base)
    if replay["action"] != "held":
        what = replay.get("reason") or fit_label(replay["mode"], replay["count"], replay["step"], replay["attempt"])
        raise ValueError(f"fit-held: the fit attempts before it give {replay['action']} ({what})")
    got = (held.get("count_held"), fit_limits_of(held), list(held.get("labels") or []),
           dict(held.get("left_out") or {}))
    want = (replay["count"], replay["limits"], replay["labels"], replay["left_out"])
    if got != want:
        raise ValueError(f"fit-held records count {got[0]} at {got[1]} {got[2]} left out {got[3]}, the fit attempts "
                         f"give count {want[0]} at {want[1]} {want[2]} left out {want[3]}")
    return held, replay


FLAG_LINE = re.compile(r"\s*\S+\s+(\w+)\s+:?=\s+(\S+)")


def read_heaps(directory):
    """{service: MaxHeapSize} from an attempt's flags-generated-<service>.txt (PrintFlagsFinal), {} when absent."""
    out = {}
    for service in GROUP_SERVICES:
        path = pathlib.Path(directory) / f"flags-generated-{service}.txt"
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            m = FLAG_LINE.match(line)
            if m and m.group(1) == "MaxHeapSize":
                out[service] = int(m.group(2))
    return out


def mode_of_label(label):
    found = [m for m in VARIANTS if f"-{m}-" in label]
    if len(found) != 1:
        raise ValueError(f"{label}: no mode in the label")
    return found[0]


def heap_values(labels, heaps, what):
    """{service: MaxHeapSize} of the attempts `labels`, equal in every attempt and in both modes (P5-7 AM2.1)."""
    seen = {}
    for label in labels:
        got = heaps.get(label) or {}
        if sorted(got) != sorted(GROUP_SERVICES):
            raise ValueError(f"{what}: {label} has no MaxHeapSize for "
                             f"{', '.join(s for s in GROUP_SERVICES if s not in got)}")
        seen.setdefault(mode_of_label(label), []).append(json.dumps(got, sort_keys=True))
    values = {v for vs in seen.values() for v in vs}
    if len(values) != 1:
        raise ValueError(f"{what}: MaxHeapSize differs between the attempts or the modes: {sorted(values)}")
    return json.loads(values.pop())


def service_limits(limits):
    return {service: limits[key] for service, key in sorted(SERVICE_LIMIT_KEY.items())}


# --- prereg -------------------------------------------------------------------------------------------------------

def sweep_parameters(rate_per_session):
    """A sweep cell's parameters: exactly what the runner's sweep records for each level (AttemptSpec's
    prereg_parameters) and compares with the cell. No pairs or first: the sweep pairs are driven one side at a time
    in window_order, not by the runner's pair schedule, so a run never records them (design pairs gives the count)."""
    d = DURATIONS
    return {"mode": "open", "warmup_seconds": d["warmup_seconds"], "steady_seconds": d["steady_seconds"],
            "timeout_ms": d["timeout_ms"], "pre_idle_seconds": d["pre_idle_seconds"],
            "sweep_schedule": list(SCHEDULE), "sweep_threshold_us": THRESHOLD_US, "sweep_metric": METRIC,
            "sweep_rate_per_session": rate_per_session}


def fit_parameters(sessions):
    d = DURATIONS
    return {"mode": "idle", "sessions": sessions, "duration_seconds": d["hold_seconds"],
            "pre_idle_seconds": d["pre_idle_seconds"], "pairs": PAIRS, "first": "A"}


def cell_overrides(kind, limits_mib, recording):
    first = VARIANT_A
    overrides = {"java_opts_append": {s: mode_value(first, recording) for s in GROUP_SERVICES},
                 "pids_limit": PIDS_LIMIT, "thread_prefixes": list(THREAD_PREFIXES),
                 "expect": expectations(PIDS_LIMIT, kind)}
    if limits_mib["gateway_mem_limit_mib"] != LAB_MIB:
        overrides["gateway_mem_limit_mib"] = limits_mib["gateway_mem_limit_mib"]
    if limits_mib["control_api_mem_limit_mib"] != LAB_MIB:
        overrides["control_api_mem_limit_mib"] = limits_mib["control_api_mem_limit_mib"]
    if limits_mib.get("dispatcher_mem_limit_mib", LAB_MIB) != LAB_MIB:
        overrides["dispatcher_mem_limit_mib"] = limits_mib["dispatcher_mem_limit_mib"]
    return overrides


def stack_limit_problems(stack, limits, what):
    """The held attempts' verified stack against the limits they were run at (P5-7 AM2.2)."""
    out = []
    for service, want in service_limits(limits).items():
        got = (stack[0].get(service) or {}).get("memory")
        if got != want * 2**20:
            out.append(f"{what}: {service} ran with memory {got}, not {want} MiB")
    return out


def stack_of(run):
    """(limits, cpusets) of a calibration attempt, as P5-6's make-prereg reads them."""
    if run.get("limits") and run.get("cpusets"):
        return run["limits"], run["cpusets"]
    limits = {}
    for service, entry in sorted((run.get("verified_stack") or {}).items()):
        host = entry["HostConfig"]
        limits[service] = {"cpuset": host.get("CpusetCpus") or "", "nano_cpus": int(host.get("NanoCpus") or 0),
                           "memory": int(host.get("Memory") or 0), "pids_limit": int(host.get("PidsLimit") or 0)}
    if not limits:
        raise ValueError(f"{run.get('label')}: no verified stack")
    return limits, {service: row["cpuset"] for service, row in limits.items()}


def cell_stack(runs, labels, what):
    stacks = {json.dumps(stack_of(runs[label]), sort_keys=True) for label in labels}
    if len(stacks) != 1:
        raise ValueError(f"{what}: the held attempts recorded different limits or cpusets")
    return json.loads(stacks.pop())


def image_problems(runs, *, fingerprint, image_ids, images_sha256, what="calibration attempt"):
    """Common to phase 5 (a run whose image ids differ from the ones its group recorded is void) for calibration
    attempts, whose decisions can span segments (P5-7 AM4.2): every attempt in `runs` ({label: run.json}) records
    the preregistration's tree fingerprint and images.json SHA-256, its variant images (`images_ids`, {tag: id})
    are the ones images.json gives (`image_ids`, {tag: id}), and all of them ran on one set of service images
    (`image_ids` of the run, the third-party images included). Returns [(invariant, text)]: I6 for the
    fingerprint, I1 for the images."""
    out, sets = [], {}
    for label in sorted(runs):
        run = runs[label]
        if run.get("fingerprint") != fingerprint:
            out.append(("I6", f"{what} {label} fingerprint {str(run.get('fingerprint'))[:12]} is not the "
                              f"preregistration's {str(fingerprint)[:12]}"))
        if run.get("images_sha256") != images_sha256:
            out.append(("I1", f"{what} {label} images.json SHA-256 {str(run.get('images_sha256'))[:12]} is not "
                              f"the preregistration's {str(images_sha256)[:12]}"))
        named = run.get("images_ids")
        wrong = sorted(tag for tag, value in named.items() if image_ids.get(tag) != value) \
            if isinstance(named, dict) else ["(none recorded)"]
        if wrong:
            out.append(("I1", f"{what} {label} variant images {', '.join(wrong)} are not the preregistration's"))
        sets.setdefault(json.dumps(run.get("image_ids"), sort_keys=True), []).append(label)
    if len(sets) > 1:
        groups = "; ".join(f"{len(v)} from {v[0]}" for v in sorted(sets.values()))
        out.append(("I1", f"the {what}s ran on {len(sets)} different sets of service images ({groups})"))
    return out


def build_prereg(*, design, design_sha256, rows, images_rows, images_rel, images_sha256, fingerprint, git_sha,
                 git_status_outside_docs, runs, recording, created_utc, shared_code=None, heaps=None):
    """prereg.json as a dict from the calibration ledger rows (cal.py), the calibration attempts' run.json and their
    MaxHeapSize (`heaps`: {label: {service: bytes}}, from PrintFlagsFinal)."""
    shared = dict(shared_code or {})
    missing = sorted(set(design["shared_code"]["files"]) - set(shared))
    if missing or any(not re.fullmatch(r"[0-9a-f]{64}", str(v)) for v in shared.values()):
        raise ValueError(f"shared code: no SHA-256 for {', '.join(missing) or 'a file'}")
    if any(r.get("kind") == "escalate" and not settled_escalation(r, rows) for r in rows):
        raise ValueError("calibration escalated: no preregistration")
    p128 = decided(rows, "p128-decision")
    c100, _replay = c100_recomputed(rows)
    csw = decided(rows, "csw-held")
    fit = decided(rows, "fit-held")
    if c100["pids_limit"] != PIDS_LIMIT or fit["pids_limit"] != PIDS_LIMIT:
        raise ValueError("calibration ran another pids_limit than the design's")
    pools = c100.get("pools") or {}
    if pools.get("grpc-pt-", {}).get("platform") != C_AT_OVERRIDE:
        raise ValueError(f"c100: the platform gateways started {pools.get('grpc-pt-')} grpc-pt- threads, "
                         f"not C = {C_AT_OVERRIDE}")
    rate_per_session = csw["rate_per_session"]
    sweep_limits = row_limits(c100)
    for row in rows:
        if row.get("phase") == "csw" and row_limits(row) != sweep_limits:
            raise ValueError(f"{row.get('label_prefix')}: the calibration sweep ran at {row_limits(row)}, not at "
                             f"the limits c100 found {sweep_limits}")
    # P5-7 AM4.3: the fit decision behind the fit cells' limits, recomputed (s3's fit attempts placed by limits)
    fit_recomputed(rows)
    # every attempt behind a decision ran on this tree and on the images prereg.json records
    bad = image_problems(runs, fingerprint=fingerprint, image_ids={row["tag"]: row["image_id"] for row in images_rows},
                         images_sha256=images_sha256)
    if bad:
        raise ValueError("; ".join(f"{code}: {text}" for code, text in bad))
    sweep_stack = cell_stack(runs, csw["stack_labels"], "csw")
    fit_limits = {k: fit[k] for k in ("gateway_mem_limit_mib", "control_api_mem_limit_mib")}
    fit_stack = cell_stack(runs, fit["labels"], "fit")
    bad = (stack_limit_problems(sweep_stack, sweep_limits, "csw")
           + stack_limit_problems(fit_stack, dict(lab_limits(), **fit_limits), "fit"))
    if bad:
        raise ValueError("; ".join(bad))
    heaps = heaps or {}
    parameter_values = {
        "basis": "P5-7 AM2.1: the limits found are results and experiment parameters; MaxRAMPercentage and every "
                 "other JVM option are unchanged, so MaxHeapSize follows the limit, equal in both modes (not in "
                 "experiment_parameters: the runner compares the two PrintFlagsFinal runs of one service under the "
                 "same limit, where the heap does not change)",
        "sweep": {"memory_limits_mib": service_limits(sweep_limits), "step": int(c100.get("step", 0)),
                  "found_by": "calibration c100 (design calibration.c100_memory_step)",
                  "max_heap_bytes": heap_values(c100["labels"], heaps, "c100"), "labels": list(c100["labels"])},
        "fit": {"memory_limits_mib": service_limits(dict(lab_limits(), **fit_limits)),
                "found_by": "calibration fit (design fit.limit_rule)",
                "max_heap_bytes": heap_values(fit["labels"], heaps, "fit"), "labels": list(fit["labels"])},
    }
    left_out = {str(k) for k in (fit.get("left_out") or {})}
    counts = [n for n in fit_counts(csw.get("top")) if str(n) not in left_out]
    if len(counts) < 2:
        raise ValueError("fewer than two fit counts fit the limit")
    source = ((design.get("sweep") or {}).get("thread_counts") or {}).get("source")
    if source not in THREAD_SOURCES:
        raise ValueError("the design names no thread-count source (P5-7 AM1.6)")
    if (source == "after") == bool(recording):
        raise ValueError(f"thread-count source {source}: the sweep cells "
                         f"{'carry no recording' if source == 'after' else 'must carry the JFR recording'}")
    cells = {}
    for name, kind, b in (("sweep", "java-only", VARIANT_B), ("aa-sweep", "java-aa", VARIANT_A)):
        cells[name] = {
            "kind": kind, "variant_key": GROUP_KEY,
            "variants": {"A": mode_value(VARIANT_A, recording), "B": mode_value(b, recording)},
            "overrides": cell_overrides(kind, sweep_limits, recording),
            "parameters": sweep_parameters(rate_per_session),
            "limits": copy.deepcopy(sweep_stack[0]), "cpusets": copy.deepcopy(sweep_stack[1]),
        }
    for n in counts:
        cells[f"fit-{n}"] = {
            "kind": "java-only", "variant_key": GROUP_KEY,
            "variants": {"A": mode_value(VARIANT_A), "B": mode_value(VARIANT_B)},
            "overrides": cell_overrides("java-only", fit_limits, None),
            "parameters": fit_parameters(n),
            "limits": copy.deepcopy(fit_stack[0]), "cpusets": copy.deepcopy(fit_stack[1]),
        }
    order = [f"fit-{n}" for n in counts]
    for k in range(PAIRS):
        order += [f"sweep:p{k}", f"aa-sweep:p{k}"]
    return {
        "package": PACKAGE, "schema": "p5-7-prereg-1",
        "description": "P5-7 preregistration: -Dfleetrelay.threads=virtual against =platform on all four Java "
                       "services, the same pids_limit override in both modes, memory per session (idle fit) and "
                       "sessions held before the ack p99 crosses the threshold (open-loop sweep), Java only. Written "
                       "after calibration and before the first counted run; never edited afterwards.",
        "created_utc": created_utc,
        "design": design, "design_sha256": design_sha256,
        "shared_code": {name: {"sha256": shared[name], "source": design["shared_code"]["files"][name]}
                        for name in sorted(shared)},
        "kind": "java-only", "device_side": "go",
        "fingerprint": fingerprint, "git_sha": git_sha, "git_status_outside_docs": git_status_outside_docs,
        "image_ids": {row["tag"]: row["image_id"] for row in images_rows}, "images": images_rel,
        "images_sha256": images_sha256,
        "experiment_parameters": [],
        "experiment_parameter_values": parameter_values,
        "cpuset_plan": "lab", "cpusets": copy.deepcopy(sweep_stack[1]), "limits": copy.deepcopy(sweep_stack[0]),
        "overrides": {}, "parameters": {},
        "pids": {"limit": PIDS_LIMIT, "c": C_AT_OVERRIDE, "a": A_AT_OVERRIDE, "lab_binds": p128["binds"],
                 "lab_evidence": p128["labels"]},
        "pools_in_effect": pools,
        "sweep": {"schedule": list(SCHEDULE), "rate_per_session": rate_per_session, "threshold_us": THRESHOLD_US,
                  "metric": METRIC, "halvings": csw.get("halvings", 0), "calibration_held": csw.get("held")},
        "fit": {"counts": counts, "left_out": fit.get("left_out", {}), "limits_mib": fit_limits,
                "top": csw.get("top")},
        "throttle_share": THROTTLE_SHARE,
        "recording": {"sweep": recording, "fit": None, "services": list(GROUP_SERVICES)},
        "cells": cells,
        "window_order": order,
        "label_prefixes": {name: ("p5-7-sw-" if name == "sweep" else "p5-7-swaa-" if name == "aa-sweep"
                                  else f"p5-7-f{name.split('-', 1)[1]}-") for name in cells},
        "conclusion_rule": design["conclusion_rule"],
        "thread_comparison": dict(design["thread_comparison"]),
        "limits_of_comparison": list(design["limits"]),
    }


def sweep_argv(prereg, prereg_path, cell, pair, side, try_, images):
    """The frozen runner's sweep command for one counted sweep side: --prereg/--cell/--variant, the cell's
    parameters and overrides spelled as options (perfkit compares them with the cell before compose), the label
    prefix <cell prefix>[t<r>-]p<k>-<a|b>-."""
    body = prereg["cells"][cell]
    par, ov = body["parameters"], body["overrides"]
    value = body["variants"][side]
    prefix = sweep_side_prefix(prereg["label_prefixes"][cell], pair, side, try_)
    if am5_active(pathlib.Path(prereg_path).parent) and am5_void_side(prefix):
        raise ValueError(f"{prefix}: the label is taken by a void side of window s4 (P5-7 AM5.4)")
    argv = ["sweep", "--side", "java", "--prereg", str(prereg_path), "--cell", cell, "--variant", side,
            "--label-prefix", prefix, "--schedule", ",".join(str(n) for n in par["sweep_schedule"]),
            "--threshold-us", str(par["sweep_threshold_us"]), "--metric", par["sweep_metric"],
            "--rate-per-session", repr(par["sweep_rate_per_session"]), "--warmup", str(par["warmup_seconds"]),
            "--steady", str(par["steady_seconds"]), "--timeout-ms", str(par["timeout_ms"]),
            "--pre-idle-seconds", str(par["pre_idle_seconds"])]
    for service in GROUP_SERVICES:
        argv += ["--java-opts", f"{service}={value}"]
    argv += ["--pids-limit", str(ov["pids_limit"])]
    for prefix_name in ov["thread_prefixes"]:
        argv += ["--thread-prefix", prefix_name]
    for key, want in sorted(ov["expect"].items()):
        argv += ["--expect", f"{key}={json.dumps(want, separators=(',', ':')) if not isinstance(want, str) else want}"]
    found = ((prereg.get("experiment_parameter_values") or {}).get("sweep") or {}).get("memory_limits_mib")
    if not found or {s: ov.get(SERVICE_LIMIT_KEY[s], LAB_MIB) for s in found} != found:
        raise ValueError(f"cell {cell}: its memory limits are not the limits calibration found ({found})")
    for key, flag in (("gateway_mem_limit_mib", "--gateway-mem-limit-mib"),
                      ("control_api_mem_limit_mib", "--control-api-mem-limit-mib"),
                      ("dispatcher_mem_limit_mib", "--dispatcher-mem-limit-mib")):
        if key in ov:
            argv += [flag, str(ov[key])]
    return argv + ["--images", images], prefix


def git_out(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout


def main(argv=None):
    parser = argparse.ArgumentParser(prog="make-prereg.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", default=None)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("design").add_argument("--out", required=True)
    p = sub.add_parser("prereg")
    p.add_argument("--evidence", required=True)
    p.add_argument("--images", required=True)
    p.add_argument("--cal-steps", required=True)
    p.add_argument("--runs", default="build/perf")
    sub.add_parser("show-recording")
    a = sub.add_parser("sweep-argv", help="print one counted sweep side's runner arguments, NUL-separated")
    a.add_argument("--prereg", required=True)
    a.add_argument("--cell", required=True)
    a.add_argument("--pair", type=int, required=True)
    a.add_argument("--side", choices=("A", "B"), required=True)
    a.add_argument("--try", dest="try_", type=int, default=1)
    a.add_argument("--images", required=True)
    t = sub.add_parser("sweep-try", help="print the try number a counted sweep pair starts at (P5-7 AM5.4)")
    t.add_argument("--prereg", required=True)
    t.add_argument("--cell", required=True)
    t.add_argument("--pair", type=int, required=True)
    args = parser.parse_args(argv)
    if args.cmd == "sweep-argv":
        prereg = json.loads(pathlib.Path(args.prereg).read_text(encoding="utf-8"))
        try:
            argv_out, _prefix = sweep_argv(prereg, args.prereg, args.cell, args.pair, args.side, args.try_,
                                           args.images)
        except (KeyError, ValueError) as exc:
            print(f"no sweep arguments: {exc}", file=sys.stderr)
            return 2
        sys.stdout.write("\0".join(argv_out))
        return 0
    if args.cmd == "sweep-try":
        prereg = json.loads(pathlib.Path(args.prereg).read_text(encoding="utf-8"))
        print(first_sweep_try(prereg["label_prefixes"][args.cell], args.pair,
                              am5_active(pathlib.Path(args.prereg).parent)))
        return 0
    root = find_root(args.root)
    if args.cmd == "design":
        out = pathlib.Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        target = out / "design.json"
        if target.exists():
            print(f"{target} exists: it is fixed", file=sys.stderr)
            return 2
        target.write_text(json.dumps(design_for(thread_source(root)), indent=2, sort_keys=True) + "\n",
                          encoding="utf-8")
        print(sha256_bytes(target.read_bytes()))
        return 0
    if args.cmd == "show-recording":
        print(recording_options(root))
        return 0
    evidence = pathlib.Path(args.evidence)
    target = evidence / "prereg.json"
    superseded, refusal = am5_replacement(evidence)
    if refusal:
        print(refusal, file=sys.stderr)
        return 2
    design_bytes = (evidence / "design.json").read_bytes()
    design = json.loads(design_bytes)
    if design != json.loads(json.dumps(design_for(thread_source(root)))):
        print("design.json differs from this script's design for this tree", file=sys.stderr)
        return 2
    shared_code = {}
    for name in DESIGN["shared_code"]["files"]:
        path = evidence / name
        if not path.is_file():
            print(f"{path} is missing: shared code is copied into the evidence directory", file=sys.stderr)
            return 2
        shared_code[name] = sha256_bytes(path.read_bytes())
    images_path = pathlib.Path(args.images).resolve()
    images_bytes = images_path.read_bytes()
    rows = read_jsonl(args.cal_steps)
    runs_dir = pathlib.Path(args.runs)
    runs_dir = runs_dir if runs_dir.is_absolute() else root / runs_dir
    runs = {}
    for row in rows:
        for label in (row.get("labels") or []) + (row.get("stack_labels") or []):
            path = runs_dir / label / "run.json"
            if path.is_file():
                runs[label] = json.loads(path.read_text(encoding="utf-8"))
    heaps = {label: read_heaps(runs_dir / label) for row in rows if row.get("kind") in ("c100-held", "fit-held")
             for label in row.get("labels") or []}
    labkit = _load(root, "p57_labkit", "java/scripts/labkit.py")
    status = [line for line in git_out(root, "status", "--porcelain").splitlines()
              if line[3:].split("/", 1)[0] not in ("docs", "README.md") and line[3:] != "README.md"]
    try:
        doc = build_prereg(
            design=design, design_sha256=sha256_bytes(design_bytes), rows=rows,
            images_rows=json.loads(images_bytes), images_rel=images_path.relative_to(root).as_posix(),
            images_sha256=sha256_bytes(images_bytes), fingerprint=labkit.fingerprint(root),
            git_sha=git_out(root, "rev-parse", "HEAD").strip(), git_status_outside_docs=status, runs=runs,
            recording=sweep_recording(design, root),
            created_utc=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            shared_code=shared_code, heaps=heaps)
    except (KeyError, ValueError) as exc:
        print(f"no preregistration: {exc}", file=sys.stderr)
        return 2
    if superseded is not None:
        problems = am5_prereg_difference(superseded, json.loads(json.dumps(doc)))
        if problems:
            print("no preregistration: it differs from the superseded one beyond P5-7 AM5.2: " + "; ".join(problems),
                  file=sys.stderr)
            return 2
    target.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(sha256_bytes(target.read_bytes()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
