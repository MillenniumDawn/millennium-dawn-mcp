"""Tests for `run_git`, the one way the server runs git."""

from __future__ import annotations

import subprocess

import pytest

from md_mcp.util.git import GitError, read_blobs, run_git


def test_run_git_returns_stdout_bytes_and_bounds_the_child(tmp_path, monkeypatch):
    seen: dict = {}

    def fake_run(command, **kwargs):
        seen.update(kwargs, command=command)
        return subprocess.CompletedProcess(command, 0, stdout=b"caf\xc3\xa9\0", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert run_git(["ls-files", "-z"], cwd=tmp_path, timeout=7) == b"caf\xc3\xa9\0"
    assert seen == {
        "command": ["git", "ls-files", "-z"],
        "cwd": str(tmp_path),
        "capture_output": True,
        "stdin": subprocess.DEVNULL,
        "timeout": 7,
        "check": False,
    }


def test_run_git_nonzero_exit_carries_code_and_git_message(tmp_path):
    with pytest.raises(GitError) as caught:
        run_git(["rev-parse", "--git-dir"], cwd=tmp_path, timeout=15)

    error = caught.value
    assert error.exit_code == 128
    assert error.reason == "Git exited with status 128"
    assert error.command == ["git", "rev-parse", "--git-dir"]
    assert "not a git repository" in error.detail.lower()


def test_git_error_detail_falls_back_to_stdout():
    assert GitError("r", ["git"], stdout=b" out \n", stderr=b"").detail == "out"
    assert GitError("r", ["git"], stdout=b"out", stderr=b"err\n").detail == "err"
    assert GitError("r", ["git"], stdout=None, stderr=None).detail == ""


def test_run_git_timeout_keeps_partial_stderr(tmp_path, monkeypatch):
    def fake_run(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"], stderr=b"fatal: slow")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(GitError) as caught:
        run_git(["status"], cwd=tmp_path, timeout=15)

    error = caught.value
    assert error.exit_code is None
    assert error.reason == "Git command timed out after 15s"
    assert error.stderr == b"fatal: slow"
    assert isinstance(error.__cause__, subprocess.TimeoutExpired)


@pytest.mark.parametrize(
    "raised",
    [
        FileNotFoundError("git"),
        PermissionError("denied"),
        subprocess.SubprocessError("broken pipe"),
        ValueError("embedded null byte"),
    ],
)
def test_run_git_start_failures_become_git_error(tmp_path, monkeypatch, raised):
    def fake_run(command, **kwargs):
        raise raised

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(GitError) as caught:
        run_git(["status"], cwd=tmp_path, timeout=15)

    assert caught.value.exit_code is None
    assert caught.value.reason == f"Could not run Git command: {raised}"
    assert caught.value.__cause__ is raised


def _repo(tmp_path, files: dict[str, bytes]):
    for name, data in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    for args in (("init", "-q"), ("add", "-A"), (*identity, "commit", "-qm", "files")):
        subprocess.run(
            ["git", "-c", "core.autocrlf=false", *args], cwd=tmp_path, check=True, timeout=30
        )
    return tmp_path


def test_read_blobs_keeps_each_file_apart(tmp_path):
    files = {
        "empty.txt": b"",
        "has space.txt": b"no trailing newline",
        # Content that looks like cat-file's own headers must not shift the next read.
        "tricky.txt": b"abc blob 5\nHEAD:x missing\n",
        "caf\u00e9.txt": b"\xef\xbb\xbfa\r\n\xff",
        "dir/inner.txt": b"inner\n",
    }
    repo = _repo(tmp_path, files)
    unreadable = ["HEAD:gone file.txt", "HEAD:dir", "HEAD:two\nlines.txt"]
    specs = [unreadable[0], *(f"HEAD:{name}" for name in files), *unreadable[1:], "HEAD:empty.txt"]

    blobs = read_blobs(specs, cwd=repo, timeout=15)

    assert blobs == {f"HEAD:{name}": data for name, data in files.items()} | dict.fromkeys(
        unreadable
    )


def test_read_blobs_without_a_readable_spec_runs_no_git(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("git ran"))

    assert read_blobs([], cwd=tmp_path, timeout=1) == {}
    assert read_blobs(["HEAD:a\nb"], cwd=tmp_path, timeout=1) == {"HEAD:a\nb": None}


def test_read_blobs_rejects_short_output(tmp_path, monkeypatch):
    monkeypatch.setattr(
        subprocess, "run", lambda argv, **k: subprocess.CompletedProcess(argv, 0, b"", b"")
    )

    with pytest.raises(GitError, match="fewer objects"):
        read_blobs(["HEAD:a"], cwd=tmp_path, timeout=1)
