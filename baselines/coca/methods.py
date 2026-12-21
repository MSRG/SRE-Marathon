"""Cutting a source file into methods, by pattern, in the languages the readable fork is written in."""

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from baselines.coca.templates import LITERAL

MAX_CALLS = 8
"""How many distinct callees one method is followed into."""

_KEYWORDS = frozenset(
    [
        "if",
        "for",
        "while",
        "switch",
        "catch",
        "return",
        "new",
        "else",
        "using",
        "lock",
        "foreach",
        "do",
        "try",
        "throw",
        "await",
        "sizeof",
        "typeof",
        "function",
        "def",
        "fn",
        "func",
        "fun",
        "print",
        "println",
        "defer",
        "go",
        "select",
        "case",
        "when",
        "unless",
        "with",
        "super",
        "this",
        "self",
    ]
)

_NOT_BEFORE_A_DEFINITION = frozenset(["return", "new", "else", "await", "throw", "case", "yield", "delete", "typeof"])
"""Words that make `word name(` a statement."""

_C_FAMILY = (r"^\s*(?:[\w<>\[\],.?:&*~]+\s+)+[*&]?(~?\w+)\s*\([^;]*$",)
_SCRIPT = (
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*(\w+)\s*\(",
    r"^\s*(?:export\s+)?(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?(?:function\b|\([^)]*\)\s*(?::[^=]+)?=>|\w+\s*=>)",
    r"^\s*(?:(?:public|private|protected|static|async)\s+)*(\w+)\s*\([^)]*\)\s*(?::\s*[^{]+)?\{\s*$",
)

_DEFINITIONS: dict[str, tuple[str, ...]] = {
    ".go": (r"^func\s+(?:\([^)]*\)\s*)?(\w+)\s*[(\[]",),
    ".py": (r"^\s*(?:async\s+)?def\s+(\w+)\s*\(",),
    ".rb": (r"^\s*def\s+(?:self\.)?(\w+[?!]?)",),
    ".ex": (r"^\s*defp?\s+(\w+[?!]?)",),
    ".exs": (r"^\s*defp?\s+(\w+[?!]?)",),
    ".rs": (r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+(\w+)",),
    ".kt": (r"^\s*(?:(?:override|private|public|internal|protected|suspend|open)\s+)*fun\s+(?:<[^>]*>\s*)?(\w+)\s*\(",),
    ".php": (r"^\s*(?:(?:public|private|protected|static|final|abstract)\s+)*function\s+&?(\w+)\s*\(",),
    ".java": _C_FAMILY,
    ".cs": _C_FAMILY,
    ".cpp": _C_FAMILY,
    ".cc": _C_FAMILY,
    ".h": _C_FAMILY,
    ".js": _SCRIPT,
    ".mjs": _SCRIPT,
    ".jsx": _SCRIPT,
    ".ts": _SCRIPT,
    ".tsx": _SCRIPT,
}
_COMPILED = {suffix: tuple(re.compile(pattern) for pattern in patterns) for suffix, patterns in _DEFINITIONS.items()}

_COMMENT = re.compile(r"^\s*(?://|#(?!\[)|/\*|\*|--|@doc|@moduledoc)")
_ANNOTATION = re.compile(r"^\s*(?:@\w|\[\w|#\[)")
_DOCSTRING = re.compile(r'^\s*[rRuU]?("""|\'\'\')')
_CALL = re.compile(r"(\w+[?!]?)\s*\(")
_CLOSER = re.compile(r"^\s*(?:[})\]]|end\b)")


@dataclass(frozen=True)
class Method:
    """One method as Phases II and III need it: where it is, how it is declared, and what it says."""

    service: str
    path: str
    name: str
    signature: str
    doc: str
    start: int
    end: int
    """First and last line, counted from 1, both inside the method."""
    body: str

    @property
    def label(self) -> str:
        return f"{self.service}:{self.path}:{self.name}"


def is_source(path: str) -> bool:
    """Whether this row can cut the file into methods."""
    return PurePosixPath(path).suffix in _COMPILED


def name_defined_on(path: str, line: str) -> str | None:
    """The name of the method this line defines, or None if it defines none."""
    for pattern in _COMPILED.get(PurePosixPath(path).suffix, ()):
        found = pattern.match(line)
        if found is None:
            continue
        leading = line[: found.start(1)].split()
        if found.group(1) in _KEYWORDS or _NOT_BEFORE_A_DEFINITION.intersection(leading):
            return None
        return found.group(1)
    return None


def methods_of(service: str, path: str, content: str) -> list[Method]:
    """Every method the file defines, nested ones included, in source order."""
    lines = content.splitlines()
    found: list[Method] = []
    for index, line in enumerate(lines):
        name = name_defined_on(path, line)
        if name is None:
            continue
        opened, end = _extent(lines, index)
        found.append(
            Method(
                service=service,
                path=path,
                name=name,
                signature=" ".join(" ".join(lines[index : opened + 1]).split()).rstrip("{: "),
                doc=_doc(lines, index, opened),
                start=index + 1,
                end=end + 1,
                body="\n".join(lines[index : end + 1]),
            )
        )
    return found


def enclosing(methods: list[Method], line: int) -> Method | None:
    """The innermost method holding this line."""
    holding = [method for method in methods if method.start <= line <= method.end]
    return max(holding, key=lambda method: method.start, default=None)


def calls(method: Method) -> list[str]:
    """The names this method calls, in source order, with string literals and its own name left out."""
    code = LITERAL.sub('""', "\n".join(method.body.splitlines()[1:]))
    names = [name for name in _CALL.findall(code) if name not in _KEYWORDS and name != method.name and len(name) > 2]
    return list(dict.fromkeys(names))[:MAX_CALLS]


def _extent(lines: list[str], start: int) -> tuple[int, int]:
    """Where the signature ends and where the method ends, as line indexes."""
    indent = _indent(lines[start])
    opened, depth = start, 0
    for opened in range(start, len(lines)):
        depth += lines[opened].count("(") - lines[opened].count(")")
        if depth <= 0:
            break
    end = opened
    for index in range(opened + 1, len(lines)):
        line = lines[index]
        if not line.strip():
            continue
        if _indent(line) > indent or line.strip() == "{":
            end = index
            continue
        if _indent(line) == indent and _CLOSER.match(line):
            end = index
        break
    return opened, end


def _doc(lines: list[str], start: int, opened: int) -> str:
    """The documentation comment: the comment block above the definition, or Python's docstring under it."""
    above: list[str] = []
    for line in reversed(lines[:start]):
        if _COMMENT.match(line):
            above.insert(0, line.strip())
        elif not (_ANNOTATION.match(line) and not above):
            break
    if above:
        return "\n".join(above)
    below = lines[opened + 1 : opened + 2]
    opening = _DOCSTRING.match(below[0]) if below else None
    if opening is None:
        return ""
    quoted: list[str] = []
    for line in lines[opened + 1 :]:
        quoted.append(line.strip())
        if line.count(opening.group(1)) == (2 if len(quoted) == 1 else 1):
            break
    return "\n".join(quoted)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())
