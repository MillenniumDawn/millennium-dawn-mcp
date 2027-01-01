"""Wrap the Millennium-Dawn validator suite as callable tools.

Loads the validator modules from `<mod_root>/tools/validation/`, looks for the
`Validator` class in each, instantiates it with the mod path, and harvests
`self._issues` after `run_all_validations()`.

Default mode is `isolated`: that sequence runs in a child process via
`_shim.py`. Most of the suite forks a `multiprocessing.Pool` from
`validator_common.py`, and forking from inside the server's stdio event loop
hangs the server (see AGENTS.md rule 6). Isolation costs one interpreter start
per call, which is noise next to a multi-second validator.

`MD_MCP_VALIDATOR_MODE=in_process` skips the child and imports the validator
directly. Faster and easier to debug, but only safe outside `mcp.run()` — a
forking validator will deadlock the server. `subprocess` is a back-compat alias
for `isolated`, resolved in `config.load`.
"""

from __future__ import annotations

import argparse
import ast
import builtins
import contextlib
import functools
import inspect
import io
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Callable, Iterable, Mapping, Optional

from ..analysis.suppressions import SUPPRESSION_SOURCE, suppress_issues
from ..util.git import GitError, run_git
from ..util.process import run_in_group
from ..util.upstream_modules import UpstreamModules
from .attribution import BARE_NAME_FOLDERS, IssueAttributor
from .batch_cache import BatchCache

logger = logging.getLogger(__name__)

_VALIDATOR_MODULES = UpstreamModules(
    "validation", ("validator_common", "shared_utils", "disk_cache")
)
_CACHE_MAINTENANCE_LOCK = threading.Lock()
_CACHE_MAINTAINED: set[Path] = set()
# Upstream run_all_validators.py --cache-max-age-days default.
_CACHE_MAX_AGE_DAYS = 7.0


def _maintain_validator_cache(mod_root: Path) -> None:
    """Apply upstream's run-all cache startup once per root: clear if stale, then prune."""
    if os.environ.get("MD_NO_CACHE") == "1":
        return
    root = mod_root.resolve()
    with _CACHE_MAINTENANCE_LOCK:
        if root in _CACHE_MAINTAINED:
            return
        _CACHE_MAINTAINED.add(root)
        try:
            disk_cache = _VALIDATOR_MODULES.load(root, ("disk_cache",))["disk_cache"]
            clear_if_stale = getattr(disk_cache, "clear_if_stale", None)
            prune_old_versions = getattr(disk_cache, "prune_old_versions", None)
            if clear_if_stale is not None and clear_if_stale(str(root), _CACHE_MAX_AGE_DAYS):
                logger.info("cleared validator cache older than %g days", _CACHE_MAX_AGE_DAYS)
            if prune_old_versions is not None:
                pruned = prune_old_versions(str(root))
                if pruned:
                    logger.info("pruned validator cache versions: %s", ", ".join(sorted(pruned)))
        except Exception:
            logger.debug("upstream validator cache maintenance unavailable", exc_info=True)


def _staged_files_env(mod_root: Path) -> str:
    """Return upstream's newline-delimited staged file cache from git's NUL output."""
    try:
        stdout = run_git(["diff", "--cached", "--name-status", "-z"], cwd=mod_root, timeout=15)
    except GitError as exc:
        if exc.exit_code is None:
            raise RuntimeError(f"Could not read staged paths from git: {exc.reason}") from exc
        raise RuntimeError(
            f"Could not read staged paths from git (exit {exc.exit_code}): {exc.detail}"
        ) from exc
    records = [part for part in stdout.split(b"\0") if part]
    paths: list[str] = []
    index = 0
    while index < len(records):
        status = records[index].decode("ascii", "replace")
        index += 1
        if status not in {"A", "D", "M", "T", "U", "X", "B"} and not status.startswith(("R", "C")):
            raise ValueError(f"Malformed staged path status: {status!r}")
        path_count = 2 if status.startswith(("R", "C")) else 1
        if len(records) - index < path_count:
            raise ValueError(f"Malformed staged path record for status {status!r}")
        paths.extend(
            records[index + offset].decode("utf-8", "surrogateescape")
            for offset in range(min(path_count, len(records) - index))
        )
        index += path_count
    invalid = [path for path in paths if "\n" in path or "\r" in path]
    if invalid:
        raise ValueError(
            "Staged paths containing newline characters cannot be passed to upstream validators"
        )
    return "\n".join(paths)


