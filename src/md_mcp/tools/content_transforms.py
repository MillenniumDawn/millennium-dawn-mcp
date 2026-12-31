"""In-memory adapters for upstream content maintenance transforms."""

from __future__ import annotations

import contextlib
import io
import json
import re
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Optional, cast

from ..analysis.focus_scenario import check_country
from ..util.pathing import PathAccessError, roots_for, validate_user_path
from ..util.process import package_env, run_in_group
from ..util.response import bounded_text, coerce_int, enforce_budget
from ..util.upstream_modules import UpstreamModules

_MODULES = (
    "apply_ai_path_weights",
    "logging_tool",
    "shared_utils",
    "equipment_module_slots",
    "validate_ideas",
    "ai_path_report",
)
_UPSTREAM = UpstreamModules("standardization", _MODULES)


def _load(mod_root: Path, module: str) -> ModuleType:
    return _UPSTREAM.load(mod_root, (module,))[module]


def transform_tool(
    mod_root: Path,
    submod_root: Optional[Path] = None,
    *,
    transform: str,
    content: Optional[str] = None,
    path: Optional[str] = None,
    mapping: str = "",
    tag: str = "",
    action: str = "add",
    content_type: str = "focus",
    offset: int | float | str | None = None,
) -> dict:
    """Apply one upstream transformation to `content` or the file at `path`; never writes."""
    try:
        start = None if offset is None else coerce_int(offset, name="offset", default=0)
    except ValueError as exc:
        return enforce_budget({"ok": False, "error": str(exc)})
    if (content is None) == (path is None):
        return {"ok": False, "error": "Provide exactly one of content= or path=."}
    if content is None:
        assert path is not None
        try:
            source = validate_user_path(
                path, roots_for(mod_root, None, submod_root), extensions={".txt"}, require_file=True
            )
            # Bytes, so a BOM and CRLF endings reach the transform as they are on disk.
            content = source.read_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            error = f"Invalid UTF-8 at byte {exc.start} ({exc.reason}) in {path}."
            return enforce_budget({"ok": False, "error": error})
        except (PathAccessError, OSError, RuntimeError, ValueError) as exc:
            return enforce_budget({"ok": False, "error": str(exc)})
    summary: dict = {}
    try:
        if transform == "apply_ai_path_weights":
            output, summary = _ai_path_transform(mod_root, content, mapping, tag, path)
        elif transform == "logging_tool":
            output, count = _logging_transform(mod_root, content, action, content_type)
            summary = {"action": action, "content_type": content_type, "logs_changed": count}
        else:
            return enforce_budget({"ok": False, "error": f"Unsupported transform: {transform}"})
    except Exception as exc:
        return enforce_budget({"ok": False, "error": str(exc), "transform": transform})

    return bounded_text(
        {
            "ok": True,
            "transform": transform,
            "changed": output != content,
            "summary": summary,
        },
        output,
        offset=start,
    )


def _ai_path_transform(
    mod_root: Path, content: str, mapping: str, tag: str, path: Optional[str]
) -> tuple[str, dict]:
    """Run upstream's rewrite with the checks its command line makes. Raises on a refusal."""
    tag = check_country(tag, "tag")
    for number, raw in enumerate(mapping.splitlines(), start=1):
        words = raw.split("#", 1)[0].split()
        if len(words) == 1:
            raise ValueError(f"mapping line {number}: '{words[0]}' needs a value")
    module = _load(mod_root, "apply_ai_path_weights")
    if path is not None and any(
        marker in Path(path).name for marker in getattr(module, "SHARED_MARKERS", ())
    ):
        raise ValueError(f"{path} is a shared focus file. AI paths belong to one country's focuses")
    parsed = module.parse_mapping(mapping)
    if not parsed.assignments:
        raise ValueError("mapping names no focus")
    lines, notes = module.apply(content.splitlines(keepends=True), parsed, tag)
    # Upstream replaces only modifiers that name this tag, so a wrong tag keeps the old ones.
    active_mapping = re.sub(r"#.*", "", mapping)
    if not re.search(rf"\b{tag}_", "\n".join((active_mapping, *notes)), re.IGNORECASE):
        raise ValueError(f"tag {tag} fits no focus, group or path modifier of this mapping")
    if module.apply(lines, parsed, tag)[0] != lines:
        raise ValueError(
            "a second run would change the result again. Name group triggers "
            f"{tag}_ai_..._path or {tag}_..._FOCUS_PATH, or upstream does not know them"
        )
    output = "".join(lines)
    if "\r\n" in content:  # upstream ends the lines it writes with LF
        output = re.sub(r"(?<!\r)\n", "\r\n", output)
    note_sample = notes[:20]
    return output, {
        "target_focuses": len(parsed.assignments),
        "notes_count": len(notes),
        "notes_sample": [note[:240] for note in note_sample],
        "notes_truncated": len(notes) > len(note_sample)
        or any(len(note) > 240 for note in note_sample),
    }


