"""Use the pipeline's own rules, from the checkout.

The host runs this service from a copy of admin_service/ alone
(deploy/update_admin_service.sh), so the detector, the report check and the
credit rule are loaded by path. That also skips `agents/__init__.py`, which
would bring in the whole pipeline.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

__all__ = ["find", "load"]

_REPO_ROOT = Path(__file__).resolve().parents[1]

# What each of these imports from its own folder.
_NEEDS = {
    "scripts/validate_report.py": ("scripts/reddit_gate_policy.py",),
    "scripts/reddit_credit_health.py": ("scripts/source_egress.py", "scripts/pipeline_alert.py"),
}


def find(repo_dir: Path, relative: str) -> Path:
    candidates = [root / relative for root in (_REPO_ROOT, Path(repo_dir).resolve())]
    path = next((c for c in candidates if c.is_file()), None)
    if path is None:
        raise FileNotFoundError(f"{relative} is in none of: {[str(c) for c in candidates]}")
    return path


def load(repo_dir: Path, relative: str) -> ModuleType:
    """A stdlib-only module of the repository, by its path in it."""
    name = Path(relative).stem
    if name in sys.modules:
        return sys.modules[name]
    path = find(repo_dir, relative)
    for needed in _NEEDS.get(relative, ()):
        load(repo_dir, needed)

    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # @dataclass needs this before exec
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[name]
        raise
    return module
