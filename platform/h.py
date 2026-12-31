"""Start the real `md-mcp serve` over stdio and run a check script against it.

The script gets `call(tool, **args)` and `res(uri)`. Each answers with a `Reply`: `.d` is the
decoded JSON (None for plain text), `.text` the raw text, `.err` the error flag, `.n` the bytes
on the wire. Paths of this machine are replaced, so answers compare across systems.
"""

import argparse
import asyncio
import hashlib
import json
import os
import pathlib
import re
import sys
import traceback
from dataclasses import dataclass
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


@dataclass
class Reply:
    d: Any
    n: int
    err: bool
    text: str

    def get(self, key, default=None):
        return self.d.get(key, default) if isinstance(self.d, dict) else default


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--cache", required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--env", action="append", default=[])
    ap.add_argument("script")
    args = ap.parse_args()
    root = str(pathlib.Path(args.root).resolve())
    # The server must cope with the system code page, so do not hand on this script's UTF-8 mode.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MD_", "HOI4_", "PYTHONUTF8"))}
    env["MD_MCP_CACHE_DIR"] = args.cache
    env.update(pair.split("=", 1) for pair in args.env)
    exe = pathlib.Path(sys.executable).parent / ("md-mcp" + (".exe" if os.name == "nt" else ""))
    params = StdioServerParameters(command=str(exe), args=["serve", "--mod-root", root], env=env)
    source = pathlib.Path(args.script).read_text(encoding="utf-8")
    body = "async def __script__():\n" + "".join("    " + line + "\n" for line in source.splitlines())
    places = [(root, "<mod>"), (root.replace("\\", "/"), "<mod>"), (root.replace("\\", "\\\\"), "<mod>")]
    places += [(p.replace(root, args.cache), "<cache>") for p, _ in places[:1]]

    def clean(text):
        for place, name in places:
            text = text.replace(place, name)
        return text

    def slashes(value):
        """The same value with every backslash turned into a slash."""
        if isinstance(value, str):
            return value.replace("\\", "/")
        if isinstance(value, list):
            return [slashes(item) for item in value]
        if isinstance(value, dict):
            return {slashes(key): slashes(item) for key, item in value.items()}
        return value

    def backslash_paths(value, found=None):
        """The strings in an answer that look like a path written with backslashes."""
        found = [] if found is None else found
        if isinstance(value, str) and re.search(r"[\w<>.-]\\[\w.-]+(\\|\.\w)", value):
            found.append(value)
        elif isinstance(value, (list, dict)):
            for item in value.values() if isinstance(value, dict) else value:
                backslash_paths(item, found)
        return found

    def digest(value):
        """A short fingerprint of an answer, without times and with one kind of slash."""
        text = json.dumps(slashes(value), ensure_ascii=False, sort_keys=True)
        text = re.sub(r'"(elapsed|duration|took|seconds|elapsed_ms|duration_s|elapsed_s)": [\d.]+', "", text)
        return hashlib.sha256(clean(text).encode()).hexdigest()[:10]

    async def run():
        with open(args.log, "w", encoding="utf-8") as log:
            async with stdio_client(params, errlog=log) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()

                    async def call(name, /, **kw):
                        result = await session.call_tool(name, kw)
                        text = "".join(getattr(c, "text", "") or "" for c in result.content)
                        size = len(text.encode())
                        text = clean(text)
                        try:
                            data = json.loads(text)
                        except ValueError:
                            data = None
                        err = bool(getattr(result, "is_error", getattr(result, "isError", False)))
                        return Reply(data, size, err, text)

                    async def res(uri):
                        try:
                            result = await session.read_resource(uri)
                        except Exception as exc:
                            return Reply(None, 0, True, clean(f"{type(exc).__name__}: {exc}"))
                        text = "".join(getattr(c, "text", "") or "" for c in result.contents)
                        return Reply(None, len(text.encode()), False, clean(text))

                    scope = {
                        "call": call, "res": res, "digest": digest, "json": json,
                        "slashes": slashes, "backslash_paths": backslash_paths, "session": session,
                        "root": pathlib.Path(root), "asyncio": asyncio, "re": re,
                    }  # fmt: skip
                    exec(compile(body, args.script, "exec"), scope)
                    try:
                        await scope["__script__"]()
                    except Exception:
                        traceback.print_exc(file=sys.stdout)

    asyncio.run(run())


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    main()
