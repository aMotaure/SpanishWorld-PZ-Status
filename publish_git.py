from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path


def _run(args: list[str], cwd: Path, env: dict[str, str]) -> None:
    subprocess.run(args, cwd=cwd, env=env, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def publish(status_path: str | os.PathLike[str], cfg: dict) -> None:
    work = Path(cfg["work_dir"]).expanduser()
    repo = str(cfg["repo"])
    branch = str(cfg.get("branch", "live"))
    key = str(Path(cfg["deploy_key"]).expanduser())
    work.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["GIT_SSH_COMMAND"] = f"ssh -i {key} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"
    if not (work / ".git").exists():
        _run(["git", "init"], work, env)
        _run(["git", "remote", "add", "origin", repo], work, env)
    else:
        _run(["git", "remote", "set-url", "origin", repo], work, env)
    temporary_branch = "__swapi_live"
    _run(["git", "checkout", "--orphan", temporary_branch], work, env)
    for entry in work.iterdir():
        if entry.name != ".git":
            if entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink()
    shutil.copyfile(status_path, work / "pz-status.json")
    _run(["git", "add", "pz-status.json"], work, env)
    commit_env = env | {"GIT_AUTHOR_NAME": "SpanishWorld Status", "GIT_AUTHOR_EMAIL": "status@spanishworld.local",
                        "GIT_COMMITTER_NAME": "SpanishWorld Status", "GIT_COMMITTER_EMAIL": "status@spanishworld.local"}
    _run(["git", "commit", "-m", "Actualizar estado"], work, commit_env)
    _run(["git", "branch", "-M", branch], work, env)
    _run(["git", "push", "--force", "origin", f"{branch}:{branch}"], work, env)
