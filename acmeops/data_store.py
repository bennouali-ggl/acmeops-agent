"""Read-only loader for synthetic AcmeShop incident fixtures."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

DATA_FILE = Path(__file__).parent / "data" / "synthetic_incidents.json"


@lru_cache(maxsize=1)
def load_synthetic_dataset() -> dict[str, Any]:
    """Load and cache the synthetic AcmeShop incident dataset."""
    with DATA_FILE.open("r", encoding="utf-8") as fh:
        return json.load(fh)
