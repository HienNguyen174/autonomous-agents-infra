#!/usr/bin/env python3
"""Sanitize the read-only source vault without executing its contents."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

VAULT = Path(r"F:\autonomous-agents\vault").resolve()
REPORT = Path(r"F:\autonomous-agents\vault_cleanup_report.json")


def sensitive_path(path: Path) -> bool:
    name = path.name.lower()
    if name in {".env", ".git-credentials", ".netrc", "credentials.json"}:
        return True
    if name.startswith(".env."):
        return True
    if name.endswith((".pem", ".key")):
        return True
    if "secret" in name or "token" in name:
        return True
    return False


def main() -> int:
    if not VAULT.is_dir() or VAULT == Path(VAULT.anchor):
        raise SystemExit(f"Vault không hợp lệ: {VAULT}")

    removed: list[str] = []
    errors: list[str] = []

    for root, directories, files in os.walk(VAULT, topdown=True):
        root_path = Path(root)
        for directory in list(directories):
            candidate = root_path / directory
            if directory.lower() == ".git" or sensitive_path(candidate) or candidate.is_symlink():
                try:
                    resolved = candidate.resolve()
                    if candidate.is_symlink() and VAULT not in resolved.parents:
                        candidate.unlink()
                    else:
                        shutil.rmtree(candidate)
                    removed.append(str(candidate.relative_to(VAULT)))
                except OSError as exc:
                    errors.append(f"{candidate}: {exc}")
                directories.remove(directory)

        for filename in files:
            candidate = root_path / filename
            if sensitive_path(candidate) or candidate.is_symlink():
                try:
                    candidate.unlink()
                    removed.append(str(candidate.relative_to(VAULT)))
                except OSError as exc:
                    errors.append(f"{candidate}: {exc}")

    REPORT.write_text(
        json.dumps(
            {
                "vault": str(VAULT),
                "removed_count": len(removed),
                "removed": removed,
                "errors": errors,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"REMOVED={len(removed)} ERRORS={len(errors)}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
