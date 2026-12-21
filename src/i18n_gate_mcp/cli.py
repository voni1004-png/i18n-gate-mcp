"""CLI for i18n-gate-mcp."""

from __future__ import annotations

import argparse
import json
import os
import sys

from . import __version__
from . import service as svc


def _split(v: str | None) -> list[str] | None:
    if v is None:
        return None
    return [x.strip() for x in v.split(",") if x.strip()]


def _common(p: argparse.ArgumentParser, strict: bool = True) -> None:
    p.add_argument("--format", default="auto", choices=["auto", "json", "arb"])
    p.add_argument("--json", action="store_true", help="print the machine-readable JSON envelope")
    p.add_argument("--verbose", action="store_true", help="return more issues")
    if strict:
        p.add_argument("--strict", action="store_true", help="treat warnings as failures")
    p.add_argument("--allowed-dir", action="append", default=None, help="allowed directory (repeatable; sets I18N_GATE_ALLOWED_DIRS)")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="i18n-gate", description="JSON/ARB localization gate for AI agents.")
    ap.add_argument("--version", action="version", version=f"i18n-gate {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("audit", help="audit target locales against a source locale")
    p.add_argument("source")
    p.add_argument("targets", nargs="+")
    p.add_argument("--ignore-key", action="append", default=None)
    p.add_argument("--brand-term", action="append", default=None, help="term allowed to stay identical to the source (repeatable)")
    p.add_argument("--untranslated-severity", default="warning", choices=["warning", "error", "off"])
    _common(p)

    p = sub.add_parser("placeholders", help="check placeholder / ICU / tag preservation")
    p.add_argument("source")
    p.add_argument("targets", nargs="+")
    p.add_argument("--syntax", default="auto", choices=["auto", "icu", "double", "printf", "dollar", "none"])
    _common(p)

    p = sub.add_parser("glossary", help="check glossary compliance and string length")
    p.add_argument("source")
    p.add_argument("targets", nargs="+")
    p.add_argument("--glossary", default=None, help="glossary JSON file")
    p.add_argument("--max-length", type=int, default=None)
    p.add_argument("--max-ratio", type=float, default=None)
    _common(p)

    p = sub.add_parser("extract", help="extract missing/untranslated keys as a small batch")
    p.add_argument("source")
    p.add_argument("targets", nargs="+")
    p.add_argument("--batch-size", type=int, default=20)
    p.add_argument("--offset", type=int, default=0)
    _common(p, strict=False)

    p = sub.add_parser("patch", help="losslessly merge translated patches into a locale file")
    p.add_argument("target")
    p.add_argument("--patches", required=True, help="patch JSON file ({key: translation})")
    p.add_argument("--output", default=None, help="write to a new file instead of in place")
    p.add_argument("--source", default=None, help="source locale for key validation and placeholder re-check")
    p.add_argument("--write", action="store_true", help="actually write (default is dry run)")
    p.add_argument("--allow-overwrite", action="store_true", help="allow replacing an existing output file / replacing existing translations in place")
    p.add_argument("--replace-existing", action="store_true", help="replace existing non-empty translations")
    p.add_argument("--no-new-keys", action="store_true")
    p.add_argument("--preview", action="store_true")
    _common(p, strict=False)

    sub.add_parser("serve", help="run the MCP stdio server")
    return ap


def _print_human(res: dict) -> None:
    print(f"[{res['status']}] {res['tool']}: {res['summary'].get('headline', '')}")
    for i in res.get("issues", []):
        loc = i.get("location", {})
        where = " ".join(f"{k}={v}" for k, v in loc.items() if v is not None)
        print(f"  - {i['severity'].upper():7} {i['code']} {where} {i['message']}")
    for it in res.get("data", {}).get("items", []) or []:
        print(f"  * {it.get('locale')} {it['key']} ({it['reason']}): {it['source']}")
    if res.get("next_action"):
        print(f"  next: {res['next_action']}")
    if res.get("truncated"):
        print("  (output truncated; use --verbose or --json)")


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    if a.cmd == "serve":
        from .server import main as serve

        serve()
        return 0
    if a.allowed_dir:
        os.environ["I18N_GATE_ALLOWED_DIRS"] = os.pathsep.join(a.allowed_dir)
    common = {"format": a.format, "verbose": a.verbose}
    strict = getattr(a, "strict", False)
    if a.cmd == "audit":
        res = svc.run_guarded("i18n_audit_locales", svc.i18n_audit_locales, source_path=a.source, target_paths=a.targets, ignore_keys=a.ignore_key, brand_terms=a.brand_term, untranslated_severity=a.untranslated_severity, strict=strict, **common)
    elif a.cmd == "placeholders":
        res = svc.run_guarded("i18n_check_placeholders", svc.i18n_check_placeholders, source_path=a.source, target_paths=a.targets, syntax=a.syntax, strict=strict, **common)
    elif a.cmd == "glossary":
        res = svc.run_guarded("i18n_check_glossary_length", svc.i18n_check_glossary_length, source_path=a.source, target_paths=a.targets, glossary_path=a.glossary, max_length=a.max_length, max_ratio=a.max_ratio, strict=strict, **common)
    elif a.cmd == "extract":
        res = svc.run_guarded("i18n_extract_missing", svc.i18n_extract_missing, source_path=a.source, target_paths=a.targets, batch_size=a.batch_size, offset=a.offset, **common)
    else:
        res = svc.run_guarded("i18n_patch_lossless", svc.i18n_patch_lossless, target_path=a.target, patches_path=a.patches, output_path=a.output, source_path=a.source, dry_run=not a.write, allow_overwrite=a.allow_overwrite, allow_new_keys=not a.no_new_keys, replace_existing=a.replace_existing, include_preview=a.preview, **common)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        _print_human(res)
    codes = [i["code"] for i in res.get("issues", [])]
    if any(c.startswith("I18N_S") for c in codes):
        return 3
    if res["status"] == "FAIL":
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
