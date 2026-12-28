"""Funções comuns dos ganchos: raiz do repositório, módulos de `.harness/bin`, comando com
limite de tempo, git e a verificação completa."""
import sys

sys.dont_write_bytecode = True

import json
import os
import shlex
import signal
import subprocess
import tempfile
from pathlib import Path

DEFAULT_VERIFY_SECONDS = 300


def repo_root():
    root = Path(__file__).resolve().parents[2]
    if (root / ".harness").is_dir():
        return root
    if os.environ.get("CLAUDE_PROJECT_DIR"):
        return Path(os.environ["CLAUDE_PROJECT_DIR"]).resolve()
    raise RuntimeError("não achei a raiz do repositório")


def harness_module(root, name):
    """A module of .harness/bin."""
    folder = str(root / ".harness/bin")
    if folder not in sys.path:
        sys.path.insert(0, folder)
    return __import__(name)


def run_limited(command, root, seconds):
    """(exit code, output); the code is None when the time ran out and everything was stopped."""
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(command, cwd=root, stdin=subprocess.DEVNULL, stdout=output,
                                   stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code = process.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            code = None
        output.seek(0)
        return code, output.read().decode("utf-8", "replace")


def verify_seconds(root):
    """The time cap of the graph; a broken graph is for the verification itself to report."""
    try:
        nodes = json.loads((root / ".harness/graph.json").read_text(encoding="utf-8"))["nodes"]
        limit = next(node for node in nodes if node["type"] == "loop")["spendCap"]["maxVerifySeconds"]
        if type(limit) is int and limit > 0:
            return limit
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        pass
    return DEFAULT_VERIFY_SECONDS


def run_verify(root):
    """(passed, output) of the full verification."""
    custom = os.environ.get("HARNESS_VERIFY_CMD")
    command = shlex.split(custom) if custom else ["bash", str(root / ".harness/bin/verify.sh")]
    limit = verify_seconds(root)
    code, text = run_limited(command, root, limit)
    if code is None:
        return False, f"a verificação passou de {limit} s"
    return code == 0, text


def git(root, *args):
    """(exit code, output) of a git command that ignores the caller's GIT_DIR, index and the like."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k.startswith("GIT_CONFIG")}
    done = subprocess.run(["git", "-C", str(root), "-c", "core.quotePath=false", *args],
                          capture_output=True, env=env, timeout=60)
    return done.returncode, done.stdout.decode("utf-8", "replace").rstrip("\n")
