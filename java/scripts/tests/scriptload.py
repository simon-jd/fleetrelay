"""Import the measurement scripts as modules for the tests (they have no .py suffix or contain a hyphen)."""
import importlib.machinery
import importlib.util
import os
import sys

SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(os.path.dirname(SCRIPTS))
sys.dont_write_bytecode = True
sys.path.insert(0, SCRIPTS)  # dockerstats, as the scripts import it


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


def script(name):
    """A script from java/scripts, e.g. script('host-state')."""
    return load(name.replace('-', '_'), os.path.join(SCRIPTS, name))


def repo_script(relative_path):
    """A script elsewhere in the repository, e.g. repo_script('scripts/build-docker-lab.py')."""
    name = os.path.splitext(os.path.basename(relative_path))[0].replace('-', '_')
    return load(name, os.path.join(REPO, relative_path))
