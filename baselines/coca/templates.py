"""Log templates: restoring them from source lines, and the paper's Algorithm 1 over a prefix tree."""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import combinations

WILDCARD = "<*>"

MIN_STATIC_CHARACTERS = 6
MIN_STATIC_TOKENS = 2
"""Below either, a template would claim lines it never printed."""

MAX_APPENDS = 3
"""How many appends to one message variable are restored."""

APPEND_WINDOW = 12
"""How many lines after a statement are read for appends to its variable."""

_TOKEN = re.compile(r"<\*>|\w+|[^\w\s]")

LITERAL = re.compile(r'"((?:[^"\\]|\\.)*)"|\'((?:[^\'\\]|\\.)*)\'|`((?:[^`\\]|\\.)*)`')

_PLACEHOLDER = re.compile(
    r"%[-+#0]*\d*(?:\.\d+)?[a-zA-Z]"
    r"|[$#]\{[^}]*\}"
    r"|\{[^{}]*\}"
    r"|\$\w+"
)

_JOIN = r"(?:\+|<<|\.\.|<>|\.(?=\s|\$))"
"""What concatenates strings in the languages the fork is written in."""

JOIN_LOOKBEHIND = 80
"""How far before a literal a value joined onto it is looked for."""

_JOINED_DIRECTLY = re.compile(rf"^\s*{_JOIN}\s*$")
_JOINED_AROUND_A_VALUE = re.compile(rf"^\s*{_JOIN}.*{_JOIN}\s*$")
_VALUE_THEN_JOIN = re.compile(rf"\w[\w.()\[\]]*\s*{_JOIN}\s*$")
_JOIN_THEN_VALUE = re.compile(rf"^\s*{_JOIN}\s*\S")
_ESCAPE = re.compile(r"\\[nrt]")


def tokenize(text: str) -> list[str]:
    """Words, the wildcard, and each punctuation mark on its own, with a run of wildcards as one."""
    tokens: list[str] = []
    for token in _TOKEN.findall(text):
        if token != WILDCARD or tokens[-1:] != [WILDCARD]:
            tokens.append(token)
    return tokens


def static_characters(template: str) -> int:
    return sum(len(token) for token in tokenize(template) if token != WILDCARD)


@dataclass
class _Node:
    children: dict[str, "_Node"] = field(default_factory=dict)
    template: str | None = None
    """The template that ends here."""


@dataclass
class TemplateTree:
    """A prefix tree over template tokens."""

    root: _Node = field(default_factory=_Node)

    @classmethod
    def of(cls, templates: Sequence[str]) -> "TemplateTree":
        tree = cls()
        for template in templates:
            tree.add(template)
        return tree

    def add(self, template: str) -> None:
        node = self.root
        for token in tokenize(template):
            node = node.children.setdefault(token, _Node())
        node.template = template


def match(tree: TemplateTree, message: str) -> str | None:
    """Algorithm 1: the template that produced this message, or None if no template can."""
    return _most_static(_matches(tree, tokenize(message), whole=True))


def match_enveloped(tree: TemplateTree, message: str) -> str | None:
    """Algorithm 1 over a line that carries more than its message, begun at every token of it."""
    words = tokenize(message)
    found = [template for start in range(len(words)) for template in _matches(tree, words[start:], whole=False)]
    return _most_static(found)


def _matches(tree: TemplateTree, words: list[str], *, whole: bool) -> list[str]:
    results: list[str] = []
    _walk(tree.root, words, 0, whole, results, set())
    return results


def _walk(node: _Node, words: list[str], at: int, whole: bool, results: list[str], seen: set[tuple[int, int]]) -> None:
    if (id(node), at) in seen:
        return
    seen.add((id(node), at))
    wildcard = node.children.get(WILDCARD)
    if node.template is not None and (at == len(words) or not whole):
        results.append(node.template)
    if at == len(words):
        if wildcard is not None and wildcard.template is not None:
            results.append(wildcard.template)
        return
    if words[at] in node.children:
        _walk(node.children[words[at]], words, at + 1, whole, results, seen)
    if wildcard is None:
        return
    if wildcard.template is not None:
        results.append(wildcard.template)
    for resume in range(at, len(words)):
        if words[resume] in wildcard.children:
            _walk(wildcard, words, resume, whole, results, seen)


