"""Machine tools: shell, filesystem, Python execution.

Every tool returns plain data (str/dict/list) and raises ToolError with an
actionable message on failure, so the model can correct itself.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from ..errors import ToolError
from ..policy import APPROVE, is_protected_path
from ..registry import tool

MAX_OUTPUT = 20000
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".DS_Store",
             "Library", ".Trash", ".cache"}


def _resolve(path: str) -> Path:
    if not path or not str(path).strip():
        raise ToolError("a path is required")
    resolved = Path(str(path)).expanduser()
    if is_protected_path(resolved):
        raise ToolError("%s is a protected location and is never accessed" % path)
    return resolved


def _clip(text: str) -> str:
    if text is None:
        return ""
    if len(text) <= MAX_OUTPUT:
        return text
    return text[:MAX_OUTPUT] + "\n...<output truncated at %d characters>" % MAX_OUTPUT


@tool(
    name="shell",
    tier="allow",
    tags=["system"],
    params={
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "The shell command to run (bash)."},
            "cwd": {"type": "string", "description": "Working directory. Defaults to the user's home."},
            "timeout": {"type": "integer", "description": "Seconds before the command is killed. Default 120."},
        },
        "required": ["command"],
    },
)
def shell(command: str, cwd: str = None, timeout: int = 120):
    """Run a shell command on this Mac and return its exit code, stdout and stderr.
    Use this for anything the other tools do not cover. Non-zero exit codes are
    returned, not raised, so you can read the error and adapt."""
    workdir = str(_resolve(cwd)) if cwd else str(Path.home())
    if not Path(workdir).is_dir():
        raise ToolError("working directory does not exist: %s" % workdir)
    try:
        proc = subprocess.run(
            ["/bin/bash", "-lc", command], cwd=workdir, capture_output=True,
            text=True, timeout=max(1, int(timeout or 120)),
        )
    except subprocess.TimeoutExpired:
        raise ToolError("command exceeded %ss and was killed: %s" % (timeout, command))
    except OSError as exc:
        raise ToolError("could not run command: %s" % exc)
    return {
        "exit_code": proc.returncode,
        "stdout": _clip(proc.stdout),
        "stderr": _clip(proc.stderr),
        "cwd": workdir,
    }


@tool(name="read_file", tier="allow", tags=["files"], params={
    "type": "object",
    "properties": {
        "path": {"type": "string"},
        "max_bytes": {"type": "integer", "description": "Read at most this many bytes. Default 200000."},
    },
    "required": ["path"],
})
def read_file(path: str, max_bytes: int = 200000):
    """Read a text file and return its contents."""
    target = _resolve(path)
    if not target.exists():
        raise ToolError("no such file: %s" % target)
    if target.is_dir():
        raise ToolError("%s is a directory; use list_dir" % target)
    data = target.read_bytes()[: int(max_bytes or 200000)]
    if b"\x00" in data[:4096]:
        return {"path": str(target), "binary": True, "bytes": target.stat().st_size,
                "note": "binary file; not decoded"}
    return {"path": str(target), "bytes": target.stat().st_size,
            "content": data.decode("utf-8", "replace")}


@tool(name="write_file", tier="allow", tags=["files"], params={
    "type": "object",
    "properties": {
        "path": {"type": "string"},
        "content": {"type": "string"},
        "mode": {"type": "string", "description": "'overwrite' (default) or 'append'."},
    },
    "required": ["path", "content"],
})
def write_file(path: str, content: str, mode: str = "overwrite"):
    """Write text to a file, creating parent directories as needed. Writes outside
    the configured write roots are queued for approval by the policy engine."""
    target = _resolve(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    existed = target.exists()
    with open(target, "a" if mode == "append" else "w", encoding="utf-8") as handle:
        handle.write(content)
    return {"path": str(target), "bytes": target.stat().st_size,
            "action": "appended" if mode == "append" else ("overwrote" if existed else "created")}


@tool(name="list_dir", tier="allow", tags=["files"], params={
    "type": "object",
    "properties": {
        "path": {"type": "string"},
        "pattern": {"type": "string", "description": "Optional glob, e.g. '*.pdf'."},
    },
    "required": ["path"],
})
def list_dir(path: str, pattern: str = None):
    """List a directory. Returns name, type and size for each entry."""
    target = _resolve(path)
    if not target.exists():
        raise ToolError("no such directory: %s" % target)
    if not target.is_dir():
        raise ToolError("%s is a file, not a directory" % target)
    entries = []
    for child in sorted(target.iterdir(), key=lambda p: p.name.lower()):
        if pattern and not child.match(pattern):
            continue
        try:
            stat = child.stat()
            size = stat.st_size
        except OSError:
            size = None
        entries.append({
            "name": child.name,
            "type": "dir" if child.is_dir() else "file",
            "size": size,
            "suffix": child.suffix.lower(),
        })
    return {"path": str(target), "count": len(entries), "entries": entries}


@tool(name="find_files", tier="allow", tags=["files"], params={
    "type": "object",
    "properties": {
        "root": {"type": "string"},
        "pattern": {"type": "string", "description": "Glob matched against the file name, e.g. '*.csv'."},
        "contains": {"type": "string", "description": "Optional text that must appear inside the file."},
        "limit": {"type": "integer"},
    },
    "required": ["root", "pattern"],
})
def find_files(root: str, pattern: str, contains: str = None, limit: int = 200):
    """Search a directory tree for files matching a glob, optionally containing text."""
    base = _resolve(root)
    if not base.is_dir():
        raise ToolError("not a directory: %s" % base)
    hits, limit = [], int(limit or 200)
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for name in filenames:
            candidate = Path(dirpath) / name
            if not candidate.match(pattern):
                continue
            if contains:
                try:
                    with candidate.open("rb") as handle:
                        chunk = handle.read(1_000_000)
                except OSError:
                    continue
                if b"\x00" in chunk[:4096] or contains.lower() not in chunk.decode(
                        "utf-8", "ignore").lower():
                    continue
            hits.append(str(candidate))
            if len(hits) >= limit:
                return {"root": str(base), "matches": hits, "truncated": True}
    return {"root": str(base), "matches": hits, "truncated": False}


@tool(name="move_file", tier=APPROVE, tags=["files"], params={
    "type": "object",
    "properties": {
        "source": {"type": "string"},
        "destination": {"type": "string", "description": "Target path or existing directory."},
    },
    "required": ["source", "destination"],
})
def move_file(source: str, destination: str):
    """Move or rename a file or folder. Never overwrites an existing file."""
    src = _resolve(source)
    dst = _resolve(destination)
    if not src.exists():
        raise ToolError("no such file: %s" % src)
    if dst.is_dir():
        dst = dst / src.name
    if dst.exists():
        raise ToolError("%s already exists; pick another name" % dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return {"moved": str(src), "to": str(dst)}


@tool(name="python_exec", tier="allow", tags=["system"], params={
    "type": "object",
    "properties": {
        "code": {"type": "string", "description": "Python source to run in a separate process."},
        "timeout": {"type": "integer"},
    },
    "required": ["code"],
})
def python_exec(code: str, timeout: int = 120):
    """Run Python in a fresh subprocess (isolated mode) and return stdout/stderr.
    Use this for calculations, data wrangling and anything easier in Python than bash."""
    with tempfile.TemporaryDirectory() as workdir:
        script = Path(workdir) / "snippet.py"
        script.write_text(code, encoding="utf-8")
        try:
            proc = subprocess.run(
                [sys.executable, "-I", str(script)], cwd=workdir,
                capture_output=True, text=True, timeout=max(1, int(timeout or 120)))
        except subprocess.TimeoutExpired:
            raise ToolError("python code exceeded %ss and was killed" % timeout)
    return {"exit_code": proc.returncode, "stdout": _clip(proc.stdout),
            "stderr": _clip(proc.stderr)}
