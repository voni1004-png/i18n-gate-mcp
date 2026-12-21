<!-- mcp-name: io.github.voni1004-png/i18n-gate-mcp -->
# i18n-gate-mcp

[![i18n-gate-mcp on Glama](https://glama.ai/mcp/servers/voni1004-png/i18n-gate-mcp/badges/score.svg)](https://glama.ai/mcp/servers/voni1004-png/i18n-gate-mcp)
[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-voni1004-png-i18n-gate-mcp-dca31a2d/badge.svg)](https://www.tensorblock.co/mcp/servers/github-voni1004-png-i18n-gate-mcp-dca31a2d)


**Localization gate for AI agents: JSON (flat/nested) and Flutter ARB.** Find missing, orphan, empty, duplicated and untranslated keys, verify placeholders and ICU MessageFormat, enforce glossary and UI length rules, extract only the keys that need translation, and merge translations **without losing key order, indentation, line endings or ARB `@key` metadata**.

Coding agents that translate an app usually read every locale file into context and rewrite whole files, which burns tokens and silently breaks formatting, placeholders or `@plural` syntax. `i18n-gate-mcp` does the comparison locally and returns compact, structured PASS/WARN/FAIL findings with key-level locations and fix hints.

## For AI Agents (Instant Run via GitHub)

```bash
# Works before PyPI publication. No clone, no build step.
uvx --from git+https://github.com/voni1004-png/i18n-gate-mcp.git i18n-gate-mcp     # MCP server (stdio)
uvx --from git+https://github.com/voni1004-png/i18n-gate-mcp.git i18n-gate audit locales/en.json locales/ko.json --json
```

Agent metadata: [`llms.txt`](llms.txt), [`skills/i18n-gate/SKILL.md`](skills/i18n-gate/SKILL.md), [`server.json`](server.json) (`io.github.voni1004-png/i18n-gate-mcp`), [`smithery.yaml`](smithery.yaml), [`mcp.json`](mcp.json), [`.mcp.json`](.mcp.json).

```json
{
  "mcpServers": {
    "i18n-gate": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/voni1004-png/i18n-gate-mcp.git", "i18n-gate-mcp"],
      "env": { "I18N_GATE_ALLOWED_DIRS": "/absolute/path/to/project" }
    }
  }
}
```

## Recommended agent loop

`i18n_audit_locales` -> `i18n_extract_missing` (small batches) -> translate -> `i18n_patch_lossless` (dry run, then write) -> `i18n_check_placeholders` + `i18n_check_glossary_length` -> `i18n_audit_locales`.

## MCP Tools (5)

| Tool | Purpose |
| :--- | :--- |
| `i18n_audit_locales` | Compare target locales with a source locale: missing keys, orphan keys, empty values, type/structure mismatches, duplicate keys, JSON syntax errors, suspected untranslated (copied) values, orphan ARB `@key` metadata. `target_paths` may be files or a directory. |
| `i18n_check_placeholders` | Verify `{name}`, `{{count}}`, `%s`/`%d`/`%1$s`, `${var}`, ICU `plural`/`select`/`selectordinal` (brace balance, valid categories, required `other`, duplicate options, argument type/variable names, CLDR plural categories per target locale) and inline HTML/markdown tags. |
| `i18n_check_glossary_length` | Glossary compliance (required translations per locale, forbidden translations/words, do-not-translate brand names) and UI string length / expansion ratio using visual width (CJK = 2, combining marks = 0). |
| `i18n_extract_missing` | Return only missing, empty or untranslated keys as a small batch (`batch_size`, `offset`), each with source text, placeholder metadata and ARB description, to save tokens. |
| `i18n_patch_lossless` | Merge translated key/value patches into a JSON/ARB file, preserving key order, indentation, CRLF/LF, BOM, trailing newline, escaping style and ARB metadata. `dry_run=true` by default; existing non-empty translations are kept unless `replace_existing=true`; in-place writes that replace existing translations need `allow_overwrite=true` (adding missing keys or filling empty values in place is allowed); writes are atomic and verified afterwards (placeholder re-check when `source_path` is given). |

Nested JSON keys are addressed with dot paths (`app.menu.file`). Flat files whose keys literally contain dots stay flat.

## CLI

```bash
i18n-gate audit locales/en.json locales/ko.json locales/ja.json --json
i18n-gate placeholders locales/en.json locales/*.json --syntax auto --json
i18n-gate glossary locales/en.json locales/ko.json --glossary glossary.json --json
i18n-gate extract locales/en.json locales/ko.json --batch-size 20 --json
i18n-gate patch locales/ko.json --patches batch.json --source locales/en.json --json   # dry run
i18n-gate patch locales/ko.json --patches batch.json --write --allow-overwrite --json  # write in place
i18n-gate serve                                                                       # MCP stdio server
```

Exit codes: `0` PASS/WARN, `2` FAIL, `3` security block.

## Response format

Every tool returns JSON with `schema_version`, `ok`, `tool`, `status` (`PASS`/`WARN`/`FAIL`), `summary`, `issues[]` (`code`, `severity`, `location{file,key,line,locale}`, `message`, `fix_hint`), `data`, `next_action`, `truncated`. Lists are capped at 20 entries by default (200 with `verbose=true`).

Code families: `I18N_S0xx` security blocks, `I18N_E1xx`/`I18N_W1xx` locale audit, `I18N_E2xx`/`I18N_W2xx` placeholders/ICU/tags, `I18N_W3xx`/`I18N_E3xx` glossary and length, `I18N_E4xx`/`I18N_W4xx` patch.

## Security defaults

- Paths are confined to `I18N_GATE_ALLOWED_DIRS` (default: current working directory). `..`, symbolic links/junctions, UNC paths, URLs, `~`, Windows reserved names, NTFS ADS colons and control characters are rejected.
- Size cap: 8 MiB per file (`I18N_GATE_MAX_FILE_BYTES`); JSON nesting depth limit 64; at most 50 target files per call.
- Placeholder scanners are linear, so hostile strings cannot trigger regular-expression backtracking.
- Error messages never include absolute host paths.
- Only `.json` and `.arb` files are accepted.

## Scope

v0.1.0 supports JSON (flat and nested) and Flutter ARB. YAML, GNU PO, XLIFF and Android XML are planned for v0.2+. Pure Python; only the `mcp` SDK is required, no system binaries.

## License

MIT
