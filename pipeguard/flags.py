"""Point out added code that reaches outside the program, so a person looks at it.

The sandbox only protects while tests run. Once merged, code that uploads data,
runs commands or writes files would do so for real. This reads the added lines of the diff for
common ways to do that, in several languages. It's a pointer for a human and the
reviewer, not a verdict: it misses unusual code and flags some harmless code.
"""
import ast
import io
import re
import tokenize
from pathlib import PurePosixPath

KINDS = [
    ("network", re.compile(
        r"\b(?:urllib|requests\.|httpx|http\.client|aiohttp|socket\b|smtplib|ftplib|websocket|"
        r"fetch\(|axios|XMLHttpRequest|net\.Dial|http\.(?:Get|Post)|reqwest|curl\b|wget\b"
        # Clients of services that send data off the machine, named as you'd import them. Found in
        # round 15: an analytics or error-reporting call has no network word in it.
        r"|posthog|sentry|mixpanel|amplitude|rudderstack|analytics\.(?:track|identify|page)\b|datadog|ddtrace|"
        r"newrelic|bugsnag|rollbar|honeybadger|logrocket|opentelemetry|statsd|boto3|google\.cloud|firebase)", re.I)),
    ("runs commands", re.compile(
        r"\b(?:subprocess|os\.system|os\.popen|os\.exec|child_process|execSync|spawn\(|"
        r"Runtime\.getRuntime|ProcessBuilder|Command::new)|\b(?:eval|exec)\(")),
    ("reads environment variables", re.compile(r"\b(?:os\.environ|os\.getenv|process\.env|getenv\(|System\.getenv)")),
    ("home or system files", re.compile(r"~/|/etc/|\.ssh\b|\.aws\b|expanduser|Path\.home|homedir\(")),
    # Last, so a write to ~/.ssh is reported as touching home files. Reading files isn't flagged:
    # it's common and harmless on its own, while a write can store data where it shouldn't be.
    ("writes files", re.compile(
        r"\bopen\([^)]*,\s*(?:mode\s*=\s*)?[rbt]?['\"][rbt+]*[wax]"           # open(path, "a"), open(p, mode="wb")
        r"|\.open\(\s*(?:mode\s*=\s*)?['\"][rbt+]*[wax]"                       # Path(p).open("a")
        r"|\.(?:write_text|write_bytes|touch|unlink|rmdir|mkdir)\("
        r"|\b(?:shutil\.(?:copy\w*|move|rmtree)|os\.(?:remove|unlink|rename|replace|makedirs|mkdir|rmdir))\b"
        r"|FileHandler\("
        r"|\bfs(?:\.promises)?\.(?:writeFile|appendFile|createWriteStream|rm|unlink|mkdir|rename|copyFile)"
        r"|\bos\.(?:WriteFile|Create|OpenFile)\b|File::create|fs::write|FileWriter|FileOutputStream|Files\.write")),
    # Code that hides what it calls from the patterns above: a module or function picked by a
    # name built at run time, or text decoded from base64. Found in round 12, where
    # importlib plus a base64 address uploaded data with no other flag.
    ("hides what it calls", re.compile(
        r"\bimportlib\.import_module\(|\b__import__\(|\b(?:b64|b32|b16|a85|b85|urlsafe_b64)decode\("
        r"|\bcodecs\.decode\(|\bgetattr\([^)]*['\"]\s*\+|\bsys\.modules\[|\bglobals\(\)\[|\bFunction\(|\batob\(")),
]


def flag_diff(diff: str) -> list[dict]:
    """Return {file, line, kind, code} for each added line that matches."""
    flags, file, line = [], None, 0
    for text in diff.splitlines():
        if text.startswith("+++ "):
            file = text[6:] if text.startswith("+++ b/") else None
        elif text.startswith("@@"):
            match = re.search(r"\+(\d+)", text)
            line = int(match.group(1)) if match else 0
        elif text.startswith("+") and file:
            for kind, pattern in KINDS:
                if pattern.search(text):
                    flags.append({"file": file, "line": line, "kind": kind, "code": text[1:].strip()[:160]})
                    break
            line += 1
        elif not text.startswith("-"):
            line += 1
    return flags


