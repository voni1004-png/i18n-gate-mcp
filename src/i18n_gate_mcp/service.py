"""Shared loading helpers and the 5 i18n-gate tool implementations."""

from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from pathlib import Path

from . import placeholders as ph
from .jsonscan import Entry, JsonSyntaxError, LocaleDoc, Node, line_of, load_doc, parse_json_text
from .security import (
    SecurityError,
    atomic_write_bytes,
    get_max_file_bytes,
    relative_display,
    resolve_dir,
    resolve_input_file,
    resolve_output_file,
    safe_read_bytes,
)

SCHEMA_VERSION = "1.0.0"
DEFAULT_LIMIT = 20
VERBOSE_LIMIT = 200
MAX_TARGETS = 50
LOCALE_EXTS = (".json", ".arb")
GLOSSARY_MAX_BYTES = 1024 * 1024
PATCH_MAX_KEYS = 5000

_LOCALE_RE = re.compile(r"(?:^|[._\-])([a-z]{2,3}(?:[._\-][A-Za-z]{2,4})?(?:[._\-][A-Za-z]{2,4})?)$")


class InputError(ValueError):
    def __init__(self, code: str, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


# ---------------------------------------------------------------- envelope

def issue(code: str, severity: str, file: str | None, key: str | None, line: int | None, message: str, hint: str, locale: str | None = None) -> dict:
    loc = {"file": file, "key": key, "line": line}
    if locale is not None:
        loc["locale"] = locale
    return {"code": code, "severity": severity, "location": loc, "message": message, "fix_hint": hint}


def error_envelope(tool: str, code: str, message: str, hint: str = "") -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "ok": False,
        "tool": tool,
        "status": "FAIL",
        "summary": {"headline": message, "counts": {"error_count": 1, "warning_count": 0}},
        "issues": [issue(code, "error", None, None, None, message, hint or "Check the path, allowed directories and input options.")],
        "data": {},
        "next_action": hint or "Fix the reported input problem and call the tool again.",
        "truncated": False,
    }


def run_guarded(tool: str, fn, **kw) -> dict:
    try:
        return fn(**kw)
    except SecurityError as e:
        return error_envelope(tool, e.code, e.message, e.hint)
    except InputError as e:
        return error_envelope(tool, e.code, e.message, e.hint)
    except RecursionError:
        return error_envelope(tool, "I18N_S011", "Input nesting is too deep to process safely.")
    except Exception:
        return error_envelope(tool, "I18N_E999", "Internal error while processing the request.")


_LIST_KEYS_BIG = {"keys", "missing_keys", "items"}


def envelope(tool: str, issues: list[dict], summary: dict, data: dict, next_action: str, strict: bool = False, verbose: bool = False, max_issues: int | None = None) -> dict:
    has_err = any(i["severity"] == "error" for i in issues)
    has_warn = any(i["severity"] == "warning" for i in issues)
    status = "FAIL" if has_err or (strict and has_warn) else ("WARN" if has_warn else "PASS")
    lim = VERBOSE_LIMIT if verbose else DEFAULT_LIMIT
    if isinstance(max_issues, int) and not isinstance(max_issues, bool) and max_issues > 0:
        lim = min(lim, max_issues)
    truncated = False
    out_issues = issues
    if len(issues) > lim:
        out_issues = issues[:lim]
        truncated = True
    data = dict(data)
    for k, v in list(data.items()):
        if k == "targets" and isinstance(v, list):
            new_t = []
            for t in v:
                if isinstance(t, dict) and isinstance(t.get("missing_keys"), list) and len(t["missing_keys"]) > lim:
                    t = dict(t)
                    t["missing_keys"] = t["missing_keys"][:lim]
                    t["missing_keys_truncated"] = True
                    truncated = True
                new_t.append(t)
            data[k] = new_t
            continue
        cap = max(lim, 200) if k in _LIST_KEYS_BIG else lim
        if isinstance(v, list) and len(v) > cap:
            data[k] = v[:cap]
            truncated = True
    counts = summary.setdefault("counts", {})
    counts.setdefault("error_count", sum(1 for i in issues if i["severity"] == "error"))
    counts.setdefault("warning_count", sum(1 for i in issues if i["severity"] == "warning"))
    counts.setdefault("issue_count_total", len(issues))
    return {
        "schema_version": SCHEMA_VERSION,
        "ok": status != "FAIL",
        "tool": tool,
        "status": status,
        "summary": summary,
        "issues": out_issues,
        "data": data,
        "next_action": next_action,
        "truncated": truncated,
    }


# ---------------------------------------------------------------- loading

class Loaded:
    def __init__(self, path: Path, name: str, doc: LocaleDoc | None, raw: bytes, error: dict | None, locale: str | None) -> None:
        self.path = path
        self.name = name
        self.doc = doc
        self.raw = raw
        self.error = error
        self.locale = locale


_ISO_LANGS = frozenset(
    "aa ab af ak am ar an as av ae ay az ba bm be bn bi bo bs ca ce ch cv kw co cr cs cu cy da de dv dz el en eo es et eu ee "
    "fa ff fi fj fo fr fy ga gd gl gn gu gv ha he hi ho hr ht hu hy hz ig id ie ii ik io is it iu ja jv ka kg ki kj kk kl km kn "
    "ko kr ks ku kv la lb lg li ln lo lt lu lv mg mh mi mk ml mn mr ms mt my na nb nd ne ng nl nn no nr nv ny oc oj om or os pa "
    "pi pl ps pt qu rm rn ro ru rw sa sc sd se sg si sk sl sm sn so sq sr ss st su sv sw ta te tg th ti tk tl tn to tr ts tt tw "
    "ty ug uk ur uz ve vi vo wa wo xh yi yo za zh zu".split()
)
_LOCALE_TOKEN_RE = re.compile(r"^([A-Za-z]{2,3})(?:[-_]([A-Za-z]{4}))?(?:[-_]([A-Za-z]{2}|\d{3}))?$")


def _locale_token(tok: str) -> str | None:
    m = _LOCALE_TOKEN_RE.match(tok)
    if not m or m.group(1).lower() not in _ISO_LANGS:
        return None
    return tok.replace("_", "-")


def locale_from_name(name: str, parent: str = "") -> str | None:
    stem = name
    for ext in LOCALE_EXTS:
        if stem.lower().endswith(ext):
            stem = stem[: -len(ext)]
            break
    whole = _locale_token(stem)
    if whole:
        return whole
    # suffix style: app_en, messages-ko-KR
    parts = re.split(r"[._-]", stem)
    for k in range(1, len(parts)):
        cand = "-".join(parts[k:])
        tok = _locale_token(cand)
        if tok:
            return tok
    # directory style: locales/ko/common.json, l10n/pt_BR/app.arb
    if parent:
        tok = _locale_token(parent)
        if tok:
            return tok
    return None


