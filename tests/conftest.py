import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from docagent.config import get_settings  # noqa: E402
from docagent.storage import CaseStore  # noqa: E402


@pytest.fixture
def tmp_settings(tmp_path):
    return get_settings(mode="demo", data_dir=tmp_path / "data")


@pytest.fixture
def store(tmp_settings):
    return CaseStore(tmp_settings)
