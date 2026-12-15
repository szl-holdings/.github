import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_source_map_matches_registry():
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / "gen_source_map.py"), "--check"], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_registry_has_no_private_rows():
    import csv
    rows = list(csv.DictReader((ROOT / "profile" / "registry" / "public_repos.csv").open(encoding="utf-8")))
    assert rows and set(rows[0]) == {"repo", "archived", "license", "last_push", "lang", "role"}