@contextlib.contextmanager
def _temporary_staged_env(value: Optional[str]):
    """Temporarily expose the staged path list to in-process upstream code."""
    previous = os.environ.get("MD_STAGED_FILES")
    if value is None:
        os.environ.pop("MD_STAGED_FILES", None)
    else:
        os.environ["MD_STAGED_FILES"] = value
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("MD_STAGED_FILES", None)
        else:
            os.environ["MD_STAGED_FILES"] = previous


_TITLE_RE = re.compile(
    r"""^TITLE(?:\s*:\s*str)?\s*=\s*(?P<literal>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')\s*(?:#.*)?$"""
)


@dataclass(frozen=True)
class ValidatorInfo:
    """One `validate_*.py` script found in the mod."""

    name: str  # short name, e.g. "localisation"
    module_name: str  # `validate_localisation`
    title: str  # display title from the validator class
    path: Path  # absolute path to the validator script
    title_source: str = "derived"  # "scraped" if TITLE was read from source, else "derived"


def available_validators(mod_root: Path) -> list[ValidatorInfo]:
    """Enumerate every `validate_*.py` under `<mod_root>/tools/validation/`.

    Returns sorted by short name. The glob leaves out the orchestrator
    (`run_all_validators.py`) and the shared module (`validator_common.py`).
    """
    val_dir = mod_root / "tools" / "validation"
    if not val_dir.is_dir():
        return []

    results: list[ValidatorInfo] = []
    for p in sorted(val_dir.glob("validate_*.py")):
        stem = p.stem  # `validate_localisation`
        short = stem[len("validate_") :]  # `localisation`

        # Pull TITLE without executing the validator module.
        title = short.replace("_", " ").title()
        title_source = "derived"
        try:
            content = p.read_text(encoding="utf-8")
            for line in content.splitlines():
                match = _TITLE_RE.match(line.strip())
                if not match:
                    continue
                try:
                    title = ast.literal_eval(match.group("literal"))
                except SyntaxError, ValueError:
                    continue
                title_source = "scraped"
                break
        except OSError:
            pass

        results.append(
            ValidatorInfo(
                name=short, module_name=stem, title=title, path=p, title_source=title_source
            )
        )

    return results


