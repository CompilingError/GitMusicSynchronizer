"""Update a clean, correctly configured GitMusicSync checkout."""

from pathlib import Path
import subprocess


def update():
    checkout = Path(__file__).resolve().parents[2]

    def git(*arguments, capture=False):
        return subprocess.run(["git", "-C", str(checkout), *arguments], check=True,
                              capture_output=capture, text=True).stdout

    try:
        root = Path(git("rev-parse", "--show-toplevel", capture=True).strip()).resolve()
    except subprocess.CalledProcessError as error:
        raise ValueError("Install GitMusicSync using git clone before running update") from error
    if root != checkout:
        raise ValueError("The program must be in its own Git checkout to update")
    origin = git("remote", "get-url", "origin", capture=True).strip()
    expected_origin = "https://github.com/compilingerror/gitmusicsynchronizer"
    if origin.rstrip("/").lower().removesuffix(".git") != expected_origin:
        raise ValueError("Expected CompilingError/GitMusicSynchronizer on GitHub as origin")
    if git("status", "--porcelain", "--untracked-files=normal", capture=True):
        raise ValueError("Save or move aside local changes in the program checkout before updating")
    upstream = git("rev-parse", "--symbolic-full-name", "@{upstream}", capture=True).strip()
    if upstream != "refs/remotes/origin/main":
        raise ValueError("Use a branch tracking origin/main to update")
    git("pull", "--ff-only", "--no-rebase", "origin", "main")
