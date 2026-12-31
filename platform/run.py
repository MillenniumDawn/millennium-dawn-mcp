"""Run the unit suite and the server checks of each branch in refs.txt on this machine.

refs.txt holds one branch per line, followed by the names of its check scripts. `suite` runs
the unit suite, `integration` the tests against Millennium Dawn, anything else is a script in
`checks/` that runs against the real server and is compared with what Linux answered,
`expected/<branch>--<name>.txt`.
"""

import difflib
import os
import pathlib
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
TMP = pathlib.Path(os.environ.get("RUNNER_TEMP") or "/tmp/platform").resolve()
MD_SHA = "c165d23d0d66edb3781317aa9b00436aaf0a7c8e"
MD_DIRS = [
    "common", "events", "interface", "localisation", "history", "tools",
    "resources/documentation", ".github/workflows", ".claude",
]  # fmt: skip
EXE = ".exe" if os.name == "nt" else ""
BIN = "Scripts" if os.name == "nt" else "bin"


def run(cmd, cwd=None, env=None, timeout=3000, show=0):
    """Run a command, return (code, output), and print the last `show` lines."""
    full = {**os.environ, **(env or {})}
    # Under `CI` pytest prints every assertion in full.
    for name in ("VIRTUAL_ENV", "CI", "BUILD_NUMBER"):
        full.pop(name, None)
    start = time.time()
    try:
        done = subprocess.run(
            [str(c) for c in cmd], cwd=cwd, env=full, timeout=timeout,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )  # fmt: skip
        code, out = done.returncode, done.stdout.decode("utf-8", "replace")
    except subprocess.TimeoutExpired as exc:
        code, out = 124, (exc.stdout or b"").decode("utf-8", "replace") + "\nTIMEOUT"
    out = out.replace("\r\n", "\n")
    if show:
        print("\n".join(out.splitlines()[-show:]))
    print(f"   [{' '.join(map(str, cmd))[:90]}] exit {code} in {time.time() - start:.0f} s", flush=True)
    return code, out


def clone_mod(sha):
    """A sparse checkout of Millennium Dawn at the commit the expected answers came from."""
    mod = TMP / "Millennium-Dawn"
    if (mod / "descriptor.mod").exists():
        return mod
    url = "https://github.com/MillenniumDawn/Millennium-Dawn.git"
    run(["git", "init", "-q", mod])
    run(["git", "-C", mod, "config", "core.longpaths", "true"])
    run(["git", "-C", mod, "remote", "add", "origin", url])
    run(["git", "-C", mod, "sparse-checkout", "set", *MD_DIRS])
    run(["git", "-C", mod, "fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", sha], show=5)
    run(["git", "-C", mod, "checkout", "-q", "FETCH_HEAD"], show=5)
    return mod


def main():
    """Check every branch and print one RESULT line for each."""
    results = []
    lines = [line.split("#")[0].split() for line in (HERE / "refs.txt").read_text().splitlines()]
    sha = next((w[1] for w in lines if w and w[0] == "mod"), MD_SHA)
    jobs = [w for w in lines if w and w[0] != "mod"]
    needs_mod = any(name != "suite" for _, *names in jobs for name in names)
    mod = clone_mod(sha) if needs_mod else None
    for ref, *names in jobs:
        slug = ref.replace("/", "-")
        tree = TMP / "wt" / slug
        print(f"\n########## {ref}", flush=True)
        run(["git", "-C", REPO, "worktree", "add", "-q", "--detach", tree, f"origin/{ref}"], show=3)
        code, _ = run(["uv", "sync", "--locked", "--extra", "dev", "-q", "--python", "3.14"], tree, show=3)
        row = [ref, f"sync={'ok' if code == 0 else 'FAILED'}"]
        python = tree / ".venv" / BIN / f"python{EXE}"
        for name in names:
            if name == "suite":
                cmd = [python, "-m", "pytest", "-q", "-n", "auto", "-rfE", "--tb=short"]
                code, out = run(cmd, tree, {"COLUMNS": "200", "NO_COLOR": "1"})
                tail = [t for t in out.splitlines() if t.strip()][-1:]
                if code:
                    print("\n".join(line[:300] for line in out.splitlines()))
                row.append(f"suite={'ok' if code == 0 else 'FAILED'} ({' '.join(tail)})")
                continue
            if name == "integration":
                env = {"MD_MOD_ROOT": str(mod), "MD_PERF_BUDGET_SCALE": "4"}
                cmd = [python, "-m", "pytest", "-q", "-m", "integration", "-n", "auto", "-rfEs"]
                code, out = run(cmd, tree, env)
                tail = [t for t in out.splitlines() if t.strip()][-1:]
                print("\n".join(out.splitlines()[-400 if code else -30 :]))
                row.append(f"integration={'ok' if code == 0 else 'FAILED'} ({' '.join(tail)})")
                continue
            log = TMP / f"{slug}-{name}.log"
            cmd = [
                python, HERE / "h.py", "--root", mod, "--cache", TMP / "cache" / slug,
                "--log", log, HERE / "checks" / f"{name}.py",
            ]  # fmt: skip
            code, out = run(cmd, tree, {"PYTHONUTF8": "1"})
            want = (HERE / "expected" / f"{slug}--{name}.txt").read_text(encoding="utf-8")
            same = out == want
            if not same:
                diff = difflib.unified_diff(want.splitlines(), out.splitlines(), "linux", sys.platform, lineterm="", n=1)
                print("\n".join(line[:400] for line in list(diff)[:200]))
                print("server log:", log.read_text(encoding="utf-8", errors="replace")[-3000:] if log.exists() else "none")
            row.append(f"{name}={'same' if same else 'DIFFERENT'}")
        results.append(row)
    print("\n")
    for row in results:
        print("RESULT", sys.platform, " | ".join(row))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
