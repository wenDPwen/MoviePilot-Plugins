"""Use MoviePilot's isolated database, runtime composition and network guard."""

import os
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
HOST = Path(os.getenv('MOVIEPILOT_ROOT', ROOT.parent / 'MoviePilot')).resolve()
if not (HOST / 'app/testing/bootstrap.py').is_file():
    raise pytest.UsageError('Set MOVIEPILOT_ROOT to the MoviePilot V3 source checkout')
if 'app.runtime.config' in sys.modules:
    raise pytest.UsageError('Start V3 tests in a dedicated process with an isolated database')

sys.path.insert(0, str(HOST))
os.environ.pop('CONFIG_DIR', None)
from app.testing.bootstrap import isolate_config_dir

isolate_config_dir()
from tests.conftest import configure_plugin_system_services, block_real_network
import app.plugins

__all__ = ['configure_plugin_system_services', 'block_real_network']

app.plugins.__path__.insert(0, str(ROOT / 'plugins.v3'))
