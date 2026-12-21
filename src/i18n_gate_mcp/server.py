"""MCP stdio server for i18n-gate-mcp."""

from __future__ import annotations

import json

from mcp.server.fastmcp import FastMCP

from . import service as svc

mcp = FastMCP("i18n-gate-mcp")


def _dump(res: dict) -> str:
    return json.dumps(res, ensure_ascii=False)


@mcp.tool()
def i18n_audit_locales(source_path: str, target_paths: list[str] | str, format: str = "auto", check_untranslated: bool = True, untranslated_severity: str = "warning", ignore_keys: list[str] | None = None, brand_terms: list[str] | None = None, strict: bool = False, verbose: bool = False, max_issues: int | None = None) -> str:
    """Audit target locale files (flat/nested JSON or Flutter ARB) against a source locale: missing keys, orphan keys, empty values, type/structure mismatches, duplicate keys, JSON syntax errors and suspected untranslated (copied) values. target_paths may be files or a directory."""
    return _dump(svc.run_guarded("i18n_audit_locales", svc.i18n_audit_locales, source_path=source_path, target_paths=target_paths, format=format, check_untranslated=check_untranslated, untranslated_severity=untranslated_severity, ignore_keys=ignore_keys, brand_terms=brand_terms, strict=strict, verbose=verbose, max_issues=max_issues))


@mcp.tool()
def i18n_check_placeholders(source_path: str, target_paths: list[str] | str, format: str = "auto", syntax: str = "auto", check_tags: bool = True, check_plural_categories: bool = True, strict: bool = False, verbose: bool = False, max_issues: int | None = None) -> str:
    """Check that translations preserve placeholders: {name}, {{count}}, %s/%d/%1$s, ${var}, ICU plural/select/selectordinal (brace balance, categories, 'other', variable names) and inline HTML/markdown tags."""
    return _dump(svc.run_guarded("i18n_check_placeholders", svc.i18n_check_placeholders, source_path=source_path, target_paths=target_paths, format=format, syntax=syntax, check_tags=check_tags, check_plural_categories=check_plural_categories, strict=strict, verbose=verbose, max_issues=max_issues))


@mcp.tool()
def i18n_check_glossary_length(source_path: str, target_paths: list[str] | str, glossary: dict | None = None, glossary_path: str | None = None, format: str = "auto", max_length: int | None = None, max_ratio: float | None = None, check_length: bool = True, strict: bool = False, verbose: bool = False, max_issues: int | None = None) -> str:
    """Check glossary compliance (required translations per locale, forbidden translations/words, do-not-translate brand names) and UI string length / expansion ratio using visual width (CJK = 2)."""
    return _dump(svc.run_guarded("i18n_check_glossary_length", svc.i18n_check_glossary_length, source_path=source_path, target_paths=target_paths, glossary=glossary, glossary_path=glossary_path, format=format, max_length=max_length, max_ratio=max_ratio, check_length=check_length, strict=strict, verbose=verbose, max_issues=max_issues))


@mcp.tool()
def i18n_extract_missing(source_path: str, target_paths: list[str] | str, format: str = "auto", batch_size: int = 20, offset: int = 0, include_untranslated: bool = True, include_empty: bool = True, ignore_keys: list[str] | None = None, verbose: bool = False) -> str:
    """Return only the missing, empty or untranslated keys as a small batch, each with the source text, placeholder metadata and ARB description, so an agent can translate without reading whole locale files."""
    return _dump(svc.run_guarded("i18n_extract_missing", svc.i18n_extract_missing, source_path=source_path, target_paths=target_paths, format=format, batch_size=batch_size, offset=offset, include_untranslated=include_untranslated, include_empty=include_empty, ignore_keys=ignore_keys, verbose=verbose))


@mcp.tool()
def i18n_patch_lossless(target_path: str, patches: dict | list | None = None, patches_path: str | None = None, output_path: str | None = None, source_path: str | None = None, format: str = "auto", dry_run: bool = True, allow_overwrite: bool = False, allow_new_keys: bool = True, replace_existing: bool = False, include_preview: bool = False, verbose: bool = False, max_issues: int | None = None) -> str:
    """Merge translated key/value patches into a JSON/ARB locale file while preserving key order, indentation, line endings, BOM, escaping style and ARB @key metadata. dry_run=true by default; in-place writes that replace existing translations need allow_overwrite=true (adding missing keys or filling empty values in place is allowed); existing non-empty translations are only replaced with replace_existing=true; writes are atomic and verified afterwards."""
    return _dump(svc.run_guarded("i18n_patch_lossless", svc.i18n_patch_lossless, target_path=target_path, patches=patches, patches_path=patches_path, output_path=output_path, source_path=source_path, format=format, dry_run=dry_run, allow_overwrite=allow_overwrite, allow_new_keys=allow_new_keys, replace_existing=replace_existing, include_preview=include_preview, verbose=verbose, max_issues=max_issues))


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