def _logging_transform(mod_root: Path, content: str, action: str, content_type: str):
    """Run upstream logging code in a child with virtual file hooks."""
    env = package_env()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    code = (
        "from md_mcp.tools.content_transforms import _logging_child_main; "
        "raise SystemExit(_logging_child_main())"
    )
    result = run_in_group(
        [sys.executable, "-c", code],
        timeout=30,
        text=True,
        encoding="utf-8",
        env=env,
        input=json.dumps(
            {
                "mod_root": str(mod_root),
                "content": content,
                "action": action,
                "content_type": content_type,
            }
        ),
    )
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"logging_tool child returned invalid output (exit {result.returncode}): "
            f"{result.stderr[-1000:]}"
        ) from exc
    if result.returncode or not payload.get("ok"):
        raise RuntimeError(payload.get("error", "logging_tool child failed"))
    return payload["txt"], payload["count"]


def _logging_child_main() -> int:
    """Child entrypoint; upstream paths and output streams are virtualized."""
    try:
        request = json.load(sys.stdin)
        with contextlib.redirect_stdout(io.StringIO()):
            txt, count = _logging_transform_virtual(
                Path(request["mod_root"]),
                request["content"],
                request["action"],
                request["content_type"],
            )
        payload = {"ok": True, "txt": txt, "count": count}
        code = 0
    except Exception as exc:
        payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        code = 1
    print(json.dumps(payload))
    return code


def _logging_transform_virtual(mod_root: Path, content: str, action: str, content_type: str):
    """Call the upstream file entrypoint with virtual reads and captured writes."""
    module = cast(Any, _load(mod_root, "logging_tool"))
    shared = cast(Any, _load(mod_root, "shared_utils"))
    entrypoints = {
        "focus": (module.focus_add, module.focus_remove, "common/national_focus/test.txt"),
        "event": (module.event_add, module.event_remove, "events/test.txt"),
        "idea": (module.idea_add, module.idea_remove, "common/ideas/test.txt"),
        "decision": (module.decision_add, module.decision_remove, "common/decisions/test.txt"),
        "technology": (
            module.tech_add,
            module.tech_remove,
            "common/technologies/test.txt",
        ),
    }
    if action not in {"add", "remove"}:
        raise ValueError("action must be 'add' or 'remove'")
    if content_type not in entrypoints:
        raise ValueError("content_type must be focus, event, idea, decision, or technology")
    add, remove, relative_path = entrypoints[content_type]
    filename = Path(relative_path).name
    virtual_path = f"<md-mcp-content:{content_type}>"
    source_bytes = content.encode("utf-8")
    size = len(source_bytes)
    written: list[bytes] = []
    original_open = module.open

    class VirtualPath:
        def __init__(self, path):
            self.path = str(path)

        def exists(self):
            return self.path == virtual_path

        def read_bytes(self):
            if self.path != virtual_path:
                raise OSError(f"unexpected logging_tool path: {self.path}")
            return source_bytes

    def capture_atomic_write(path, data):
        if str(path) != virtual_path:
            raise OSError(f"unexpected logging_tool output path: {path}")
        written.append(data)

    def virtual_open(path, mode="r", *args, **kwargs):
        if path != virtual_path:
            raise OSError(f"unexpected logging_tool path: {path}")
        if "w" in mode:
            return original_open(path, mode, *args, **kwargs)
        encoding = kwargs.get("encoding", "utf-8") or "utf-8"
        return io.TextIOWrapper(io.BytesIO(source_bytes), encoding=encoding, newline=None)

    previous_logger = {
        name: getattr(module, name, None) for name in ("_iter_directory_paths", "open", "os")
    }
    present_logger = {name: hasattr(module, name) for name in previous_logger}
    previous_shared = {
        name: getattr(shared, name, None)
        for name in ("Path", "_reject_symlink_path", "atomic_write_bytes")
    }
    try:
        replacements = {
            "_iter_directory_paths": lambda _root, *_parts: iter([(filename, virtual_path)]),
            "open": virtual_open,
            "os": SimpleNamespace(path=SimpleNamespace(getsize=lambda _path: size)),
        }
        for name, replacement in replacements.items():
            setattr(module, name, replacement)
        shared_replacements = {
            "Path": VirtualPath,
            "_reject_symlink_path": lambda _path: None,
            "atomic_write_bytes": capture_atomic_write,
        }
        for name, replacement in shared_replacements.items():
            setattr(shared, name, replacement)
        changed = (add if action == "add" else remove)("<virtual-mod-root>")
    finally:
        for name, value in previous_logger.items():
            if present_logger[name]:
                setattr(module, name, value)
            else:
                delattr(module, name)
        for name, value in previous_shared.items():
            setattr(shared, name, value)
    return (written[-1].decode("utf-8") if written else content), changed