def _most_static(results: list[str]) -> str | None:
    """The paper's tie-break, and then alphabetical order, so the same input gives the same answer."""
    return max(results, key=lambda template: (static_characters(template), template), default=None)


def restore(lines: Sequence[str], at: int, anchor: str) -> list[str]:
    """The templates the statement on `lines[at]` can print, where its literal contains `anchor`."""
    base = _template_of(lines[at], anchor)
    static = [token for token in tokenize(base or "") if token != WILDCARD]
    if len(static) < MIN_STATIC_TOKENS or sum(map(len, static)) < MIN_STATIC_CHARACTERS:
        return []
    appends = _appends(lines, at)
    return [_tidy(base + "".join(chosen)) for size in range(len(appends) + 1) for chosen in combinations(appends, size)]


def _appends(lines: Sequence[str], at: int) -> list[str]:
    """What later lines append to the variable this statement's message is assigned to."""
    assigned = re.match(r"\s*(?:[\w<>\[\],.]+\s+)*(\w+)\s*:?=(?!=)", lines[at])
    if assigned is None and at > 0:
        # The literal is an argument on its own line, below `String msg = String.format(`.
        assigned = re.match(r"\s*(?:[\w<>\[\],.]+\s+)*(\w+)\s*:?=(?!=).*\($", lines[at - 1])
    if assigned is None:
        return []
    append = re.compile(rf"\s*{re.escape(assigned.group(1))}\s*(?:\+=|\.=|<<)\s*(.+)$")
    appends: list[str] = []
    for line in lines[at + 1 : at + 1 + APPEND_WINDOW]:
        appended = append.match(line)
        template = _template_of(appended.group(1), None) if appended else None
        if template is not None and len(appends) < MAX_APPENDS:
            appends.append(template)
    return appends


def _template_of(source: str, anchor: str | None) -> str | None:
    """One source expression as a template: its literals, joined through whatever concatenates them."""
    literals = list(LITERAL.finditer(source))
    holding = [
        index
        for index, literal in enumerate(literals)
        if anchor is None or anchor.casefold() in _text(literal).casefold()
    ]
    if not holding:
        return None
    first = last = holding[0]
    pieces = [_with_wildcards(_text(literals[first]))]
    while first > 0 and (joint := _joint(source[literals[first - 1].end() : literals[first].start()])) is not None:
        first -= 1
        pieces[:0] = [_with_wildcards(_text(literals[first])), joint]
    while last + 1 < len(literals) and (
        (joint := _joint(source[literals[last].end() : literals[last + 1].start()])) is not None
    ):
        last += 1
        pieces += [joint, _with_wildcards(_text(literals[last]))]
    if _VALUE_THEN_JOIN.search(source[max(0, literals[first].start() - JOIN_LOOKBEHIND) : literals[first].start()]):
        pieces.insert(0, WILDCARD)
    if _JOIN_THEN_VALUE.match(source[literals[last].end() :]):
        pieces.append(WILDCARD)
    return "".join(pieces)


def _joint(gap: str) -> str | None:
    """What stands between two literals in the printed message, or None if they are not concatenated."""
    if _JOINED_DIRECTLY.match(gap):
        return ""
    return WILDCARD if _JOINED_AROUND_A_VALUE.match(gap) else None


def _text(literal: re.Match) -> str:
    return next(group for group in literal.groups() if group is not None)


def _with_wildcards(literal: str) -> str:
    return _PLACEHOLDER.sub(WILDCARD, _ESCAPE.sub(" ", literal).replace("\\", ""))


def _tidy(template: str) -> str:
    return " ".join(template.split())
