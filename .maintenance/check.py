"""Run portable maintained-fork checks without starting AstrBot or external calls."""
from pathlib import Path
import json
import subprocess
import sys

root = Path(__file__).resolve().parent.parent
config = json.loads((root / ".maintenance/upstream.json").read_text(encoding="utf-8"))
subprocess.run(["git", "diff", "--check"], cwd=root, check=True)
subprocess.run(["git", "diff", "--cached", "--check"], cwd=root, check=True)
# A merge is already committed; include committed changes as well as the worktree.
base = subprocess.run(["git", "merge-base", "HEAD", config["initial_base_commit"]], cwd=root, check=True, capture_output=True, text=True).stdout.strip()
subprocess.run(["git", "diff", "--check", base, "HEAD"], cwd=root, check=True)
paths = [p for p in root.rglob("*.py") if not any(part in {".git", "__pycache__", "node_modules", ".venv"} for part in p.relative_to(root).parts)]
for path in paths:
    compile(path.read_bytes(), str(path), "exec")
print("Compiled " + str(len(paths)) + " Python source files", flush=True)
subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", config["regression_directory"], "-p", "test_*.py", "-v"], cwd=root, check=True)
subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", ".maintenance", "-p", "test_sync.py", "-v"], cwd=root, check=True)
