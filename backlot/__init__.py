"""Backlot — the living storyboard.

A read-only, disk-derived production board for OpenMontage. A small local web
server watches ``projects/`` and renders each production's pipeline stages,
script, scene plan, generated assets, decisions, cost, and activity — live.

Design contract (see internal/design/LIVING_STORYBOARD.md):
- Observation, not reporting: all state derives from files the pipeline
  already writes. Agents never update the UI.
- Never block, never break: malformed or missing state degrades gracefully.
- The agent's only duty: ``python -m backlot open <project>`` at pipeline init.
"""

import hashlib
import os
from pathlib import Path

__version__ = "0.1.0"

STANDING_PAID_GENERATION_POLICY = "openmotion-paid-ai33-a6-2026-12-20"
STANDING_PAID_GENERATION_SCOPE = {
    "authorization": "user-standing-workflow-policy",
    "authorized_on": "2026-12-20",
    "providers": ("ai33", "a6"),
    "operations": ("voice_generation", "image_generation"),
    "budget_or_cost_confirmation": "not_required",
}

DEFAULT_PORT = 4750
BUILD_HEADER = "X-Backlot-Build"
INSTANCE_HEADER = "X-Backlot-Instance"
LAUNCHER_OWNED_HEADER = "X-Backlot-Launcher-Owned"
ACTIVE_OPERATIONS_HEADER = "X-Backlot-Active-Operations"
PAID_UNKNOWN_HEADER = "X-Backlot-Paid-Unknown"
WORK_ACTIVE_HEADER = "X-Backlot-Work-Active"
RECOVERY_HEADER = "X-Backlot-Recovery"
BUILD_FILES = (
    "lib/checkpoint.py",
    "lib/events.py",
    "lib/paths.py",
    "lib/pipeline_loader.py",
    "lib/paid_outcomes.py",
    "tools/audio/ai33_tts.py",
    "tools/graphics/a6_image.py",
    "tools/text/a6_llm.py",
)
BUILD_DIRECTORIES = ("backlot", "schemas", "pipeline_defs")
BUILD_SUFFIXES = {".py", ".html", ".css", ".js", ".json", ".yaml", ".yml"}


def server_identity(
    install_root: str | Path,
    projects_root: str | Path,
    exports_root: str | Path,
) -> str:
    roots = (install_root, projects_root, exports_root)
    material = "\0".join(
        os.path.normcase(str(Path(root).resolve())) for root in roots
    ).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def source_build_id(root: str | Path | None = None) -> str:
    source_root = Path(root) if root is not None else Path(__file__).resolve().parent.parent
    files = [source_root / relative for relative in BUILD_FILES]
    for relative in BUILD_DIRECTORIES:
        directory = source_root / relative
        if not directory.is_dir():
            raise FileNotFoundError(directory)
        files.extend(
            path
            for path in directory.rglob("*")
            if path.is_file()
            and path.suffix.lower() in BUILD_SUFFIXES
            and "__pycache__" not in path.parts
        )
    digest = hashlib.sha256(b"backlot-source-v1\0")
    for path in sorted(files, key=lambda item: item.relative_to(source_root).as_posix()):
        relative = path.relative_to(source_root).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()