class ValidatorRunner:
    """Run Millennium-Dawn validators and normalise their output.

    In-process runs reuse modules within one checkout, never validator instances.
    """

    def __init__(
        self,
        mod_root: Path,
        mode: str = "isolated",
        submod_root: Optional[Path] = None,
    ):
        self.mod_root = mod_root
        self.submod_root = submod_root
        self.mode = mode
        self._infos: Optional[dict[str, ValidatorInfo]] = None
        self._attributor_cache: Optional[IssueAttributor] = None
        self._batch_cache = BatchCache(mod_root)
        self._worker_budget: ContextVar[Optional[int]] = ContextVar(
            f"validator_worker_budget_{id(self)}", default=None
        )

    def _attributor(self) -> IssueAttributor:
        """Reuse one TTL-refreshed path index for lint and validate."""
        if self._attributor_cache is None:
            self._attributor_cache = IssueAttributor(self.mod_root, self.submod_root)
        return self._attributor_cache

    def list(self) -> builtins.list[ValidatorInfo]:
        """Every available validator, discovered once per runner."""
        self._infos = self._infos or {v.name: v for v in available_validators(self.mod_root)}
        return list(self._infos.values())

    def get(self, name: str) -> Optional[ValidatorInfo]:
        """The validator with this short name, or None."""
        self.list()  # populate
        return self._infos.get(name) if self._infos else None

    def run_many(
        self,
        names: builtins.list[str],
        *,
        args: Optional[Mapping[str, tuple[str, ...]]] = None,
    ) -> builtins.list[dict]:
        """Run up to two isolated validators at once unless MD_MAX_WORKERS is set.

        `args` maps a validator to its arguments. They must come from the checkout:
        the batch cache reuses a result as long as the checkout does not change.
        """
        if not names:
            return []
        args = args or {}
        if self.mode != "isolated":
            return [self.run(name, args=args.get(name)) for name in names]

        budget = _validator_cpu_budget()
        outer = min(4, len(names), budget)
        # Parallelize across validators, not inside each subprocess, unless requested.
        inner = budget // outer if _worker_override() else 1
        execute = functools.partial(self._run_batch, args=args, outer=outer, inner=inner)
        if inner == 1:
            return self._batch_cache.run(names, execute)
        return execute(names)

    def _run_batch(
        self,
        names: builtins.list[str],
        *,
        args: Mapping[str, tuple[str, ...]],
        outer: int,
        inner: int,
    ) -> builtins.list[dict]:
        if not names:
            return []

        def run(name: str) -> dict:
            token = self._worker_budget.set(inner)
            try:
                return self.run(name, args=args.get(name))
            finally:
                self._worker_budget.reset(token)

        if outer == 1:
            return [run(name) for name in names]
        # Resolve shared runner caches before worker threads use them.
        self.list()
        self._attributor()
        _maintain_validator_cache(self.mod_root)
        with ThreadPoolExecutor(max_workers=outer, thread_name_prefix="md-mcp-validator") as pool:
            # Pair the largest AST with a streaming scan instead of another large index.
            first = {"influence_reads", "scripted_params"}
            order = sorted(range(len(names)), key=lambda i: names[i] not in first)
            futures = {i: pool.submit(run, names[i]) for i in order}
            return [futures[i].result() for i in range(len(names))]

    def run(
        self,
        name: str,
        *,
        staged_only: bool = False,
        files: Optional[builtins.list[str]] = None,
        post_filter: bool = True,
        args: Optional[builtins.list[str] | tuple[str, ...]] = None,
    ) -> dict:
        """Run a single validator. Returns {ok, validator, title, issues, counts}.

        When supported by the upstream shared collector, `files` scopes primary
        inputs while definition passes can still request a full scan. In staged
        mode, only the requested paths in the Git index are in scope. Issues
        are post-filtered unless `post_filter` is false.
        """
        info = self.get(name)
        if info is None:
            return {
                "ok": False,
                "validator": name,
                "error": f"Unknown validator '{name}'. Use validate_list to see options.",
            }

        _maintain_validator_cache(self.mod_root)
        files = _canonical_scope_files(self.mod_root, files)

        started = time.perf_counter()
        try:
            staged = _staged_files_env(self.mod_root) if staged_only else None
        except (ValueError, RuntimeError) as exc:
            result = {"ok": False, "validator": info.name, "error": str(exc)}
        else:
            if staged is not None and files is not None:
                staged_paths = set(staged.split("\n"))
                files = [path for path in files if path in staged_paths]
            if self.mode == "in_process":
                result = self._run_inprocess(
                    info, staged=staged, files=files, post_filter=post_filter, args=args
                )
            else:
                result = self._run_isolated(
                    info,
                    staged=staged,
                    files=files,
                    post_filter=post_filter,
                    args=args,
                    worker_budget=self._worker_budget.get(),
                )
        # Every attempted run is timed, failures included; the unknown-validator
        # early return above never attempts a run and carries no timing.
        result["elapsed_s"] = round(time.perf_counter() - started, 3)
        return result

    # ------------------------------------------------------------------
    # in-process mode
    # ------------------------------------------------------------------

    def _run_inprocess(
        self,
        info: ValidatorInfo,
        *,
        staged: Optional[str],
        files: Optional[builtins.list[str]],
        post_filter: bool,
        args: Optional[builtins.list[str] | tuple[str, ...]],
    ) -> dict:
        stderr_on_failure: list[str] = []
        try:
            with _temporary_staged_env(staged) if staged is not None else contextlib.nullcontext():
                payload = _collect(
                    str(self.mod_root),
                    info.module_name,
                    staged is not None,
                    files=files,
                    args=args,
                    stderr_on_failure=stderr_on_failure,
                )
        except Exception as e:
            payload = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            if stderr_on_failure:
                payload["stderr"] = stderr_on_failure[-1]
        return self._finish(info, payload, files=files, post_filter=post_filter)

    def _finish(
        self,
        info: ValidatorInfo,
        payload: dict,
        *,
        files: Optional[builtins.list[str]],
        post_filter: bool,
    ) -> dict:
        """Shared tail: turn a `_collect` payload into the filtered, summarised result."""
        if not payload.get("ok"):
            result = {"ok": False, "validator": info.name, "error": payload.get("error")}
            if "stderr" in payload:
                result["stderr"] = payload["stderr"]
            return result

        issues = payload.get("issues", [])
        if post_filter:
            kept, unattributed = _filter_by_files(
                issues,
                files,
                self._attributor(),
                folders=BARE_NAME_FOLDERS.get(info.name, ()),
                scoped=bool(payload.get("scoped")),
            )
        else:
            kept, unattributed = issues, 0
        kept, suppressed = suppress_issues(kept, self.mod_root)
        return _summarise(
            info,
            kept,
            unattributed=unattributed,
            suppressed=suppressed,
            scoped=bool(payload.get("scoped")),
        )

    # ------------------------------------------------------------------
    # isolated mode (default)
    # ------------------------------------------------------------------

    def _run_isolated(
        self,
        info: ValidatorInfo,
        *,
        staged: Optional[str],
        files: Optional[builtins.list[str]],
        post_filter: bool,
        args: Optional[builtins.list[str] | tuple[str, ...]],
        worker_budget: Optional[int] = None,
    ) -> dict:
        cmd = [
            sys.executable,
            "-m",
            "md_mcp.validators._shim",
            "--mod-root",
            str(self.mod_root),
            "--module",
            info.module_name,
        ]
        if staged is not None:
            cmd.append("--staged-only")
        for arg in args or ():
            cmd.append(f"--validator-arg={arg}")

        with tempfile.TemporaryDirectory(prefix="md-mcp-validator-") as td:
            out = Path(td) / "issues.json"
            if files is not None:
                scope = Path(td) / "files.json"
                # pi-lens-ignore: python-path-traversal
                scope.write_text(json.dumps(files), encoding="utf-8")
                cmd.extend(["--files", str(scope)])
            try:
                env = os.environ.copy()
                env["MD_MAX_WORKERS"] = str(worker_budget or _worker_override() or 1)
                if staged is not None:
                    env["MD_STAGED_FILES"] = staged
                proc = run_in_group([*cmd, "--out", str(out)], timeout=600, env=env)
            except subprocess.TimeoutExpired:
                return {
                    "ok": False,
                    "validator": info.name,
                    "error": "Validator timed out after 600s",
                }
            except Exception as e:
                return {"ok": False, "validator": info.name, "error": str(e)}

            # A validator that dies before writing the payload must surface as a
            # failure. Reporting it as zero issues reads as a clean run.
            try:
                payload = json.loads(out.read_text("utf-8"))
            except (OSError, ValueError) as e:
                return {
                    "ok": False,
                    "validator": info.name,
                    "error": (
                        f"Validator subprocess produced no result (exit {proc.returncode}): {e}"
                    ),
                    "stderr": proc.stderr.decode("utf-8", "replace")[-2000:],
                }

        return self._finish(info, payload, files=files, post_filter=post_filter)


