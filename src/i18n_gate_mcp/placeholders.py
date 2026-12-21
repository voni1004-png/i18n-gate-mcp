r"""Placeholder and ICU MessageFormat extraction/validation for locale strings.

Supported syntaxes (auto-detected per string, or forced with the syntax option):
- ICU / single brace: {name}, {count, plural, one {...} other {...}}, select, selectordinal
- double brace (i18next / mustache style): {{name}}, {{ count }}
- printf: %s, %d, %1\$s, %02d, %.2f, %@
- dollar brace: ${name}
- inline HTML/markdown tags: <b>, </b>, <br/>, <0>, </0>, **bold**, [label](url)

All scanners are linear (no backtracking regexes) so hostile strings cannot trigger ReDoS.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

MAX_MESSAGE_CHARS = 20_000
MAX_ICU_DEPTH = 16

CLDR_KEYWORDS = ("zero", "one", "two", "few", "many", "other")

PLURAL_CATEGORIES: dict[str, tuple[str, ...]] = {
    "ko": ("other",), "ja": ("other",), "zh": ("other",), "vi": ("other",), "th": ("other",), "id": ("other",),
    "ms": ("other",), "lo": ("other",), "my": ("other",), "km": ("other",), "yo": ("other",),
    "en": ("one", "other"), "de": ("one", "other"), "nl": ("one", "other"), "sv": ("one", "other"),
    "da": ("one", "other"), "no": ("one", "other"), "nb": ("one", "other"), "nn": ("one", "other"),
    "fi": ("one", "other"), "et": ("one", "other"), "es": ("one", "many", "other"), "it": ("one", "many", "other"),
    "pt": ("one", "many", "other"), "ca": ("one", "many", "other"), "tr": ("one", "other"), "hu": ("one", "other"),
    "el": ("one", "other"), "bg": ("one", "other"), "hi": ("one", "other"), "bn": ("one", "other"),
    "fr": ("one", "many", "other"),
    "ru": ("one", "few", "many", "other"), "uk": ("one", "few", "many", "other"), "pl": ("one", "few", "many", "other"),
    "cs": ("one", "few", "many", "other"), "sk": ("one", "few", "many", "other"), "hr": ("one", "few", "other"),
    "sr": ("one", "few", "other"), "lt": ("one", "few", "many", "other"),
    "ar": ("zero", "one", "two", "few", "many", "other"), "he": ("one", "two", "other"), "iw": ("one", "two", "other"),
    "ro": ("one", "few", "other"), "sl": ("one", "two", "few", "other"), "ga": ("one", "two", "few", "many", "other"),
}

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.\-]*")
_PRINTF_RE = re.compile(r"%(?:(\d+)\$)?[-+#]*0*(?:[1-9]\d*)?(?:\.\d+)?(?:hh|h|ll|l|L|z|j|t)?([sdifFeEgGxXouc@])")
_DOLLAR_RE = re.compile(r"\$\{([^{}]*)\}")
_TAG_RE = re.compile(r"<(/?)([A-Za-z][A-Za-z0-9\-]*|\d+)((?:\s[^<>]*?)?)(/?)>")
_MD_LINK_RE = re.compile(r"!?\[[^\]\n]*\]\(([^)\s]*)\)")
_DOUBLE_RE = re.compile(r"\{\{[^{}]*\}\}")
_DOLLAR_MASK_RE = re.compile(r"\$\{[^{}]*\}")


@dataclass
class Finding:
    code: str
    severity: str
    message: str
    hint: str


@dataclass
class Arg:
    name: str
    kind: str  # simple | plural | selectordinal | select | number | date | time | other
    categories: list[str] = field(default_factory=list)


@dataclass
class Analysis:
    args: dict[str, Arg] = field(default_factory=dict)
    double: Counter = field(default_factory=Counter)
    printf: Counter = field(default_factory=Counter)
    dollar: Counter = field(default_factory=Counter)
    tags: Counter = field(default_factory=Counter)
    md: Counter = field(default_factory=Counter)
    findings: list[Finding] = field(default_factory=list)


def _add_arg(an: Analysis, name: str, kind: str, cats: list[str] | None = None) -> None:
    prev = an.args.get(name)
    if prev is None or (prev.kind == "simple" and kind != "simple"):
        an.args[name] = Arg(name, kind, list(cats or []))
    elif cats and not prev.categories:
        prev.categories = list(cats)


class _ICU:
    def __init__(self, s: str, an: Analysis) -> None:
        self.s = s
        self.n = len(s)
        self.an = an

    def find(self, code: str, sev: str, msg: str, hint: str) -> None:
        self.an.findings.append(Finding(code, sev, msg, hint))

    def message(self, i: int, depth: int, stop_at_brace: bool) -> int:
        s = self.s
        while i < self.n:
            c = s[i]
            if c == "'":
                i = self.apostrophe(i)
                continue
            if c == "{":
                if depth >= MAX_ICU_DEPTH:
                    self.find("I18N_E207", "error", "Placeholder nesting is too deep.", "Flatten the message.")
                    return self.n
                i = self.argument(i, depth + 1)
                continue
            if c == "}":
                if stop_at_brace:
                    return i
                self.find("I18N_E201", "error", "Unbalanced '}' without a matching '{'.", "Remove the stray brace or escape it as '}'.")
                i += 1
                continue
            i += 1
        return i

    def apostrophe(self, i: int) -> int:
        s = self.s
        if i + 1 < self.n and s[i + 1] == "'":
            return i + 2
        if i + 1 < self.n and s[i + 1] in "{}#|":
            j = i + 2
            while j < self.n:
                if s[j] == "'":
                    if j + 1 < self.n and s[j + 1] == "'":
                        j += 2
                        continue
                    return j + 1
                j += 1
            if any(ch in "{}" for ch in s[i + 2 :]):
                self.find("I18N_E208", "error", "Quoted literal started with an apostrophe is not closed, so braces after it are treated as literal text.", "Close the quoted literal with a single apostrophe, or write a literal apostrophe as ''.")
            return self.n
        return i + 1

    def skip_ws(self, i: int) -> int:
        while i < self.n and self.s[i] in " \t\r\n":
            i += 1
        return i

    def _skip_balanced(self, i: int) -> int:
        s = self.s
        d = 1
        while i < self.n and d:
            if s[i] == "'":
                i = self.apostrophe(i)
                continue
            if s[i] == "{":
                d += 1
            elif s[i] == "}":
                d -= 1
                if d == 0:
                    return i + 1
            i += 1
        return -1

    def argument(self, i: int, depth: int) -> int:
        s = self.s
        i = self.skip_ws(i + 1)
        m = _IDENT_RE.match(s, i)
        if not m:
            if i < self.n and s[i] == "}":
                self.find("I18N_E202", "error", "Empty placeholder '{}'.", "Put a variable name inside the braces.")
                return i + 1
            self.find("I18N_E202", "error", "Placeholder does not start with a valid variable name.", "Use {name} or escape a literal brace as '{'.")
            j = s.find("}", i)
            return (j + 1) if j != -1 else self.n
        name = m.group(0)
        i = self.skip_ws(m.end())
        if i >= self.n:
            self.find("I18N_E201", "error", f"Unclosed placeholder '{{{name}}}'.", "Add the missing '}'.")
            return i
        if s[i] == "}":
            _add_arg(self.an, name, "simple")
            return i + 1
        if s[i] != ",":
            self.find("I18N_E202", "error", f"Unexpected text inside placeholder '{{{name}...}}'.", "Use {name} or {name, plural, ...}.")
            j = s.find("}", i)
            return (j + 1) if j != -1 else self.n
        i = self.skip_ws(i + 1)
        m2 = _IDENT_RE.match(s, i)
        if not m2:
            self.find("I18N_E203", "error", f"Missing argument type after '{{{name},'.", "Specify plural, select, selectordinal, number, date or time.")
            j = s.find("}", i)
            return (j + 1) if j != -1 else self.n
        typ = m2.group(0)
        i = self.skip_ws(m2.end())
        if typ in ("plural", "selectordinal", "select"):
            return self.complex(i, name, typ, depth)
        if typ in ("number", "date", "time", "duration", "spellout", "ordinal"):
            _add_arg(self.an, name, typ if typ in ("number", "date", "time") else "other")
            j = self._skip_balanced(i)
            if j == -1:
                self.find("I18N_E201", "error", f"Unclosed placeholder for '{name}'.", "Add the missing '}'.")
                return self.n
            return j
        self.find("I18N_E203", "error", f"Unknown argument type '{typ[:20]}' in placeholder '{name}'.", "Use plural, select, selectordinal, number, date or time.")
        _add_arg(self.an, name, "other")
        j = self._skip_balanced(i)
        return self.n if j == -1 else j

    def complex(self, i: int, name: str, typ: str, depth: int) -> int:
        s = self.s
        cats: list[str] = []
        if i < self.n and s[i] == ",":
            i += 1
        elif i < self.n and s[i] == "}":
            self.find("I18N_E204", "error", f"{typ} argument '{name}' has no options.", "Add options such as 'other {...}'.")
            _add_arg(self.an, name, typ, cats)
            return i + 1
        else:
            self.find("I18N_E204", "error", f"Expected ',' after '{typ}' in argument '{name}'.", "Write {name, plural, one {...} other {...}}.")
        while True:
            i = self.skip_ws(i)
            if i >= self.n:
                self.find("I18N_E201", "error", f"Unclosed {typ} argument '{name}'.", "Add the missing '}'.")
                _add_arg(self.an, name, typ, cats)
                return i
            if s[i] == "}":
                break
            st = i
            while i < self.n and s[i] not in " \t\r\n{}":
                i += 1
            sel = s[st:i]
            if not sel:
                self.find("I18N_E204", "error", f"Unexpected character in {typ} argument '{name}'.", "Check option selectors.")
                i += 1
                continue
            if sel.startswith("offset:"):
                if typ == "select" or not sel[7:].isdigit():
                    self.find("I18N_E204", "error", f"Invalid offset in {typ} argument '{name}'.", "Use offset:<number> in plural/selectordinal.")
                continue
            if typ == "select":
                if not _IDENT_RE.fullmatch(sel):
                    self.find("I18N_E204", "error", f"Invalid select option '{sel[:20]}' in '{name}'.", "Select options are identifiers.")
            elif sel.startswith("="):
                if not sel[1:].lstrip("-").isdigit():
                    self.find("I18N_E204", "error", f"Invalid explicit selector '{sel[:20]}' in '{name}'.", "Use =<integer>.")
            elif sel not in CLDR_KEYWORDS:
                self.find("I18N_E205", "error", f"Invalid plural category '{sel[:20]}' in '{name}'.", "Use zero, one, two, few, many, other or =<n>.")
            if sel in cats:
                self.find("I18N_W206", "warning", f"Duplicate option '{sel[:20]}' in {typ} argument '{name}'.", "Remove the duplicate option.")
            cats.append(sel)
            i = self.skip_ws(i)
            if i >= self.n or s[i] != "{":
                self.find("I18N_E204", "error", f"Option '{sel[:20]}' of '{name}' is not followed by '{{...}}'.", "Wrap each option body in braces.")
                if i < self.n and s[i] == "}":
                    break
                continue
            i = self.message(i + 1, depth, True)
            if i >= self.n:
                self.find("I18N_E201", "error", f"Unclosed option body '{sel[:20]}' in '{name}'.", "Balance the braces.")
                _add_arg(self.an, name, typ, cats)
                return i
            i += 1
        if "other" not in cats:
            self.find("I18N_E206", "error", f"{typ} argument '{name}' has no 'other' option.", f"Every {typ} must define 'other {{...}}'.")
        _add_arg(self.an, name, typ, cats)
        return i + 1


_PCT_ENC_RE = re.compile(r"%[0-9A-Fa-f]{2}")


def _in_url(s: str, j: int) -> bool:
    k = j
    while k > 0 and not s[k - 1].isspace():
        k -= 1
    return "://" in s[k:j] or s[k:j].startswith("www.")


def _printf(s: str, an: Analysis) -> None:
    i = 0
    while True:
        j = s.find("%", i)
        if j == -1:
            return
        if s.startswith("%%", j):
            i = j + 2
            continue
        m = _PRINTF_RE.match(s, j)
        if not m:
            i = j + 1
            continue
        end = m.end()
        nxt = s[end] if end < len(s) else ""
        if nxt and nxt.isascii() and (nxt.isalnum() or nxt == "_"):
            # "%off", "%safe", "%discount": a percent sign glued to a word, not a printf specifier
            i = j + 1
            continue
        if not m.group(1) and _PCT_ENC_RE.match(s, j) and _in_url(s, j):
            i = j + 1
            continue
        key = ("%" + str(int(m.group(1))) + "$" + m.group(2)) if m.group(1) else ("%" + m.group(2))
        an.printf[key] += 1
        i = end


_DBL_OPEN_RE = re.compile(r"\{\{\s*[A-Za-z_][\w.\-]*(?:\s*,[^{}]*)?\}\}")


def _mask_spans(s: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return s
    out = list(s)
    for a, b in spans:
        for k in range(a, b):
            out[k] = " "
    return "".join(out)


def _toplevel_double_spans(s: str) -> list[tuple[int, int]]:
    """Spans of {{name}} that are i18next placeholders, i.e. not nested inside an ICU {...} argument."""
    spans: list[tuple[int, int]] = []
    depth = 0
    i = 0
    n = len(s)
    matches = {m.start(): m.end() for m in _DBL_OPEN_RE.finditer(s)}
    while i < n:
        c = s[i]
        if c == "'" and i + 1 < n and s[i + 1] in "{}":
            j = s.find("'", i + 2)
            i = n if j == -1 else j + 1
            continue
        if depth == 0 and i in matches and s.startswith("{{", i):
            spans.append((i, matches[i]))
            i = matches[i]
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            if depth > 0:
                depth -= 1
        i += 1
    return spans


def _double(s: str, an: Analysis, spans: list[tuple[int, int]] | None = None) -> None:
    """{{name}} placeholders. '{{x}' (ICU plural body starting with a nested argument) is not a double-brace opener."""
    found: list[tuple[int, int]] = []
    for m in _DBL_OPEN_RE.finditer(s):
        if spans is not None and (m.start(), m.end()) not in spans:
            continue
        found.append((m.start(), m.end()))
        inner = m.group(0)[2:-2].strip()
        if not inner or len(inner) > 100:
            an.findings.append(Finding("I18N_E202", "error", "Malformed '{{...}}' placeholder.", "Use {{name}}."))
        else:
            an.double[inner.split(",")[0].strip()] += 1
    # '{{' that opens a double-brace placeholder but never closes: followed by an identifier and no '}' at all afterwards
    i = 0
    while True:
        j = s.find("{{", i)
        if j == -1:
            break
        if not any(a <= j < b for a, b in found):
            k = j + 2
            while k < len(s) and s[k] == " ":
                k += 1
            if k < len(s) and (s[k].isalpha() or s[k] == "_") and "}" not in s[k:]:
                an.findings.append(Finding("I18N_E201", "error", "Unclosed '{{' placeholder.", "Close it with '}}'."))
        i = j + 2
    # stray '}}' not consumed by a matched pair, only meaningful when the string uses double-brace syntax
    if found:
        rest_close = 0
        pos = 0
        while True:
            j = s.find("}}", pos)
            if j == -1:
                break
            if not any(a < j + 1 and j < b for a, b in found):
                rest_close += 1
            pos = j + 2
        if rest_close:
            an.findings.append(Finding("I18N_E201", "error", "Unbalanced '}}' without a matching '{{'.", "Remove the stray braces."))


def _dollar(s: str, an: Analysis) -> None:
    for m in _DOLLAR_RE.finditer(s):
        inner = m.group(1).strip()
        if inner:
            an.dollar[inner] += 1
        else:
            an.findings.append(Finding("I18N_E202", "error", "Empty '${}' placeholder.", "Put a variable name inside."))
    if s.count("${") > len(_DOLLAR_RE.findall(s)):
        an.findings.append(Finding("I18N_E201", "error", "Unclosed '${' placeholder.", "Close it with '}'."))


def _tags(s: str, an: Analysis) -> None:
    stack: list[str] = []
    for m in _TAG_RE.finditer(s):
        closing, name, _attrs, selfclose = m.groups()
        if selfclose or name.lower() in ("br", "hr", "img", "wbr", "input"):
            an.tags[name] += 1
            continue
        if closing:
            an.tags["/" + name] += 1
            if stack and stack[-1] == name:
                stack.pop()
            elif name in stack:
                an.findings.append(Finding("I18N_W221", "warning", f"Inline tag '</{name}>' closes out of order.", "Nest inline tags properly."))
                while stack and stack[-1] != name:
                    stack.pop()
                if stack:
                    stack.pop()
            else:
                an.findings.append(Finding("I18N_E221", "error", f"Closing tag '</{name}>' has no matching opening tag.", "Balance inline tags."))
        else:
            an.tags[name] += 1
            stack.append(name)
    for name in stack:
        an.findings.append(Finding("I18N_E221", "error", f"Inline tag '<{name}>' is not closed.", "Add the matching closing tag."))
    an.md["link"] += len(_MD_LINK_RE.findall(s))
    stars = s.count("**")
    an.md["bold"] += stars // 2
    if stars % 2:
        an.findings.append(Finding("I18N_W222", "warning", "Odd number of markdown '**' markers.", "Balance bold markers."))
    ticks = s.count(chr(96))
    an.md["code"] += ticks // 2
    if ticks % 2:
        an.findings.append(Finding("I18N_W222", "warning", "Odd number of markdown backtick markers.", "Balance inline code markers."))


SYNTAXES = ("auto", "icu", "double", "printf", "dollar", "none")


def analyze(s: str, syntax: str = "auto") -> Analysis:
    an = Analysis()
    if not isinstance(s, str):
        return an
    if len(s) > MAX_MESSAGE_CHARS:
        an.findings.append(Finding("I18N_W230", "warning", f"Message longer than {MAX_MESSAGE_CHARS} characters; placeholder scan skipped.", "Split very long messages."))
        return an
    if syntax in ("auto", "icu"):
        body = s
        dbl_spans = _toplevel_double_spans(s) if syntax == "auto" else []
        if syntax == "auto":
            body = _mask_spans(s, dbl_spans)
            body = _DOLLAR_MASK_RE.sub(lambda m: " " * len(m.group(0)), body)
        if "{" in body or "}" in body:
            _ICU(body, an).message(0, 0, False)
    if syntax == "auto":
        _double(s, an, dbl_spans)
    elif syntax == "double":
        _double(s, an, None)
    if syntax in ("auto", "printf"):
        _printf(s, an)
    if syntax in ("auto", "dollar"):
        _dollar(s, an)
    if syntax != "none":
        _tags(s, an)
    return an


def placeholders_meta(an: Analysis) -> list[str]:
    out = [f"{{{k}}}" if v.kind == "simple" else f"{{{k}, {v.kind}}}" for k, v in an.args.items()]
    out += [f"{{{{{k}}}}}" for k in an.double]
    out += list(an.printf)
    out += ["${" + k + "}" for k in an.dollar]
    out += [f"<{k}>" for k in an.tags if not k.startswith("/")]
    return out


def compare(src: Analysis, tgt: Analysis, target_locale: str | None = None) -> list[Finding]:
    out: list[Finding] = list(tgt.findings)
    sa, ta = set(src.args), set(tgt.args)
    for k in sorted(sa - ta):
        out.append(Finding("I18N_E211", "error", f"Placeholder '{{{k}}}' from the source is missing in the translation.", "Keep every source placeholder unchanged in the translation."))
    for k in sorted(ta - sa):
        out.append(Finding("I18N_E212", "error", f"Placeholder '{{{k}}}' is not present in the source.", "Remove the extra placeholder or fix its name."))
    for k in sorted(sa & ta):
        a, b = src.args[k], tgt.args[k]
        if a.kind != b.kind and not (a.kind == "simple" and b.kind == "simple"):
            out.append(Finding("I18N_E213", "error", f"Placeholder '{{{k}}}' changed type from {a.kind} to {b.kind}.", "Keep the same ICU argument type."))
        if b.kind in ("plural", "selectordinal") and target_locale:
            lang = re.split(r"[-_]", target_locale.lower())[0]
            req = PLURAL_CATEGORIES.get(lang)
            if req:
                miss = [c for c in req if c not in set(b.categories)]
                if miss:
                    out.append(Finding("I18N_W214", "warning", f"{b.kind} '{k}' lacks CLDR plural categories {', '.join(miss)} for locale '{target_locale}'.", "Add the plural categories required by the target language."))
        if a.kind == "select" and b.kind == "select":
            miss = [c for c in a.categories if c not in b.categories]
            if miss:
                out.append(Finding("I18N_W215", "warning", f"select '{k}' lacks option(s) {', '.join(miss[:5])} present in the source.", "Keep all select options from the source."))
    for label, sc, tc in (
        ("{{...}}", src.double, tgt.double),
        ("printf", src.printf, tgt.printf),
        ("${...}", src.dollar, tgt.dollar),
    ):
        for k in sorted(set(sc) - set(tc)):
            out.append(Finding("I18N_E211", "error", f"{label} placeholder '{k}' from the source is missing in the translation.", "Keep every source placeholder unchanged."))
        for k in sorted(set(tc) - set(sc)):
            out.append(Finding("I18N_E212", "error", f"{label} placeholder '{k}' is not present in the source.", "Remove the extra placeholder or fix its name."))
        for k in sorted(set(sc) & set(tc)):
            if sc[k] != tc[k]:
                out.append(Finding("I18N_W216", "warning", f"Placeholder '{k}' occurs {sc[k]}x in the source but {tc[k]}x in the translation.", "Use each placeholder the same number of times."))
    for k in sorted(set(src.tags) | set(tgt.tags)):
        sc, tc = src.tags[k], tgt.tags[k]
        if tc == 0:
            out.append(Finding("I18N_E223", "error", f"Inline tag '{k}' from the source is missing in the translation.", "Preserve inline HTML/markup tags."))
        elif sc == 0:
            out.append(Finding("I18N_W224", "warning", f"Inline tag '{k}' is not present in the source.", "Check whether the extra tag is intended."))
        elif sc != tc:
            out.append(Finding("I18N_E223" if tc < sc else "I18N_W224", "error" if tc < sc else "warning", f"Inline tag '{k}' occurs {sc}x in the source but {tc}x in the translation.", "Preserve inline HTML/markup tags."))
    for k in ("link", "bold", "code"):
        if src.md[k] != tgt.md[k]:
            out.append(Finding("I18N_W225", "warning", f"Markdown {k} markers differ (source {src.md[k]}, translation {tgt.md[k]}).", "Preserve markdown formatting."))
    return out