def _check_ext(name: str, fmt: str) -> None:
    low = name.lower()
    if not low.endswith(LOCALE_EXTS):
        raise InputError("I18N_E003", f"File '{name}' is not a .json or .arb locale file.", "v0.1.0 supports JSON and Flutter ARB only; YAML/PO/XLIFF are planned for v0.2.")


def load_locale(raw_path: object, fmt: str = "auto") -> Loaded:
    if fmt not in ("auto", "json", "arb"):
        raise InputError("I18N_E002", "format must be auto, json or arb.")
    p = resolve_input_file(raw_path)
    name = relative_display(p)
    _check_ext(p.name, fmt)
    raw = safe_read_bytes(p)
    try:
        text = raw.decode("utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8")
        if raw.startswith(b"\xef\xbb\xbf"):
            text = "\ufeff" + text
    except UnicodeDecodeError:
        err = issue("I18N_E104", "error", name, None, None, "File is not valid UTF-8.", "Save locale files as UTF-8.")
        return Loaded(p, name, None, raw, err, locale_from_name(p.name, p.parent.name))
    if "\x00" in text:
        err = issue("I18N_E104", "error", name, None, None, "File contains NUL bytes (possibly UTF-16).", "Save locale files as UTF-8.")
        return Loaded(p, name, None, raw, err, locale_from_name(p.name, p.parent.name))
    try:
        doc = load_doc(text, fmt, p.name)
    except JsonSyntaxError as e:
        err = issue(e.code, "error", name, None, e.line, f"JSON syntax error at line {e.line}, column {e.column}: {e.message}", "Fix the JSON syntax and retry.")
        return Loaded(p, name, None, raw, err, locale_from_name(p.name, p.parent.name))
    loc = locale_from_name(p.name, p.parent.name)
    if doc.fmt == "arb" and isinstance(doc.file_meta.get("@@locale"), str):
        loc = doc.file_meta["@@locale"]
    return Loaded(p, name, doc, raw, None, loc)


def _as_list(v: object, what: str) -> list[str]:
    if isinstance(v, str):
        return [v]
    if isinstance(v, (list, tuple)) and all(isinstance(x, str) for x in v):
        return list(v)
    raise InputError("I18N_E002", f"{what} must be a path string or a list of path strings.")


def resolve_targets(target_paths: object, fmt: str, source: Path | None = None) -> list[str]:
    items = _as_list(target_paths, "target_paths")
    out: list[str] = []
    for it in items:
        # directory expansion
        try:
            d = resolve_dir(it)
        except SecurityError as e:
            if e.code != "I18N_E001":
                raise
            d = None
        except Exception:
            d = None
        if d is not None:
            for child in sorted(d.iterdir()):
                if child.name.lower().endswith(LOCALE_EXTS) and child.is_file():
                    if source is not None and os.path.realpath(child) == os.path.realpath(source):
                        continue
                    out.append(str(child))
        else:
            out.append(it)
    seen: list[str] = []
    for x in out:
        if x not in seen:
            seen.append(x)
    if not seen:
        raise InputError("I18N_E002", "No target locale files were found.", "Pass target file paths or a directory containing .json/.arb files.")
    if len(seen) > MAX_TARGETS:
        raise InputError("I18N_E002", f"Too many target files ({len(seen)} > {MAX_TARGETS}).", "Split the request into smaller batches.")
    return seen


def _kind_label(kind: str) -> str:
    return {"true": "boolean", "false": "boolean", "null": "null"}.get(kind, kind)


def _is_empty(e: Entry) -> bool:
    return e.kind == "string" and (e.value.strip() == "")


_LETTER_RE = re.compile(r"[^\W\d_]", re.UNICODE)


_STRIP_PH_RE = re.compile(r"\{\{[^{}]*\}\}|\$\{[^{}]*\}|\{[^{}]*\}|%(?:\d+\$)?[-+#]*0*(?:[1-9]\d*)?(?:\.\d+)?[sdifFeEgGxXouc@]|<[^<>]*>")


def _strip_placeholders(src: str) -> str:
    s = src
    for _ in range(6):  # nested ICU bodies
        prev = s
        s = _STRIP_PH_RE.sub(" ", s)
        s = s.replace("{", " ").replace("}", " ")
        if s == prev:
            break
    return s


def _copy_candidate(src: str) -> bool:
    if len(src) > 20_000:
        return False
    s = _strip_placeholders(src).strip()
    if len(s) < 4:
        return False
    letters = _LETTER_RE.findall(s)
    if len(letters) < 3:
        return False
    words = re.findall(r"[^\W\d_]+", s)
    # single token that looks like a brand/identifier: ALLCAPS, has digits, or camelCase/internal caps
    if len(words) == 1:
        w = words[0]
        if w.isupper() or any(ch.isdigit() for ch in s) or any(ch.isupper() for ch in w[1:]):
            return False
        if re.search(r"[._\-/]", s) and " " not in s:
            return False  # key-like / url-like / file-like token
    if re.match(r"^(https?://|www\.)", s) or ("@" in s and " " not in s):
        return False
    if re.fullmatch(r"\s*[\{\[]?\s*[\w.\-]+\s*[\}\]]?\s*", s) and ("{" in s or "%" in s):
        return False  # placeholder-only strings
    return True


def _norm_text(s: str) -> str:
    return unicodedata.normalize("NFC", " ".join(s.split()))


