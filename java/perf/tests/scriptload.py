"""Import perfkit and the images script for the tests."""
import importlib.machinery
import importlib.util
import os
import sys

TESTS = os.path.dirname(os.path.abspath(__file__))
PERF = os.path.dirname(TESTS)
REPO = os.path.dirname(os.path.dirname(PERF))
SCRIPTS = os.path.join(REPO, "java", "scripts")
sys.dont_write_bytecode = True
sys.path.insert(0, SCRIPTS)


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


perfkit = load("perfkit", os.path.join(PERF, "perfkit.py"))
images = load("perf_images", os.path.join(PERF, "images"))
