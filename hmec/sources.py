"""Load a community-month from its files (legacy export path) into the close's input."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .legacy_export import parse, parse_bank


def load_export(folder: Path) -> dict[str, Any]:
    folder = Path(folder)
    setup = json.loads((folder / "setup.json").read_text())
    gl = parse((folder / "gl_detail.csv").read_text())
    if gl["community_name"] != setup["community"]["name"]:
        raise ValueError(f"export is for {gl['community_name']!r}, setup is for {setup['community']['name']!r}")
    aging = json.loads((folder / "aging.json").read_text())
    return {
        "case_id": f"{setup['community']['id']}/{setup['period']}",
        "community": setup["community"],
        "period": setup["period"],
        "opening_gl": gl["opening_gl"],
        "opening_bank": setup["opening_bank"],
        "gl": gl["gl"],
        "bank": parse_bank((folder / "bank_statement.csv").read_text(), setup["opening_bank"]),
        "prior_outstanding": setup["prior_outstanding"],
        "aging": aging["now"],
        "prior_aging": aging["prior"],
        "source": "legacy_export",
    }