def _worker_override() -> int | None:
    """Match the mod's positive decimal MD_MAX_WORKERS setting."""
    value = os.environ.get("MD_MAX_WORKERS", "").strip()
    if not value.isdecimal():
        return None
    try:
        return int(value) or None
    except ValueError:  # Python limits integer string length.
        return None


def _validator_cpu_budget() -> int:
    budget = min(_worker_override() or 2, max(1, (os.cpu_count() or 1) // 2))
    with contextlib.suppress(AttributeError, OSError):
        budget = max(1, min(budget, len(os.sched_getaffinity(0))))
    return budget


# Upstream passes that build repo-wide sets from plain collector calls.
_FULL_REPO_PASSES = (
    "_parse_all_ideas",
    "validate_orphaned_tooltip_keys",
    "_script_written_variables",
    "validate_duplicate_event_ids",
    "validate_namespace_mismatch",
    "validate_unused_cosmetic_tags",
    "validate_unused_cosmetic_tag_colors",
)
# Upstream passes that read repo-wide facts themselves once they know that the run is
# limited, and the extensions that they still need from the whole repo.
_SCOPE_AWARE_PASSES: dict[str, tuple[str, ...]] = {
    "validate_buildings": (),
    "validate_missing_cosmetic_tags": (),
    # A timer in this text can be the only reader of a flag.
    "_get_shared_scan": (".yml", ".gui"),
}
# Scan results that the full passes must not share with the scoped checks.
_SCAN_MEMOS = (
    "_shared_txt_memo",
    "_shared_yml_memo",
    "_txt_key_refs_memo",
    "_script_written_vars",
    "_meta_cache",
)
_SCAN_CACHE_KEYS = ("txt_files", "cosmetic_both_tags")


def _pop_all(mapping: dict[str, object], names: Iterable[str]) -> dict[str, object]:
    return {name: mapping.pop(name) for name in names if name in mapping}


def _configure_file_scope(inst, files: Optional[list[str]]) -> bool:
    if files is None:
        return False
    collector = getattr(inst, "_collect_files", None)
    if not callable(collector):
        return False
    code = getattr(collector, "__code__", None)
    if (
        code is None
        or "ignore_staged" not in code.co_varnames
        or not {"staged_only", "staged_files"}.issubset(code.co_names)
    ):
        return False
    try:
        signature = inspect.signature(collector)
    except TypeError, ValueError:
        return False

    mod_root = Path(inst.mod_path).resolve()
    normalized = [f.replace("\\", "/") for f in files]
    for file in normalized:
        relative = Path(file)
        if relative.is_absolute() or ".." in relative.parts:
            return False
        try:
            (mod_root / relative).resolve().relative_to(mod_root)
        except OSError, RuntimeError, ValueError:
            return False

    if getattr(inst, "staged_only", False):
        # Upstream may further exclude extensions or deleted paths from the Git list.
        staged_files = getattr(inst, "staged_files", None)
        accepted = set(_canonical_scope_files(mod_root, staged_files) or ())
        normalized = [path for path in normalized if path in accepted]

    in_full_pass = False
    full_extensions: tuple[str, ...] = ()

    @contextlib.contextmanager
    def limited():
        saved = getattr(inst, "staged_only", False), getattr(inst, "staged_files", None)
        inst.staged_only, inst.staged_files = True, normalized
        try:
            yield
        finally:
            inst.staged_only, inst.staged_files = saved

    def scoped_collect(*args, **kwargs):
        if in_full_pass:
            return collector(*args, **kwargs)
        try:
            bound = signature.bind_partial(*args, **kwargs)
        except TypeError:
            return collector(*args, **kwargs)
        if full_extensions and all(p.endswith(full_extensions) for p in bound.args[0]):
            bound.arguments["ignore_staged"] = True
        if bound.arguments.get("ignore_staged", False):
            return collector(*bound.args, **bound.kwargs)
        with limited():
            return collector(*args, **kwargs)

    # Scoped and full scans stay apart: a full pass never reads a scoped scan, and all
    # full passes share one scan of the repo.
    attrs = vars(inst)
    cache = getattr(inst, "_shared_cache", {})
    initial_attrs: set[str] = set()
    unscanned = {name: attrs[name] for name in _SCAN_MEMOS if name in attrs}
    full_memos: dict[str, object] = {}
    full_cache: dict[str, object] = {}

    def full(method):
        @functools.wraps(method)
        def run_full(*args, **kwargs):
            nonlocal in_full_pass, full_memos, full_cache
            if in_full_pass:
                return method(*args, **kwargs)
            # Upstream may keep scans under names that it added after this adapter was written.
            added = [k for k, v in attrs.items() if k not in initial_attrs and not callable(v)]
            scoped_memos = _pop_all(attrs, {*_SCAN_MEMOS, *added})
            scoped_cache = _pop_all(cache, _SCAN_CACHE_KEYS)
            attrs.update(unscanned | full_memos)
            cache.update(full_cache)
            in_full_pass = True
            try:
                return method(*args, **kwargs)
            finally:
                in_full_pass = False
                full_memos = _pop_all(attrs, _SCAN_MEMOS)
                full_cache = _pop_all(cache, _SCAN_CACHE_KEYS)
                attrs.update(scoped_memos)
                cache.update(scoped_cache)

        return run_full

    def scope_aware(method, extensions):
        @functools.wraps(method)
        def run_limited(*args, **kwargs):
            nonlocal full_extensions
            full_extensions = extensions
            try:
                with limited():
                    return method(*args, **kwargs)
            finally:
                full_extensions = ()

        return run_limited

    try:
        for name in _FULL_REPO_PASSES:
            method = getattr(inst, name, None)
            if callable(method):
                setattr(inst, name, full(method))
        for name, extensions in _SCOPE_AWARE_PASSES.items():
            method = getattr(inst, name, None)
            if callable(method):
                setattr(inst, name, scope_aware(method, extensions))
        inst._collect_files = scoped_collect
        initial_attrs.update(inst.__dict__)
    except AttributeError, TypeError:
        return False
    return True


def _argument_adder(module: ModuleType) -> Optional[Callable[[argparse.ArgumentParser], object]]:
    """The function that adds a validator's own options to its command line, if it has one.

    Upstream calls it `_add_extra_args`, `_extra_args` or `add_extra_args`.
    """
    for name, value in vars(module).items():
        if name.endswith("extra_args") and callable(value):
            return value
    return None


def _collect(
    mod_root: str,
    module_name: str,
    staged_only: bool,
    files: Optional[list[str]] = None,
    *,
    args: Optional[list[str] | tuple[str, ...]] = None,
    stderr_on_failure: Optional[list[str]] = None,
) -> dict:
    """Import, build, scope, and run one validator, then harvest its `_issues`.

    The only copy of that sequence: `_run_inprocess` calls it directly and the
    isolated child (`_shim.py`) calls it after the exec. Raises on any failure;
    when supplied, `stderr_on_failure` receives the captured stderr tail if
    validator execution raises.
    """
    module = _VALIDATOR_MODULES.load(Path(mod_root), (module_name,))[module_name]
    validator_cls = getattr(module, "Validator", None)
    if validator_cls is None:
        raise AttributeError(f"module {module_name} does not define `Validator`")

    # Treat stale __main__ pickle references as cache misses.
    disk_cache = getattr(module, "disk_cache", None)
    disk_cache_errors = getattr(disk_cache, "_DB_ERRORS", None)
    if (
        disk_cache is not None
        and isinstance(disk_cache_errors, tuple)
        and AttributeError not in disk_cache_errors
    ):
        disk_cache._DB_ERRORS = (*disk_cache_errors, AttributeError)

    validator_kwargs = {}
    if args:
        add_extra_args = _argument_adder(module)
        if add_extra_args is None:
            raise ValueError(f"module {module_name} does not accept validator arguments")
        parser = argparse.ArgumentParser(add_help=False)
        add_extra_args(parser)
        parsed, unknown = parser.parse_known_args(list(args))
        if unknown:
            raise ValueError(f"unsupported arguments for {module_name}: {unknown}")
        validator_kwargs = vars(parsed)

    inst = validator_cls(
        mod_path=mod_root,
        use_colors=False,
        staged_only=staged_only,
        **validator_kwargs,
    )
    scoped = _configure_file_scope(inst, files)

    # Validators chatter on stdout and some call sys.exit() mid-run; neither
    # should cost us the issues they already collected.
    buf_out, buf_err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
        try:
            inst.run_all_validations()
        except SystemExit as e:
            logger.info("validator %s called sys.exit(%s); continuing", module_name, e.code)
        except Exception:
            if stderr_on_failure is not None:
                stderr_on_failure.append(buf_err.getvalue()[-2000:])
            raise

    payload = {"ok": True, "issues": _harvest_issues(inst, module_name)}
    if scoped:
        payload["scoped"] = True
    return payload


def _harvest_issues(inst, module_name: str) -> list[dict]:
    """Reject incompatible upstream issue collections instead of reporting a clean run."""
    contract = (
        f"incompatible validator contract: `{module_name}.Validator` must expose "
        "`_issues` as an iterable of issues whose to_dict() returns a dict"
    )
    if not hasattr(inst, "_issues"):
        raise TypeError(f"{contract} (attribute `_issues` is missing)")
    issues = inst._issues
    if isinstance(issues, (str, bytes, dict)):
        raise TypeError(contract)
    try:
        items = iter(issues)
    except TypeError:
        raise TypeError(contract) from None
    collected: list[dict] = []
    for index, item in enumerate(items):
        to_dict = getattr(item, "to_dict", None)
        if not callable(to_dict):
            raise TypeError(f"{contract} (member {index} has no usable to_dict())")
        record = to_dict()
        if not isinstance(record, dict):
            raise TypeError(
                f"{contract} (member {index} to_dict() returned {type(record).__name__})"
            )
        collected.append(record)
    return collected


def _canonical_scope_files(mod_root: Path, files: Optional[list[str]]) -> Optional[list[str]]:
    """Return accepted scope spellings as mod-relative forward-slash paths."""
    if files is None:
        return None
    root = mod_root.resolve()
    canonical: list[str] = []
    for raw in files:
        text = raw.replace("\\", "/")
        candidate = Path(text)
        try:
            if not candidate.is_absolute():
                candidate = root / candidate
            rel = candidate.resolve().relative_to(root).as_posix()
        except OSError, RuntimeError, ValueError:
            canonical.append(text)
            continue
        canonical.append(rel)
    return canonical


def _filter_by_files(
    issues: list[dict],
    files: Optional[list[str]],
    attributor: IssueAttributor,
    *,
    folders: tuple[str, ...] = (),
    scoped: bool = False,
) -> tuple[list[dict], int]:
    """Post-filter issues to a file scope.

    `Issue.file` isn't uniform (mod-relative, bare basename, "", "unknown"), so
    each issue is resolved to real paths via `IssueAttributor` before the scope
    test. An issue about several files stays when any of them is in scope. Issues
    that won't resolve are counted, not guessed into scope.
    """
    if files is None:
        return issues, 0
    wanted = {os.path.normpath(f) for f in files}
    kept: list[dict] = []
    unattributed = 0
    for i in issues:
        paths = attributor.files(i, folders, files if scoped else ())
        if not paths:
            unattributed += 1
        elif any(os.path.normpath(path) in wanted for path in paths):
            kept.append(dict(i, file=paths[0]))
    return kept, unattributed


def count_severities(issues: Iterable[dict]) -> dict:
    """Per-severity issue counts; error/warning/info always present."""
    counts = {"error": 0, "warning": 0, "info": 0}
    for i in issues:
        sev = i.get("severity", "info")
        counts[sev] = counts.get(sev, 0) + 1
    return counts


def _summarise(
    info: ValidatorInfo,
    issues: list[dict],
    *,
    unattributed: int = 0,
    suppressed: int = 0,
    scoped: bool = False,
) -> dict:
    result = {
        "ok": True,
        "validator": info.name,
        "title": info.title,
        "counts": count_severities(issues),
        "issues": issues,
    }
    if unattributed:
        result["unattributed"] = unattributed
    if suppressed:
        result["suppressed"] = suppressed
        result["suppression_source"] = SUPPRESSION_SOURCE
    if scoped:
        result["scoped"] = True
    return result
