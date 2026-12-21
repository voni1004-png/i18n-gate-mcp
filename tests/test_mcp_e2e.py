"""Real MCP stdio client-server end-to-end tests for i18n-gate-mcp."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

TOOLS = ["i18n_audit_locales", "i18n_check_glossary_length", "i18n_check_placeholders", "i18n_extract_missing", "i18n_patch_lossless"]


def _payload(result) -> dict:
    if getattr(result, "structuredContent", None):
        sc = result.structuredContent
        if isinstance(sc, dict) and "result" in sc and isinstance(sc["result"], str):
            return json.loads(sc["result"])
    return json.loads(result.content[0].text)


def test_mcp_stdio_all_5_tools_e2e(loc: Path) -> None:
    bad = json.loads((loc / "ko.json").read_text(encoding="utf-8"))
    del bad["items"]
    bad["greeting"] = "안녕하세요"
    (loc / "ko.json").write_text(json.dumps(bad, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    async def _run() -> None:
        env = dict(os.environ)
        env["I18N_GATE_ALLOWED_DIRS"] = str(loc)
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
        params = StdioServerParameters(command=sys.executable, args=["-m", "i18n_gate_mcp"], env=env, cwd=str(loc))
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                tools = await session.list_tools()
                assert sorted(t.name for t in tools.tools) == TOOLS
                for t in tools.tools:
                    assert t.description and t.inputSchema

                results = {}
                calls = [
                    ("i18n_audit_locales", {"source_path": "en.json", "target_paths": ["ko.json", "app_ko.arb"]}),
                    ("i18n_check_placeholders", {"source_path": "en.json", "target_paths": "ko.json"}),
                    ("i18n_check_glossary_length", {"source_path": "en.json", "target_paths": ["ko.json"], "glossary": {"do_not_translate": ["ACME"]}}),
                    ("i18n_extract_missing", {"source_path": "en.json", "target_paths": ["ko.json"]}),
                    ("i18n_patch_lossless", {"target_path": "ko.json", "patches": {"items": "{count, plural, other {# 개 항목}}", "greeting": "{name}님, 안녕하세요"}, "source_path": "en.json"}),
                ]
                for name, args in calls:
                    res = _payload(await session.call_tool(name, args))
                    for key in ("schema_version", "ok", "tool", "status", "summary", "issues", "data", "next_action", "truncated"):
                        assert key in res, (name, key)
                    assert str(loc) not in json.dumps(res)
                    results[name] = res
                assert results["i18n_audit_locales"]["status"] == "FAIL"
                assert results["i18n_check_placeholders"]["status"] == "FAIL"
                assert results["i18n_check_glossary_length"]["status"] == "PASS"
                items = results["i18n_extract_missing"]["data"]["items"]
                assert {i["key"] for i in items} == {"items"}
                assert results["i18n_patch_lossless"]["data"]["dry_run"] is True
                # security block through MCP
                res = _payload(await session.call_tool("i18n_audit_locales", {"source_path": "../x.json", "target_paths": "ko.json"}))
                assert res["ok"] is False and res["issues"][0]["code"] == "I18N_S002"
                # apply patch for real
                res = _payload(await session.call_tool("i18n_patch_lossless", {"target_path": "ko.json", "patches": {"items": "{count, plural, other {# 개 항목}}", "greeting": "{name}님, 안녕하세요"}, "source_path": "en.json", "dry_run": False, "allow_overwrite": True, "replace_existing": True}))
                assert res["data"]["written"] is True
                res = _payload(await session.call_tool("i18n_audit_locales", {"source_path": "en.json", "target_paths": "ko.json"}))
                assert res["status"] == "PASS", json.dumps(res, ensure_ascii=False)
                res = _payload(await session.call_tool("i18n_check_placeholders", {"source_path": "en.json", "target_paths": "ko.json"}))
                assert res["status"] == "PASS", json.dumps(res, ensure_ascii=False)

    import asyncio

    asyncio.run(_run())


def test_cli_exit_codes_and_json(loc: Path) -> None:
    env = dict(os.environ)
    env["I18N_GATE_ALLOWED_DIRS"] = str(loc)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    p = subprocess.run([sys.executable, "-m", "i18n_gate_mcp.cli", "audit", "en.json", "ko.json", "--json"], cwd=loc, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout)["status"] == "PASS"
    p = subprocess.run([sys.executable, "-m", "i18n_gate_mcp.cli", "audit", "../x.json", "ko.json", "--json"], cwd=loc, env=env, capture_output=True, text=True)
    assert p.returncode == 3
    (loc / "patch.json").write_text(json.dumps({"title": "새 제목"}), encoding="utf-8")
    p = subprocess.run([sys.executable, "-m", "i18n_gate_mcp.cli", "patch", "ko.json", "--patches", "patch.json", "--json"], cwd=loc, env=env, capture_output=True, text=True)
    assert json.loads(p.stdout)["data"]["dry_run"] is True
    p = subprocess.run([sys.executable, "-m", "i18n_gate_mcp.cli", "--version"], cwd=loc, env=env, capture_output=True, text=True)
    assert "0.1.0" in p.stdout
