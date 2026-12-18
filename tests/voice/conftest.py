import sys
from types import SimpleNamespace

import numpy as np
import pytest


@pytest.fixture
def mlx_for_fake_models(monkeypatch):
    """Keep the upstream fake-model tests runnable without Mac-only MLX wheels."""
    if sys.platform == "win32":
        core = SimpleNamespace(array=np.asarray, float16=np.float16)
        monkeypatch.setitem(sys.modules, "mlx", SimpleNamespace(core=core))
        monkeypatch.setitem(sys.modules, "mlx.core", core)