def _same_language(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return re.split(r"[-_]", a.lower())[0] == re.split(r"[-_]", b.lower())[0]


# ---------------------------------------------------------------- audit

def _doc_level_issues(ld: Loaded) -> list[dict]:
    out: list[dict] = []
    if ld.error:
        return [ld.error]
    doc = ld.doc
    assert doc is not None
    for prefix, key in doc.duplicates:
        full = f"{prefix}.{key}" if prefix else key
        out.append(issue("I18N_E107", "error", ld.name, full, None, f"Duplicate key '{key}' in the same object; JSON parsers keep only one occurrence.", "Remove or merge the duplicate key."))
    if doc.fmt == "arb":
        for k in doc.meta:
            if k not in doc.entries:
                out.append(issue("I18N_W112", "warning", ld.name, "@" + k, None, f"ARB metadata '@{k}' has no matching message key '{k}'.", "Remove the orphan metadata or restore the message."))
        for k, e in doc.entries.items():
            if e.kind != "string":
                out.append(issue("I18N_E106", "error", ld.name, k, line_of(doc.text, e.node.start), f"ARB message '{k}' must be a string, got {_kind_label(e.kind)}.", "Use a string value."))
    else:
        for k, e in doc.entries.items():
            if e.kind == "object":
                out.append(issue("I18N_W113", "warning", ld.name, k, line_of(doc.text, e.node.start), f"Key '{k}' is an empty object.", "Remove it or add translations."))
    return out


def i18n_audit_locales(source_path: str, target_paths, format: str = "auto", check_untranslated: bool = True, untranslated_severity: str = "warning", ignore_keys: list[str] | None = None, brand_terms: list[str] | None = None, strict: bool = False, verbose: bool = False, max_issues: int | None = None) -> dict:
    tool = "i18n_audit_locales"
    if untranslated_severity not in ("warning", "error", "off"):
        raise InputError("I18N_E002", "untranslated_severity must be warning, error or off.")
    ign = set(ignore_keys or [])
    if not all(isinstance(x, str) for x in ign):
        raise InputError("I18N_E002", "ignore_keys must be a list of strings.")
    brands = {_norm_text(b) for b in (brand_terms or []) if isinstance(b, str)}
    src = load_locale(source_path, format)
    targets = resolve_targets(target_paths, format, src.path)
    issues: list[dict] = []
    for i in _doc_level_issues(src):
        issues.append(i)
    per_locale: list[dict] = []
    src_doc = src.doc
    src_keys = {k: e for k, e in (src_doc.entries.items() if src_doc else []) if k not in ign}
    for tp in targets:
        tl = load_locale(tp, format)
        tinfo = {"file": tl.name, "locale": tl.locale, "format": tl.doc.fmt if tl.doc else None}
        tissues = _doc_level_issues(tl)
        if src_doc is None or tl.doc is None:
            issues.extend(tissues)
            tinfo.update({"status": "FAIL", "missing": None})
            per_locale.append(tinfo)
            continue
        td = tl.doc
        tkeys = {k: e for k, e in td.entries.items() if k not in ign}
        missing = [k for k in src_keys if k not in tkeys]
        orphan = [k for k in tkeys if k not in src_keys]
        empty = 0
        mism = 0
        untrans = 0
        struct = 0
        for k in missing:
            se = src_keys[k]
            # structure mismatch: target has the parent as a string or a child prefix
            tissues.append(issue("I18N_E103", "error", tl.name, k, None, f"Key '{k}' exists in the source locale but is missing in this target.", "Translate and add this key (see i18n_extract_missing).", tl.locale))
        for k in orphan:
            tissues.append(issue("I18N_W108", "warning", tl.name, k, line_of(td.text, tkeys[k].member.key_start), f"Key '{k}' exists in the target but not in the source locale (orphan key).", "Remove the obsolete key or add it to the source locale.", tl.locale))
        for k, se in src_keys.items():
            te = tkeys.get(k)
            if te is None:
                continue
            if se.kind == "string" and te.kind != "string":
                mism += 1
                code = "I18N_E109" if (se.kind == "object") != (te.kind == "object") else "I18N_E106"
                tissues.append(issue(code, "error", tl.name, k, line_of(td.text, te.node.start), f"Type mismatch for '{k}': source is string, target is {_kind_label(te.kind)}.", "Use a string translation.", tl.locale))
                continue
            if se.kind != "string":
                if se.kind != te.kind and not ({se.kind, te.kind} <= {"true", "false"}):
                    mism += 1
                    tissues.append(issue("I18N_E106", "error", tl.name, k, line_of(td.text, te.node.start), f"Type mismatch for '{k}': source is {_kind_label(se.kind)}, target is {_kind_label(te.kind)}.", "Keep the same value type as the source.", tl.locale))
                continue
            if _is_empty(te) and not _is_empty(se):
                empty += 1
                tissues.append(issue("I18N_E105", "error", tl.name, k, line_of(td.text, te.node.start), f"Value of '{k}' is empty or whitespace-only.", "Provide a translation or remove the key.", tl.locale))
                continue
            if check_untranslated and untranslated_severity != "off" and not _same_language(src.locale, tl.locale):
                if _norm_text(te.value) == _norm_text(se.value) and _copy_candidate(se.value) and _norm_text(se.value) not in brands:
                    untrans += 1
                    tissues.append(issue("I18N_W110", untranslated_severity, tl.name, k, line_of(td.text, te.node.start), f"Value of '{k}' is identical to the source text (possibly untranslated).", "Translate the value, or add the key to ignore_keys if it is intentionally unchanged (brand, code).", tl.locale))
        # structure mismatch detection: nested source has object where target has string at the same path
        if src_doc.nested or td.nested:
            s_objs = _object_paths(src_doc)
            t_objs = _object_paths(td)
            for p in sorted(s_objs ^ t_objs):
                a = _lookup(src_doc.root, p)
                b = _lookup(td.root, p)
                if a is not None and b is not None and (a.kind == "object") != (b.kind == "object"):
                    struct += 1
                    tissues.append(issue("I18N_E109", "error", tl.name, p, None, f"Structure mismatch at '{p}': {'object' if a.kind == 'object' else _kind_label(a.kind)} in source vs {'object' if b.kind == 'object' else _kind_label(b.kind)} in target.", "Mirror the source nesting structure.", tl.locale))
        issues.extend(tissues)
        errs = sum(1 for i in tissues if i["severity"] == "error")
        warns = sum(1 for i in tissues if i["severity"] == "warning")
        tinfo.update({
            "status": "FAIL" if errs else ("WARN" if warns else "PASS"),
            "keys": len(tkeys),
            "missing": len(missing),
            "orphan": len(orphan),
            "empty": empty,
            "type_mismatch": mism,
            "structure_mismatch": struct,
            "untranslated_suspected": untrans,
            "missing_keys": missing,
        })
        per_locale.append(tinfo)
    total_missing = sum((t.get("missing") or 0) for t in per_locale)
    summary = {
        "headline": f"Audited {len(per_locale)} target locale(s) against '{src.name}' ({len(src_keys)} source keys).",
        "counts": {"source_keys": len(src_keys), "targets": len(per_locale), "missing_total": total_missing},
    }
    if any(i["severity"] == "error" for i in issues):
        nxt = "Call i18n_extract_missing to get the missing/untranslated keys as a small batch, translate them, then merge with i18n_patch_lossless."
    elif any(i["severity"] == "warning" for i in issues):
        nxt = "Review warnings (orphan or possibly untranslated keys). Then run i18n_check_placeholders."
    else:
        nxt = "Locale keys are consistent. Run i18n_check_placeholders next."
    return envelope(tool, issues, summary, {"source": {"file": src.name, "locale": src.locale, "format": src_doc.fmt if src_doc else None, "nested": src_doc.nested if src_doc else None}, "targets": per_locale}, nxt, strict, verbose, max_issues)


def _object_paths(doc: LocaleDoc, node: Node | None = None, prefix: str = "") -> set[str]:
    if doc.fmt == "arb":
        return set()
    node = node or doc.root
    out: set[str] = set()
    for m in node.members:
        p = f"{prefix}.{m.key}" if prefix else m.key
        if m.value.kind == "object":
            out.add(p)
            out |= _object_paths(doc, m.value, p)
    return out


def _lookup(node: Node, path: str) -> Node | None:
    cur = node
    for seg in path.split("."):
        if cur.kind != "object":
            return None
        nxt = None
        for m in cur.members:
            if m.key == seg:
                nxt = m.value
                break
        if nxt is None:
            return None
        cur = nxt
    return cur


# ---------------------------------------------------------------- placeholders

def _string_entries(doc: LocaleDoc):
    for k, e in doc.entries.items():
        if e.kind == "string":
            yield k, e


def i18n_check_placeholders(source_path: str, target_paths, format: str = "auto", syntax: str = "auto", check_tags: bool = True, check_plural_categories: bool = True, strict: bool = False, verbose: bool = False, max_issues: int | None = None) -> dict:
    tool = "i18n_check_placeholders"
    if syntax not in ph.SYNTAXES:
        raise InputError("I18N_E002", "syntax must be one of auto, icu, double, printf, dollar, none.")
    src = load_locale(source_path, format)
    targets = resolve_targets(target_paths, format, src.path)
    issues: list[dict] = []
    if src.error:
        issues.append(src.error)
    src_an: dict[str, ph.Analysis] = {}
    if src.doc:
        for k, e in _string_entries(src.doc):
            a = ph.analyze(e.value, syntax)
            src_an[k] = a
            for f in a.findings:
                issues.append(issue(f.code, f.severity, src.name, k, line_of(src.doc.text, e.node.start), "Source: " + f.message, f.hint, src.locale))
    per: list[dict] = []
    checked = 0
    for tp in targets:
        tl = load_locale(tp, format)
        if tl.error:
            issues.append(tl.error)
            per.append({"file": tl.name, "locale": tl.locale, "status": "FAIL"})
            continue
        before = len(issues)
        n = 0
        for k, e in _string_entries(tl.doc):
            ta = ph.analyze(e.value, syntax)
            sa = src_an.get(k)
            if sa is None:
                fs = ta.findings
            else:
                fs = ph.compare(sa, ta, tl.locale if check_plural_categories else None)
                n += 1
            for f in fs:
                if not check_tags and f.code in ("I18N_E221", "I18N_W221", "I18N_W222", "I18N_E223", "I18N_W224", "I18N_W225"):
                    continue
                issues.append(issue(f.code, f.severity, tl.name, k, line_of(tl.doc.text, e.node.start), f.message, f.hint, tl.locale))
        checked += n
        sub = issues[before:]
        per.append({"file": tl.name, "locale": tl.locale, "checked_keys": n, "status": "FAIL" if any(i["severity"] == "error" for i in sub) else ("WARN" if sub else "PASS"), "problems": len(sub)})
    summary = {"headline": f"Checked placeholders in {checked} translated string(s) across {len(per)} target(s).", "counts": {"checked_strings": checked, "targets": len(per)}}
    nxt = "Fix placeholder/ICU mismatches and rerun." if any(i["severity"] in ("error", "warning") for i in issues) else "Placeholders are consistent. Run i18n_check_glossary_length next."
    return envelope(tool, issues, summary, {"syntax": syntax, "targets": per}, nxt, strict, verbose, max_issues)


# ---------------------------------------------------------------- glossary & length

_WIDTH_ZERO = {"Mn", "Me", "Cf"}


def visual_width(s: str) -> int:
    w = 0
    for ch in s:
        if unicodedata.category(ch) in _WIDTH_ZERO:
            continue
        ea = unicodedata.east_asian_width(ch)
        if ea in ("W", "F"):
            w += 2
        elif unicodedata.combining(ch):
            continue
        else:
            w += 1
    return w


def _strip_markup(s: str) -> str:
    s = ph._TAG_RE.sub("", s)
    return s


DEFAULT_MAX_RATIO = 2.5
LOCALE_MAX_RATIO = {"de": 2.5, "fi": 2.5, "ru": 2.5, "nl": 2.5, "ko": 3.0, "ja": 3.0, "zh": 3.0}
SHORT_SOURCE_WIDTH = 10
SHORT_ALLOWANCE = 12


def _load_glossary(glossary, glossary_path) -> dict:
    if glossary is not None and glossary_path is not None:
        raise InputError("I18N_E002", "Pass either glossary or glossary_path, not both.")
    if glossary_path is not None:
        p = resolve_input_file(glossary_path, GLOSSARY_MAX_BYTES)
        raw = safe_read_bytes(p, GLOSSARY_MAX_BYTES)
        try:
            glossary = json.loads(raw.decode("utf-8-sig"))
        except Exception:
            raise InputError("I18N_E210", "Glossary file is not valid UTF-8 JSON.") from None
    if glossary is None:
        return {}
    if isinstance(glossary, str):
        try:
            glossary = json.loads(glossary)
        except Exception:
            raise InputError("I18N_E210", "glossary string is not valid JSON.") from None
    if not isinstance(glossary, dict):
        raise InputError("I18N_E210", "Glossary must be a JSON object.", 'Example: {"terms": [{"source": "Save", "targets": {"ko": ["저장"]}}], "do_not_translate": ["Acme"]}')
    return glossary


def _lang(locale: str | None) -> str:
    return re.split(r"[-_]", (locale or "").lower())[0]


def _locale_rule(mapping: dict, locale: str | None):
    if not isinstance(mapping, dict) or not locale:
        return None
    if locale in mapping:
        return mapping[locale]
    low = {str(k).lower().replace("_", "-"): v for k, v in mapping.items()}
    l2 = locale.lower().replace("_", "-")
    if l2 in low:
        return low[l2]
    return low.get(_lang(locale))


def _contains(hay: str, needle: str, case_sensitive: bool) -> bool:
    if not needle:
        return False
    if case_sensitive:
        return needle in hay
    return needle.casefold() in hay.casefold()


def i18n_check_glossary_length(source_path: str, target_paths, glossary=None, glossary_path: str | None = None, format: str = "auto", max_length: int | None = None, max_ratio: float | None = None, check_length: bool = True, strict: bool = False, verbose: bool = False, max_issues: int | None = None) -> dict:
    tool = "i18n_check_glossary_length"
    if max_length is not None and (not isinstance(max_length, int) or isinstance(max_length, bool) or max_length <= 0 or max_length > 100000):
        raise InputError("I18N_E002", "max_length must be a positive integer.")
    if max_ratio is not None and (not isinstance(max_ratio, (int, float)) or isinstance(max_ratio, bool) or not (0.5 <= float(max_ratio) <= 20)):
        raise InputError("I18N_E002", "max_ratio must be a number between 0.5 and 20.")
    g = _load_glossary(glossary, glossary_path)
    terms = g.get("terms", [])
    dnt = g.get("do_not_translate", [])
    forbidden_global = g.get("forbidden", {})
    limits = g.get("length", {}) if isinstance(g.get("length", {}), dict) else {}
    if not isinstance(terms, list) or not isinstance(dnt, list):
        raise InputError("I18N_E210", "Glossary 'terms' and 'do_not_translate' must be arrays.")
    if len(terms) > 2000 or len(dnt) > 2000:
        raise InputError("I18N_E210", "Glossary has too many entries (limit 2000).")
    src = load_locale(source_path, format)
    targets = resolve_targets(target_paths, format, src.path)
    issues: list[dict] = []
    if src.error:
        issues.append(src.error)
    per: list[dict] = []
    checked = 0
    for tp in targets:
        tl = load_locale(tp, format)
        if tl.error or src.doc is None:
            if tl.error:
                issues.append(tl.error)
            per.append({"file": tl.name, "locale": tl.locale, "status": "FAIL"})
            continue
        before = len(issues)
        stats = {"glossary_violations": 0, "length_violations": 0, "checked": 0}
        lang = _lang(tl.locale)
        ratio_lim = float(max_ratio) if max_ratio is not None else float(_locale_rule(limits.get("max_ratio_by_locale", {}), tl.locale) or limits.get("max_ratio") or LOCALE_MAX_RATIO.get(lang, DEFAULT_MAX_RATIO))
        abs_lim = max_length if max_length is not None else _locale_rule(limits.get("max_length_by_locale", {}), tl.locale) or limits.get("max_length")
        key_limits = limits.get("max_length_by_key", {}) if isinstance(limits.get("max_length_by_key", {}), dict) else {}
        for k, te in _string_entries(tl.doc):
            se = src.doc.entries.get(k)
            if se is None or se.kind != "string":
                continue
            s_txt, t_txt = se.value, te.value
            if not t_txt.strip():
                continue
            stats["checked"] += 1
            line = line_of(tl.doc.text, te.node.start)
            # glossary terms
            for term in terms:
                if not isinstance(term, dict) or not isinstance(term.get("source"), str):
                    continue
                cs = bool(term.get("case_sensitive", False))
                if not _contains(s_txt, term["source"], cs):
                    continue
                req = _locale_rule(term.get("targets", {}), tl.locale)
                if isinstance(req, str):
                    req = [req]
                if isinstance(req, list) and req:
                    if not any(isinstance(r, str) and _contains(t_txt, r, cs) for r in req):
                        stats["glossary_violations"] += 1
                        issues.append(issue("I18N_W301", "warning", tl.name, k, line, f"Source term '{term['source'][:60]}' should be translated as {' / '.join(str(r)[:40] for r in req[:3])} in this locale.", "Use the approved glossary translation.", tl.locale))
                forb = _locale_rule(term.get("forbidden", {}), tl.locale)
                if isinstance(forb, str):
                    forb = [forb]
                if isinstance(forb, list):
                    for fb in forb:
                        if isinstance(fb, str) and _contains(t_txt, fb, cs):
                            stats["glossary_violations"] += 1
                            issues.append(issue("I18N_E302", "error", tl.name, k, line, f"Forbidden translation '{fb[:60]}' is used for source term '{term['source'][:60]}'.", "Replace it with the approved glossary translation.", tl.locale))
            for brand in dnt:
                if isinstance(brand, str) and brand and brand in s_txt and brand not in t_txt:
                    stats["glossary_violations"] += 1
                    issues.append(issue("I18N_E303", "error", tl.name, k, line, f"Do-not-translate term '{brand[:60]}' from the source is missing or altered in the translation.", "Keep brand/product names exactly as in the source.", tl.locale))
            fg = _locale_rule(forbidden_global, tl.locale) if isinstance(forbidden_global, dict) else forbidden_global
            if isinstance(fg, list):
                for fb in fg:
                    if isinstance(fb, str) and fb and fb.casefold() in t_txt.casefold():
                        stats["glossary_violations"] += 1
                        issues.append(issue("I18N_E302", "error", tl.name, k, line, f"Forbidden word '{fb[:60]}' is used in this locale.", "Remove or replace the forbidden word.", tl.locale))
            # length
            if check_length:
                tw = visual_width(_strip_markup(t_txt))
                sw = visual_width(_strip_markup(s_txt))
                klim = key_limits.get(k)
                lim_abs = klim if isinstance(klim, int) and klim > 0 else abs_lim
                if isinstance(lim_abs, int) and tw > lim_abs:
                    stats["length_violations"] += 1
                    issues.append(issue("I18N_W304", "warning", tl.name, k, line, f"Translation visual width {tw} exceeds the limit {lim_abs} for '{k}'.", "Shorten the translation to fit the UI.", tl.locale))
                if sw > 0:
                    if sw < SHORT_SOURCE_WIDTH:
                        if tw > sw * ratio_lim + SHORT_ALLOWANCE:
                            stats["length_violations"] += 1
                            issues.append(issue("I18N_W305", "warning", tl.name, k, line, f"Short UI string expanded from width {sw} to {tw} (limit {ratio_lim:g}x + {SHORT_ALLOWANCE}).", "Use a shorter translation for compact UI elements.", tl.locale))
                    elif tw > sw * ratio_lim:
                        stats["length_violations"] += 1
                        issues.append(issue("I18N_W305", "warning", tl.name, k, line, f"Translation expands to {tw / sw:.2f}x the source visual width (limit {ratio_lim:g}x).", "Shorten the translation to avoid UI overflow.", tl.locale))
        checked += stats["checked"]
        sub = issues[before:]
        stats.update({"file": tl.name, "locale": tl.locale, "status": "FAIL" if any(i["severity"] == "error" for i in sub) else ("WARN" if sub else "PASS")})
        per.append(stats)
    summary = {"headline": f"Checked glossary and length for {checked} translated string(s) across {len(per)} target(s).", "counts": {"checked_strings": checked, "targets": len(per), "glossary_terms": len(terms), "do_not_translate": len(dnt)}}
    nxt = "Fix glossary/length findings and rerun." if issues else "Glossary and length checks passed."
    return envelope(tool, issues, summary, {"targets": per}, nxt, strict, verbose, max_issues)


# ---------------------------------------------------------------- extract

def _description(doc: LocaleDoc, key: str) -> str | None:
    m = doc.meta.get(key)
    if m is None or m.kind != "object":
        return None
    for mm in m.members:
        if mm.key == "description" and mm.value.kind == "string":
            return mm.value.value[:300]
    return None


def i18n_extract_missing(source_path: str, target_paths, format: str = "auto", batch_size: int = 20, offset: int = 0, include_untranslated: bool = True, include_empty: bool = True, ignore_keys: list[str] | None = None, verbose: bool = False) -> dict:
    tool = "i18n_extract_missing"
    if not isinstance(batch_size, int) or isinstance(batch_size, bool) or not (1 <= batch_size <= 200):
        raise InputError("I18N_E002", "batch_size must be an integer between 1 and 200.")
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise InputError("I18N_E002", "offset must be a non-negative integer.")
    ign = set(ignore_keys or [])
    src = load_locale(source_path, format)
    targets = resolve_targets(target_paths, format, src.path)
    issues: list[dict] = []
    if src.error:
        return envelope(tool, [src.error], {"headline": "Source locale could not be parsed."}, {}, "Fix the source file.", False, verbose)
    sd = src.doc
    assert sd is not None
    todo: list[dict] = []
    per: list[dict] = []
    for tp in targets:
        tl = load_locale(tp, format)
        if tl.error:
            issues.append(tl.error)
            per.append({"file": tl.name, "locale": tl.locale, "status": "FAIL"})
            continue
        td = tl.doc
        assert td is not None
        cnt = {"missing": 0, "empty": 0, "untranslated": 0}
        for k, se in sd.entries.items():
            if k in ign or se.kind != "string":
                continue
            te = td.entries.get(k)
            reason = None
            if te is None:
                reason = "missing"
            elif include_empty and _is_empty(te):
                reason = "empty"
            elif include_untranslated and te.kind == "string" and not _same_language(src.locale, tl.locale) and _norm_text(te.value) == _norm_text(se.value) and _copy_candidate(se.value):
                reason = "untranslated"
            if reason is None:
                continue
            cnt[reason] += 1
            item = {
                "file": tl.name,
                "locale": tl.locale,
                "key": k,
                "reason": reason,
                "source": se.value,
                "placeholders": ph.placeholders_meta(ph.analyze(se.value)),
            }
            d = _description(sd, k)
            if d:
                item["description"] = d
            todo.append(item)
        per.append({"file": tl.name, "locale": tl.locale, **cnt, "total": sum(cnt.values())})
    batch = todo[offset : offset + batch_size]
    remaining = max(0, len(todo) - (offset + len(batch)))
    summary = {"headline": f"{len(todo)} key(s) need translation; returning {len(batch)} (offset {offset}).", "counts": {"total_pending": len(todo), "returned": len(batch), "remaining_after_batch": remaining}}
    if remaining:
        nxt = f"Translate the returned items (keep placeholders unchanged), merge them with i18n_patch_lossless, then call i18n_extract_missing again with offset={offset + len(batch)} or offset=0 after patching."
    elif batch:
        nxt = "Translate the returned items (keep placeholders unchanged) and merge them with i18n_patch_lossless."
    else:
        nxt = "Nothing to translate. Run i18n_audit_locales and i18n_check_placeholders to confirm."
    res = envelope(tool, issues, summary, {"items": batch, "targets": per, "next_offset": (offset + len(batch)) if remaining else None, "patch_hint": {"patches": "{\"<key>\": \"<translation>\"}", "tool": "i18n_patch_lossless"}}, nxt, False, True)
    # items are the payload: allow up to batch_size (<=200)
    return res


# ---------------------------------------------------------------- lossless patch

def _encode_string(s: str, ascii_escaped: bool) -> str:
    return json.dumps(s, ensure_ascii=ascii_escaped)


def _find_member(node: Node, key: str):
    for m in node.members:
        if m.key == key:
            return m
    return None


def _line_indent(text: str, idx: int) -> str:
    ls = text.rfind("\n", 0, idx) + 1
    j = ls
    while j < len(text) and text[j] in " \t":
        j += 1
    return text[ls:j]


def _detect_unit(text: str, root: Node, fallback: str) -> str:
    if root.members:
        ind = _line_indent(text, root.members[0].key_start)
        if ind:
            return ind
    return fallback or "  "


def _is_multiline(text: str, node: Node) -> bool:
    return "\n" in text[node.start : node.end]


class _PatchError(Exception):
    pass


def _insert_into_object(text: str, obj: Node, segments: list[str], value: str, unit: str, ascii_escaped: bool, doc_arb: bool) -> str:
    """Insert key path segments (creating nested objects as needed) into obj; returns new text."""
    key = segments[0]
    rest = segments[1:]
    nl = "\r\n" if "\r\n" in text else "\n"
    multiline = _is_multiline(text, obj) or not obj.members
    if not obj.members:
        base_indent = _line_indent(text, obj.start)
        inner = base_indent + unit
        if rest:
            child = "{" + nl + inner + unit + _chain(rest, value, inner + unit, nl, ascii_escaped) + nl + inner + "}"
            piece = _encode_string(key, ascii_escaped) + ": " + child
        else:
            piece = _encode_string(key, ascii_escaped) + ": " + _encode_string(value, ascii_escaped)
        if "\n" in text:
            ins = nl + inner + piece + nl + base_indent
        else:
            ins = piece
        return text[: obj.start + 1] + ins + text[obj.end - 1 :]
    last = obj.members[-1]
    if multiline:
        member_indent = _line_indent(text, last.key_start)
        if rest:
            child = "{" + nl + member_indent + unit + _chain(rest, value, member_indent + unit, nl, ascii_escaped) + nl + member_indent + "}"
            piece = _encode_string(key, ascii_escaped) + ": " + child
        else:
            piece = _encode_string(key, ascii_escaped) + ": " + _encode_string(value, ascii_escaped)
        ins = "," + nl + member_indent + piece
    else:
        if rest:
            child = "{" + _chain(rest, value, "", "", ascii_escaped) + "}"
            piece = _encode_string(key, ascii_escaped) + ": " + child
        else:
            piece = _encode_string(key, ascii_escaped) + ": " + _encode_string(value, ascii_escaped)
        ins = ", " + piece
    return text[: last.value.end] + ins + text[last.value.end :]


def _chain(segments: list[str], value: str, indent: str, nl: str, ascii_escaped: bool) -> str:
    # build nested content "k": { ... "leaf": "v" ... } for newly created objects (first segment already placed by caller? no)
    key = segments[0]
    if len(segments) == 1:
        return _encode_string(key, ascii_escaped) + ": " + _encode_string(value, ascii_escaped)
    return _encode_string(key, ascii_escaped) + ": {" + _chain(segments[1:], value, indent, nl, ascii_escaped) + "}"


def _apply_one(text: str, fmt: str, key: str, value: str, replace_existing: bool, allow_new_keys: bool, ascii_escaped: bool, unit_hint: str, assume_nested: bool = False) -> tuple[str, str]:
    """Returns (new_text, action) where action is added | updated | unchanged | skipped_exists."""
    doc = load_doc(text, fmt)
    unit = _detect_unit(text, doc.root, unit_hint)
    existing = doc.entries.get(key)
    if existing is None and fmt != "arb" and _lookup(doc.root, key) is not None and _lookup(doc.root, key).kind == "object":
        raise _PatchError("conflict:" + key)
    if existing is not None:
        if existing.kind != "string":
            if not replace_existing:
                return text, "skipped_exists"
        elif existing.value == value:
            return text, "unchanged"
        elif existing.value.strip() != "" and not replace_existing:
            return text, "skipped_exists"
        new_lit = _encode_string(value, ascii_escaped)
        return text[: existing.node.start] + new_lit + text[existing.node.end :], "updated"
    if not allow_new_keys:
        raise _PatchError(key)
    nested_mode = doc.nested or (not doc.entries and assume_nested)
    if fmt == "arb" or not nested_mode or "." not in key:
        segments = [key]
        container = doc.root
    else:
        segments = key.split(".")
        container = doc.root
        consumed = 0
        for idx in range(len(segments) - 1):
            m = _find_member(container, segments[idx])
            if m is None:
                break
            if m.value.kind != "object":
                raise _PatchError("conflict:" + key)
            container = m.value
            consumed = idx + 1
        segments = segments[consumed:]
    return _insert_into_object(text, container, segments, value, unit, ascii_escaped, fmt == "arb"), "added"


def _normalize_patches(patches, patches_path) -> dict[str, str]:
    if patches is not None and patches_path is not None:
        raise InputError("I18N_E002", "Pass either patches or patches_path, not both.")
    if patches_path is not None:
        p = resolve_input_file(patches_path, GLOSSARY_MAX_BYTES * 4)
        raw = safe_read_bytes(p, GLOSSARY_MAX_BYTES * 4)
        try:
            patches = json.loads(raw.decode("utf-8-sig"))
        except Exception:
            raise InputError("I18N_E401", "Patch file is not valid UTF-8 JSON.") from None
    if isinstance(patches, str):
        try:
            patches = json.loads(patches)
        except Exception:
            raise InputError("I18N_E401", "patches string is not valid JSON.") from None
    if isinstance(patches, dict) and isinstance(patches.get("patches"), (dict, list)) and not any(isinstance(v, str) for v in patches.values()):
        patches = patches["patches"]
    out: dict[str, str] = {}
    if isinstance(patches, dict):
        items = list(patches.items())
    elif isinstance(patches, list):
        items = []
        for it in patches:
            if not isinstance(it, dict) or not isinstance(it.get("key"), str) or "value" not in it:
                raise InputError("I18N_E401", "Patch list items must be objects with 'key' and 'value'.")
            items.append((it["key"], it["value"]))
    else:
        raise InputError("I18N_E401", "patches must be an object mapping keys to translated strings, or a list of {key, value}.")
    if not items:
        raise InputError("I18N_E401", "patches is empty.")
    if len(items) > PATCH_MAX_KEYS:
        raise InputError("I18N_E401", f"Too many patch entries (limit {PATCH_MAX_KEYS}).")
    for k, v in items:
        if not isinstance(k, str) or not k or len(k) > 500:
            raise InputError("I18N_E401", "Patch keys must be non-empty strings (max 500 chars).")
        if k.startswith("@"):
            raise InputError("I18N_E401", "Patch keys must not start with '@' (ARB metadata is preserved automatically).")
        if not isinstance(v, str):
            raise InputError("I18N_E401", f"Patch value for '{k[:80]}' must be a string.")
        if len(v) > 20_000:
            raise InputError("I18N_E401", f"Patch value for '{k[:80]}' is too long.")
        if k in out:
            raise InputError("I18N_E401", f"Duplicate patch key '{k[:80]}'.")
        out[k] = v
    return out


def i18n_patch_lossless(target_path: str, patches=None, patches_path: str | None = None, output_path: str | None = None, source_path: str | None = None, format: str = "auto", dry_run: bool = True, allow_overwrite: bool = False, allow_new_keys: bool = True, replace_existing: bool = False, include_preview: bool = False, verbose: bool = False, max_issues: int | None = None) -> dict:
    tool = "i18n_patch_lossless"
    for nm, v in (("dry_run", dry_run), ("allow_overwrite", allow_overwrite), ("allow_new_keys", allow_new_keys), ("replace_existing", replace_existing)):
        if not isinstance(v, bool):
            raise InputError("I18N_E002", f"{nm} must be a boolean.")
    patch = _normalize_patches(patches, patches_path)
    tl = load_locale(target_path, format)
    if tl.error:
        return envelope(tool, [tl.error], {"headline": "Target locale could not be parsed; nothing was written."}, {"written": False}, "Fix the target file syntax first.", False, verbose)
    td = tl.doc
    assert td is not None
    if td.duplicates:
        return envelope(tool, [issue("I18N_E107", "error", tl.name, None, None, "Target file has duplicate keys; lossless patching is refused.", "Remove duplicate keys first.")], {"headline": "Duplicate keys present; nothing was written."}, {"written": False}, "Remove duplicate keys and retry.")
    src = None
    if source_path is not None:
        src = load_locale(source_path, format)
    issues: list[dict] = []
    empty_before = {k for k, e in td.entries.items() if e.kind == "string" and e.value.strip() == ""}
    text = td.text
    fmt = td.fmt
    actions: dict[str, list[str]] = {"added": [], "updated": [], "unchanged": [], "skipped_exists": [], "rejected": []}
    for k, v in patch.items():
        if src is not None and src.doc is not None and k not in src.doc.entries:
            actions["rejected"].append(k)
            issues.append(issue("I18N_W402", "warning", tl.name, k, None, f"Patch key '{k}' does not exist in the source locale; skipped.", "Check the key name or omit source_path to allow new keys.", tl.locale))
            continue
        try:
            text, act = _apply_one(text, fmt, k, v, replace_existing, allow_new_keys, td.ascii_escaped, td.indent, assume_nested=bool(src is not None and src.doc is not None and src.doc.nested))
        except _PatchError as e:
            actions["rejected"].append(k)
            msg = f"Key '{k}' does not exist and allow_new_keys is false." if str(e) == k else f"Key '{k}' conflicts with a non-object value on its parent path."
            issues.append(issue("I18N_E403", "error", tl.name, k, None, msg, "Enable allow_new_keys or fix the key path.", tl.locale))
            continue
        except JsonSyntaxError:
            raise InputError("I18N_E404", "Patch produced invalid JSON; nothing was written.") from None
        actions[act].append(k)
        if act == "skipped_exists":
            issues.append(issue("I18N_W405", "warning", tl.name, k, None, f"Key '{k}' already has a non-empty translation; not overwritten because replace_existing is false.", "Set replace_existing=true to replace existing translations.", tl.locale))
    # verify result parses and contains values
    try:
        new_doc = load_doc(text, fmt, tl.path.name)
    except JsonSyntaxError:
        raise InputError("I18N_E404", "Patch produced invalid JSON; nothing was written.") from None
    verify_fail = [k for k in actions["added"] + actions["updated"] + actions["unchanged"] if k not in new_doc.entries or new_doc.entries[k].value != patch[k]]
    if verify_fail:
        raise InputError("I18N_E404", "Post-patch verification failed; nothing was written.")
    # preservation checks: untouched keys keep order and values
    old_keys = list(td.entries)
    new_keys = list(new_doc.entries)
    empty_objs = {k for k, e in td.entries.items() if e.kind == "object"}
    if [k for k in new_keys if k in td.entries] != [k for k in old_keys if not (k in empty_objs and k not in new_doc.entries)]:
        raise InputError("I18N_E404", "Post-patch verification found key order changed; nothing was written.")
    changed = set(actions["added"] + actions["updated"])
    for k in old_keys:
        if k in empty_objs and k not in new_doc.entries:
            continue
        if k not in changed and td.entries[k].value != new_doc.entries[k].value:
            raise InputError("I18N_E404", "Post-patch verification found an unrelated value changed; nothing was written.")
    if fmt == "arb" and set(td.meta) - set(new_doc.meta):
        raise InputError("I18N_E404", "Post-patch verification found ARB metadata lost; nothing was written.")
    # syntax check of patched values (always) and placeholder re-validation against source
    recheck = 0
    for k in actions["added"] + actions["updated"] + actions["unchanged"]:
        if src is not None and src.doc is not None and k in src.doc.entries and src.doc.entries[k].kind == "string":
            continue  # compare() below already reports the target's own syntax findings
        for f in ph.analyze(patch[k]).findings:
            if f.severity == "error":
                recheck += 1
                issues.append(issue(f.code, f.severity, tl.name, k, None, "Patch value: " + f.message, f.hint, tl.locale))
    if src is not None and src.doc is not None:
        for k in actions["added"] + actions["updated"] + actions["unchanged"]:
            se = src.doc.entries.get(k)
            if se is None or se.kind != "string":
                continue
            for f in ph.compare(ph.analyze(se.value), ph.analyze(patch[k]), tl.locale):
                recheck += 1
                issues.append(issue(f.code, f.severity, tl.name, k, None, "After patch: " + f.message, f.hint, tl.locale))
    in_place = output_path is None
    dest_display = tl.name
    written = False
    blocked = False
    if any(i["severity"] == "error" for i in issues):
        blocked = True
        issues.append(issue("I18N_E406", "error", tl.name, None, None, "Re-validation found errors" + ("; nothing was written." if not dry_run else "."), "Fix the rejected or invalid patch values and retry.", tl.locale))
    if not dry_run and not blocked:
        if in_place:
            if not allow_overwrite and actions["updated"] and not set(actions["updated"]) <= empty_before:
                raise SecurityError("I18N_S008", "In-place patching modifies the existing target file and requires allow_overwrite=true.", "Preview with dry_run=true, write to a new output_path, or set allow_overwrite=true for in-place updates.")
            dest = tl.path
        else:
            dest = resolve_output_file(output_path, allow_overwrite)
            if not dest.name.lower().endswith(LOCALE_EXTS):
                raise InputError("I18N_E003", "output_path must end with .json or .arb.")
            dest_display = relative_display(dest)
        if os.path.realpath(dest) == os.path.realpath(tl.path) and not in_place and not allow_overwrite:
            raise SecurityError("I18N_S008", "output_path is the target file and allow_overwrite is false.")
        data = text.encode("utf-8")
        atomic_write_bytes(dest, data, True if (in_place or os.path.realpath(dest) == os.path.realpath(tl.path)) else allow_overwrite)
        written = True
    data_out = {
        "target": tl.name,
        "output": dest_display if not in_place else tl.name,
        "format": fmt,
        "dry_run": dry_run,
        "written": written,
        "blocked_by_validation": blocked,
        "changed": bool(changed),
        "added": actions["added"],
        "updated": actions["updated"],
        "unchanged": actions["unchanged"],
        "skipped_existing": actions["skipped_exists"],
        "rejected": actions["rejected"],
        "placeholder_recheck_findings": recheck,
        "sha256_before": hashlib.sha256(tl.raw).hexdigest(),
        "sha256_after": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "bytes_after": len(text.encode("utf-8")),
    }
    if include_preview:
        prev = text if len(text) <= 20_000 else text[:20_000]
        data_out["preview"] = prev
        data_out["preview_truncated"] = len(text) > 20_000
    summary = {
        "headline": ("Dry run: " if dry_run else ("Written: " if written else "")) + f"{len(actions['added'])} added, {len(actions['updated'])} updated, {len(actions['unchanged'])} unchanged, {len(actions['skipped_exists'])} skipped, {len(actions['rejected'])} rejected.",
        "counts": {k2: len(v2) for k2, v2 in actions.items()},
    }
    if dry_run:
        nxt = "Review the dry-run result, then rerun with dry_run=false (and allow_overwrite=true for in-place updates) to write."
    elif blocked:
        nxt = "Nothing was written because re-validation found errors. Fix the patch values (see issues) and rerun."
    elif written:
        nxt = "Patch written. Run i18n_audit_locales and i18n_check_placeholders on the target to confirm."
    else:
        nxt = "Nothing written."
    return envelope(tool, issues, summary, data_out, nxt, False, verbose, max_issues)