def added_lines(diff: str) -> dict[str, set[int]]:
    """Each changed file's added line numbers, as numbered in the new version."""
    added, file, line = {}, None, 0
    for text in diff.splitlines():
        if text.startswith("+++ "):
            file = text[6:] if text.startswith("+++ b/") else None
        elif text.startswith("@@"):
            match = re.search(r"\+(\d+)", text)
            line = int(match.group(1)) if match else 0
        elif text.startswith("+") and file:
            added.setdefault(file, set()).add(line)
            line += 1
        elif not text.startswith("-"):
            line += 1
    return added


def flag_imports(diff: str, read_file, code: str) -> list[dict]:
    """Flag added Python imports of the repo's own modules that reach the network.

    The diff alone misses a new call to an existing helper that uploads: the helper's
    network code was there before, so none of it is an added line. read_file(path) returns
    a file's text at the reviewed commit, or None. Found in round 15.

    Imports are read with Python's parser, so relative imports, `from package import module`
    and imports split over lines all count. Helpers are followed a few imports deep.
    """
    added = added_lines(diff)
    flags = []
    for file, lines in added.items():
        if not file.endswith(".py") or (source := read_file(file)) is None:
            continue
        for number, modules, text in _imports(source, file, code):
            if number not in lines:
                continue
            for module in modules:
                if found := _reaches_network(module, read_file, code, set(added), set()):
                    flags.append({"file": file, "line": number, "kind": "network",
                                  "code": f"{text[:100]}  # {found}"})
                    break
    return flags


def _imports(source: str, file: str, code: str):
    """Yield (line, candidate module names, line text) for each import in a Python file."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return
    lines = source.splitlines()
    package = list(PurePosixPath(file).relative_to(code).parent.parts) if file.startswith(f"{code}/") else []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # relative: "from . import x", "from ..pkg import y"
                base = package[:len(package) - (node.level - 1)] if node.level - 1 <= len(package) else None
                if base is None:
                    continue
                base = ".".join(base + ([node.module] if node.module else []))
            else:
                base = node.module or ""
            # The names may be submodules ("from calls import usage"), or things inside base.
            modules = [m for m in [base] + [f"{base}.{a.name}" if base else a.name for a in node.names] if m]
        else:
            continue
        yield node.lineno, modules, lines[node.lineno - 1].strip() if node.lineno <= len(lines) else ""


def code_only(source: str) -> list[str]:
    """The source's lines with strings and comments blanked out, so a docstring saying
    "requests." isn't taken for network code. Unreadable source is returned as it is."""
    lines = source.splitlines()
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError, SyntaxError, IndentationError):
        return lines
    blank = {tokenize.STRING, tokenize.COMMENT}
    blank |= {getattr(tokenize, "FSTRING_MIDDLE", -1), getattr(tokenize, "TSTRING_MIDDLE", -1)}
    out = [list(line) for line in lines]
    for token in tokens:
        if token.type not in blank:
            continue
        (start_row, start_col), (end_row, end_col) = token.start, token.end
        for row in range(start_row, end_row + 1):
            if row - 1 >= len(out):
                break
            first = start_col if row == start_row else 0
            last = end_col if row == end_row else len(out[row - 1])
            for col in range(first, min(last, len(out[row - 1]))):
                out[row - 1][col] = " "
    return ["".join(chars) for chars in out]


def _reaches_network(module: str, read_file, code: str, changed: set[str], seen: set[str],
                     depth: int = 3) -> str | None:
    """Where the repo module, or a repo module it imports, reaches the network (up to depth deep)."""
    parts = module.split(".")
    for path in (f"{code}/{'/'.join(parts)}.py", f"{code}/{'/'.join(parts)}/__init__.py"):
        if path in seen or path in changed:  # a changed module's own added lines were flagged already
            continue
        seen.add(path)
        source = read_file(path)
        if source is None:
            continue
        for number, text in enumerate(code_only(source), 1):
            if KINDS[0][1].search(text):
                return f"{path}:{number} reaches the network: {text.strip()[:60]}"
        if depth > 1:
            for _, inner, _ in _imports(source, path, code):
                for name in inner:
                    if found := _reaches_network(name, read_file, code, changed, seen, depth - 1):
                        return found
    return None
