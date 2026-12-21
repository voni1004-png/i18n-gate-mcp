from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from conftest import codes, jdump, w
from i18n_gate_mcp import service as svc
from i18n_gate_mcp.placeholders import analyze

BS = chr(92)


def call(tool, fn, **kw):
    return svc.run_guarded(tool, fn, **kw)


READ_ATTACKS = {
    "parent_traversal": ("../outside/secret.json", {"I18N_S002"}),
    "nested_traversal": ("sub/../../outside/secret.json", {"I18N_S002"}),
    "unc_forward": ("//server/share/secret.json", {"I18N_S004"}),
    "unc_back": (BS + BS + "server" + BS + "share" + BS + "secret.json", {"I18N_S004", "I18N_S002"}),
    "url_https": ("https://example.com/secret.json", {"I18N_S004"}),
    "url_file": ("file:///etc/passwd", {"I18N_S004"}),
    "home_tilde": ("~/secret.json", {"I18N_S001"}),
    "reserved_nul": ("NUL.json", {"I18N_S005"}),
    "reserved_con": ("CON", {"I18N_S005"}),
    "ads_colon": ("en.json:stream", {"I18N_S005"}),
    "control_char": ("en" + chr(0) + ".json", {"I18N_S006"}),
    "trailing_dot": ("en.json.", {"I18N_S005"}),
    "empty": ("", {"I18N_S006"}),
}


@pytest.mark.parametrize("name", sorted(READ_ATTACKS))
def test_read_path_attacks_blocked_on_all_read_tools(loc: Path, name: str) -> None:
    bad, expected = READ_ATTACKS[name]
    for fn, kw in (
        (svc.i18n_audit_locales, {"source_path": bad, "target_paths": "ko.json"}),
        (svc.i18n_audit_locales, {"source_path": "en.json", "target_paths": [bad]}),
        (svc.i18n_check_placeholders, {"source_path": "en.json", "target_paths": bad}),
        (svc.i18n_check_glossary_length, {"source_path": "en.json", "target_paths": [bad]}),
        (svc.i18n_extract_missing, {"source_path": bad, "target_paths": "ko.json"}),
    ):
        r = call("t", fn, **kw)
        assert r["ok"] is False and r["status"] == "FAIL", (name, r)
        assert set(codes(r)) & expected, (name, codes(r))
        blob = json.dumps(r, ensure_ascii=False)
        assert str(loc) not in blob and "/etc/passwd" not in blob


def test_absolute_path_outside_allowed_dir(loc: Path, tmp_path_factory) -> None:
    other = tmp_path_factory.mktemp("outside")
    w(other / "x.json", "{}")
    r = call("t", svc.i18n_audit_locales, source_path=str(other / "x.json"), target_paths="ko.json")
    assert codes(r) == ["I18N_S001"]
    assert str(other) not in json.dumps(r)


def test_symlink_file_and_directory_blocked(loc: Path) -> None:
    outside = loc.parent / (loc.name + "_outside")
    outside.mkdir(exist_ok=True)
    w(outside / "secret.json", '{"a": "b"}')
    try:
        os.symlink(outside / "secret.json", loc / "link.json")
        os.symlink(outside, loc / "linkdir")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not supported")
    r = call("t", svc.i18n_audit_locales, source_path="link.json", target_paths="ko.json")
    assert codes(r) == ["I18N_S003"]
    r = call("t", svc.i18n_audit_locales, source_path="linkdir/secret.json", target_paths="ko.json")
    assert codes(r) == ["I18N_S003"]
    # symlink output
    os.symlink(outside / "secret.json", loc / "outlink.json")
    r = call("p", svc.i18n_patch_lossless, target_path="ko.json", patches={"title": "x"}, output_path="outlink.json", dry_run=False, allow_overwrite=True)
    assert codes(r) == ["I18N_S003"]
    assert (outside / "secret.json").read_text() == '{"a": "b"}'


def test_size_cap(loc: Path, monkeypatch) -> None:
    monkeypatch.setenv("I18N_GATE_MAX_FILE_BYTES", "200")
    w(loc / "big.json", jdump({f"k{i}": "value value value" for i in range(50)}))
    r = call("t", svc.i18n_audit_locales, source_path="big.json", target_paths="ko.json")
    assert codes(r) == ["I18N_S007"]


def test_depth_limit(loc: Path) -> None:
    deep = "[" * 200 + "]" * 200
    w(loc / "deep.json", '{"a": ' + deep + "}")
    r = call("t", svc.i18n_audit_locales, source_path="deep.json", target_paths="ko.json")
    assert "I18N_S011" in codes(r)


def test_overwrite_protection(loc: Path) -> None:
    w(loc / "taken.json", "{}\n")
    r = call("p", svc.i18n_patch_lossless, target_path="ko.json", patches={"title": "x"}, output_path="taken.json", dry_run=False)
    assert codes(r) == ["I18N_S008"]
    assert (loc / "taken.json").read_text() == "{}\n"
    before = (loc / "ko.json").read_bytes()
    r = call("p", svc.i18n_patch_lossless, target_path="ko.json", patches={"title": "x"}, dry_run=False, replace_existing=True)
    assert codes(r) == ["I18N_S008"]
    assert (loc / "ko.json").read_bytes() == before
    r = call("p", svc.i18n_patch_lossless, target_path="ko.json", patches={"title": "x"}, output_path="../escape.json", dry_run=False)
    assert codes(r) == ["I18N_S002"]
    r = call("p", svc.i18n_patch_lossless, target_path="ko.json", patches={"title": "x"}, output_path="out.txt", dry_run=False)
    assert codes(r) == ["I18N_E003"]


def test_patch_output_is_atomic_and_leaves_no_temp_files(loc: Path) -> None:
    r = call("p", svc.i18n_patch_lossless, target_path="ko.json", patches={"title": "새 제목입니다"}, output_path="fresh.json", dry_run=False)
    assert r["data"]["written"] is True
    assert not [p for p in loc.iterdir() if p.name.startswith(".i18n_gate_tmp_")]


def test_hostile_strings_do_not_cause_redos() -> None:
    payloads = [
        "{" * 5000,
        "}" * 5000,
        "{{" * 3000,
        "%" * 5000,
        "%1$" * 2000,
        "<a " * 3000,
        "'" * 5000,
        "{a, plural, " * 1000,
        "[" * 3000 + "](x)" * 3000,
        "$ {" * 2000,
    ]
    t0 = time.monotonic()
    for p in payloads:
        analyze(p)
    assert time.monotonic() - t0 < 5.0


def test_too_many_targets_rejected(loc: Path) -> None:
    r = call("t", svc.i18n_audit_locales, source_path="en.json", target_paths=["ko.json"] * 1 + [f"t{i}.json" for i in range(60)])
    assert r["ok"] is False


def test_unsupported_extension(loc: Path) -> None:
    w(loc / "en.yaml", "a: b\n")
    r = call("t", svc.i18n_audit_locales, source_path="en.yaml", target_paths="ko.json")
    assert codes(r) == ["I18N_E003"]
