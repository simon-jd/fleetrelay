"""Paths and negative-control helpers for the closed-loop tests.

The repository root is derived from this file's location. Tests do not use
the process working directory.
"""

from contextlib import contextmanager
from pathlib import Path
import sys


def tests_dir():
    return Path(__file__).resolve().parent


def closedloop_dir():
    return tests_dir().parent


def repo_root():
    root = tests_dir().parents[3]
    script = root / 'scripts' / 'verify-docker-lab.py'
    if not script.is_file():
        raise RuntimeError(f'frozen workload script is not at {script}')
    return root


def load_closedloop():
    directory = str(closedloop_dir())
    if directory not in sys.path:
        sys.path.insert(0, directory)
    import closedloop
    return closedloop


def load_run():
    import importlib.util
    from importlib.machinery import SourceFileLoader

    path = closedloop_dir() / 'run'
    loader = SourceFileLoader('closedloop_run', str(path))
    spec = importlib.util.spec_from_loader('closedloop_run', loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def reset_rules(module):
    for name in module.RULES:
        module.RULES[name] = True


@contextmanager
def patched(module, name, value):
    original = getattr(module, name)
    setattr(module, name, value)
    try:
        yield
    finally:
        setattr(module, name, original)


@contextmanager
def rule_off(module, name):
    original = module.RULES[name]
    module.RULES[name] = False
    try:
        yield
    finally:
        module.RULES[name] = original


def assert_fails_when_rule_removed(test, module, rule, assertion):
    """Run assertion with the rule on, then show it fails when the rule is off.

    The off path bypasses ``require_rules_on`` so the assertion still reaches
    the named switch. The guard itself is tested separately.
    """
    assertion()
    with rule_off(module, rule):
        with patched(module, 'require_rules_on', lambda: None):
            try:
                assertion()
            except AssertionError:
                return
            test.fail(f'assertion still passed with rule {rule!r} removed')
