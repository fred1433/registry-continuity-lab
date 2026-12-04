import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUN = ROOT / ".run"
RESULTS = ROOT / "results"
SQL = ROOT / "sql"


def load():
    with open(ROOT / "lab.toml", "rb") as f:
        return tomllib.load(f)


def code_version():
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                             capture_output=True, text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--", "registrylab", "sql", "lab.toml"],
                               cwd=ROOT, capture_output=True, text=True).stdout.strip()
        return sha + ("+local-changes" if dirty else "")
    except Exception:
        return "not-a-git-checkout"
