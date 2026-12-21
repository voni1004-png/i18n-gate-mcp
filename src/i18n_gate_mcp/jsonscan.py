"""Order- and format-preserving JSON scanner for locale files (JSON / Flutter ARB).

Unlike json.loads the scanner keeps the raw text spans of every key and value,
so a patched file can be rewritten with its original key order, indentation,
line endings, escaping style and ARB @key metadata untouched.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MAX_DEPTH = 64
MAX_ENTRIES = 200_000


class JsonSyntaxError(ValueError):
    def __init__(self, message: str, line: int, column: int, code: str = "I18N_E101") -> None:
        super().__init__(message)
        self.message = message
        self.line = line
        self.column = column
        self.code = code


@dataclass
class Node:
    kind: str  # object | array | string | number | true | false | null
    start: int
    end: int
    value: object = None
    members: list["Member"] = field(default_factory=list)  # objects
    items: list["Node"] = field(default_factory=list)  # arrays


@dataclass
class Member:
    key: str
    key_start: int
    key_end: int
    value: Node


_WS = " \t\r\n"
_NUM_RE = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")
_ESC = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


class _Parser:
    def __init__(self, text: str) -> None:
        self.s = text
        self.n = len(text)
        self.i = 0
        self.count = 0

    def pos_lc(self, idx: int) -> tuple[int, int]:
        line = self.s.count("\n", 0, idx) + 1
        col = idx - self.s.rfind("\n", 0, idx)
        return line, col

    def err(self, msg: str, idx: int | None = None, code: str = "I18N_E101") -> JsonSyntaxError:
        line, col = self.pos_lc(self.i if idx is None else idx)
        return JsonSyntaxError(msg, line, col, code)

    def skip(self) -> None:
        s = self.s
        while self.i < self.n and s[self.i] in _WS:
            self.i += 1

    def parse(self) -> Node:
        if self.s.startswith("\ufeff"):
            self.i = 1
        self.skip()
        node = self.value(0)
        self.skip()
        if self.i != self.n:
            raise self.err("Unexpected trailing content after the JSON value.")
        return node

    def value(self, depth: int) -> Node:
        if depth > MAX_DEPTH:
            raise self.err(f"JSON nesting exceeds the depth limit ({MAX_DEPTH}).", code="I18N_S011")
        self.skip()
        if self.i >= self.n:
            raise self.err("Unexpected end of input; a value was expected.")
        c = self.s[self.i]
        if c == "{":
            return self.obj(depth)
        if c == "[":
            return self.arr(depth)
        if c == '"':
            st = self.i
            v = self.string()
            return Node("string", st, self.i, v)
        m = _NUM_RE.match(self.s, self.i)
        if m:
            st = self.i
            self.i = m.end()
            txt = m.group(0)
            num: object = float(txt) if any(ch in txt for ch in ".eE") else int(txt)
            return Node("number", st, self.i, num)
        for lit in ("true", "false", "null"):
            if self.s.startswith(lit, self.i):
                st = self.i
                self.i += len(lit)
                return Node(lit, st, self.i, {"true": True, "false": False, "null": None}[lit])
        raise self.err("Unexpected character; a JSON value was expected.")

    def string(self) -> str:
        s = self.s
        st = self.i
        self.i += 1
        out: list[str] = []
        while True:
            if self.i >= self.n:
                raise self.err("Unterminated string.", st)
            c = s[self.i]
            o = ord(c)
            if c == '"':
                self.i += 1
                return "".join(out)
            if c == "\\":
                if self.i + 1 >= self.n:
                    raise self.err("Unterminated escape sequence.", self.i)
                e = s[self.i + 1]
                if e in _ESC:
                    out.append(_ESC[e])
                    self.i += 2
                    continue
                if e == "u":
                    h = s[self.i + 2 : self.i + 6]
                    if len(h) != 4 or any(ch not in "0123456789abcdefABCDEF" for ch in h):
                        raise self.err("Invalid \\u escape.", self.i)
                    cp = int(h, 16)
                    self.i += 6
                    if 0xD800 <= cp <= 0xDBFF and s.startswith("\\u", self.i):
                        h2 = s[self.i + 2 : self.i + 6]
                        if len(h2) == 4 and all(ch in "0123456789abcdefABCDEF" for ch in h2):
                            lo = int(h2, 16)
                            if 0xDC00 <= lo <= 0xDFFF:
                                cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00)
                                self.i += 6
                    out.append(chr(cp) if not 0xD800 <= cp <= 0xDFFF else "\ufffd")
                    continue
                raise self.err("Invalid escape sequence.", self.i)
            if o < 0x20:
                raise self.err("Unescaped control character in string.", self.i)
            out.append(c)
            self.i += 1

    def obj(self, depth: int) -> Node:
        st = self.i
        self.i += 1
        node = Node("object", st, st)
        self.skip()
        if self.i < self.n and self.s[self.i] == "}":
            self.i += 1
            node.end = self.i
            return node
        while True:
            self.skip()
            if self.i >= self.n or self.s[self.i] != '"':
                raise self.err("Expected a quoted object key.")
            ks = self.i
            key = self.string()
            ke = self.i
            self.skip()
            if self.i >= self.n or self.s[self.i] != ":":
                raise self.err("Expected ':' after object key.")
            self.i += 1
            val = self.value(depth + 1)
            node.members.append(Member(key, ks, ke, val))
            self.count += 1
            if self.count > MAX_ENTRIES:
                raise self.err(f"JSON has more than {MAX_ENTRIES} entries.", code="I18N_S007")
            self.skip()
            if self.i >= self.n:
                raise self.err("Unterminated object.")
            c = self.s[self.i]
            if c == ",":
                self.i += 1
                self.skip()
                if self.i < self.n and self.s[self.i] == "}":
                    raise self.err("Trailing comma is not allowed in JSON.")
                continue
            if c == "}":
                self.i += 1
                node.end = self.i
                return node
            raise self.err("Expected ',' or '}' in object.")

    def arr(self, depth: int) -> Node:
        st = self.i
        self.i += 1
        node = Node("array", st, st)
        self.skip()
        if self.i < self.n and self.s[self.i] == "]":
            self.i += 1
            node.end = self.i
            return node
        while True:
            node.items.append(self.value(depth + 1))
            self.skip()
            if self.i >= self.n:
                raise self.err("Unterminated array.")
            c = self.s[self.i]
            if c == ",":
                self.i += 1
                self.skip()
                if self.i < self.n and self.s[self.i] == "]":
                    raise self.err("Trailing comma is not allowed in JSON.")
                continue
            if c == "]":
                self.i += 1
                node.end = self.i
                return node
            raise self.err("Expected ',' or ']' in array.")


def parse_json_text(text: str) -> Node:
    return _Parser(text).parse()


def duplicates(node: Node, prefix: str = "") -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if node.kind == "object":
        seen: set[str] = set()
        for m in node.members:
            p = f"{prefix}.{m.key}" if prefix else m.key
            if m.key in seen:
                out.append((prefix, m.key))
            seen.add(m.key)
            out.extend(duplicates(m.value, p))
    elif node.kind == "array":
        for idx, it in enumerate(node.items):
            out.extend(duplicates(it, f"{prefix}[{idx}]"))
    return out


@dataclass
class Entry:
    key: str
    value: object
    kind: str
    node: Node
    member: Member
    parent: Node
    depth: int


@dataclass
class LocaleDoc:
    text: str
    root: Node
    fmt: str
    nested: bool
    entries: dict[str, Entry]
    duplicates: list[tuple[str, str]]
    meta: dict[str, Node]
    file_meta: dict[str, object]
    bom: bool
    newline: str
    trailing_newline: bool
    indent: str
    ascii_escaped: bool


def _style(text: str) -> tuple[str, str, bool]:
    newline = "\r\n" if "\r\n" in text else "\n"
    trailing = text.endswith("\n")
    indent = "  "
    m = re.search(r"\n([ \t]+)\S", text)
    if m:
        indent = m.group(1)
    return newline, indent, trailing


def _to_py(node: Node):
    if node.kind == "object":
        d = {}
        for m in node.members:
            d[m.key] = _to_py(m.value)
        return d
    if node.kind == "array":
        return [_to_py(i) for i in node.items]
    return node.value


def _flatten(node: Node, prefix: str, out: dict[str, Entry], parent_depth: int) -> None:
    for m in node.members:
        key = f"{prefix}.{m.key}" if prefix else m.key
        if m.value.kind == "object" and m.value.members:
            _flatten(m.value, key, out, parent_depth + 1)
        elif key not in out:
            out[key] = Entry(key, _to_py(m.value), m.value.kind, m.value, m, node, parent_depth)


def load_doc(text: str, fmt: str = "auto", filename: str = "") -> LocaleDoc:
    bom = text.startswith("\ufeff")
    root = parse_json_text(text)
    if root.kind != "object":
        raise JsonSyntaxError("The top-level JSON value must be an object of locale keys.", 1, 1, "I18N_E102")
    if fmt == "auto":
        fmt = "arb" if filename.lower().endswith(".arb") or any(m.key.startswith("@") for m in root.members) else "json"
    dups = duplicates(root)
    entries: dict[str, Entry] = {}
    meta: dict[str, Node] = {}
    file_meta: dict[str, object] = {}
    nested = False
    if fmt == "arb":
        for m in root.members:
            if m.key.startswith("@@"):
                file_meta.setdefault(m.key, _to_py(m.value))
            elif m.key.startswith("@"):
                meta.setdefault(m.key[1:], m.value)
            elif m.key not in entries:
                entries[m.key] = Entry(m.key, _to_py(m.value), m.value.kind, m.value, m, root, 0)
    else:
        nested = any(m.value.kind == "object" for m in root.members)
        _flatten(root, "", entries, 0)
    newline, indent, trailing = _style(text)
    body = text[1:] if bom else text
    ascii_escaped = bool(re.search(r"\\u[0-9a-fA-F]{4}", body)) and not any(ord(ch) > 0x7E for ch in body)
    return LocaleDoc(text, root, fmt, nested, entries, dups, meta, file_meta, bom, newline, trailing, indent, ascii_escaped)


def line_of(text: str, idx: int) -> int:
    return text.count("\n", 0, idx) + 1
