from __future__ import annotations

import json
import os
import time
from pathlib import Path

from conftest import codes, jdump, w
from i18n_gate_mcp import security as sec
from i18n_gate_mcp import service as svc
from i18n_gate_mcp.placeholders import analyze, compare

BS = chr(92)


def call(tool, fn, **kw):
    return svc.run_guarded(tool, fn, **kw)


def test_mixed_slash_unc_blocked() -> None:
    for p in ("/" + BS + "server/share/en.json", BS + "/server/share/en.json", BS + BS + "server/share/en.json", "//server/share/en.json"):
        try:
            sec.check_raw_path(p)
        except sec.SecurityError as e:
            assert e.code == "I18N_S004", p
        else:
            raise AssertionError(p)


def test_bidi_control_in_path_blocked() -> None:
    try:
        sec.check_raw_path("en\u202e.json")
    except sec.SecurityError as e:
        assert e.code == "I18N_S006"
    else:
        raise AssertionError("bidi not blocked")


def test_redos_payloads_are_linear() -> None:
    for p in ("%" + "0" * 19990 + "!", "{{a," + " " * 19990 + "!", "{{" + " " * 19990 + "x", "{a, plural," + " " * 15000):
        t0 = time.monotonic()
        analyze(p)
        assert time.monotonic() - t0 < 1.0, p[:10]


def test_icu_body_starting_with_nested_argument_is_not_double_brace() -> None:
    for s in ("{gender, select, male {{name}} other {{name}}}", "{count, plural, one {{count}} other {{count} items}}"):
        a = analyze(s)
        assert a.findings == [], (s, a.findings)
        assert dict(a.double) == {}
        assert "name" in a.args or "count" in a.args
    assert dict(analyze("{{count}} items").double) == {"count": 1}


def test_printf_false_positives_and_true_positives() -> None:
    for s in ("50%off", "100%safe", "50%discount", "Visit https://example.com/%20x"):
        assert dict(analyze(s).printf) == {}, s
    assert dict(analyze("%d files").printf) == {"%d": 1}
    assert dict(analyze("파일 %d개").printf) == {"%d": 1}
    assert dict(analyze("%1$s / %2$s").printf) == {"%1$s": 1, "%2$s": 1}


def test_unterminated_quote_type_change_and_tag_counts() -> None:
    assert "I18N_E208" in [f.code for f in analyze("Literal '{unclosed and {real}").findings]
    assert analyze("Don't stop {name}").findings == []
    assert "I18N_E213" in [f.code for f in compare(analyze("{g, select, m {He} other {They}}"), analyze("{g}"))]
    assert "I18N_E223" in [f.code for f in compare(analyze("<b>a</b> <b>b</b>"), analyze("<b>a</b> b"))]


def test_placeholder_only_strings_are_not_untranslated() -> None:
    for s in ("{first} {last}", "{{done}} / {{total}}", "<b>{name}</b>"):
        assert not svc._copy_candidate(s), s
    assert svc._copy_candidate("Welcome back")


def test_locale_inference_directory_style(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("I18N_GATE_ALLOWED_DIRS", str(tmp_path))
    (tmp_path / "en").mkdir()
    (tmp_path / "ko").mkdir()
    w(tmp_path / "en" / "ui.json", jdump({"title": "Welcome back", "save": "Save changes"}))
    w(tmp_path / "ko" / "ui.json", jdump({"title": "Welcome back", "save": "Save changes"}))
    r = call("a", svc.i18n_audit_locales, source_path="en/ui.json", target_paths="ko/ui.json")
    assert r["data"]["source"]["locale"] == "en"
    assert r["data"]["targets"][0]["locale"] == "ko"
    assert codes(r).count("I18N_W110") == 2


def test_brand_terms_suppress_untranslated_warning(loc: Path) -> None:
    d = json.loads((loc / "ko.json").read_text(encoding="utf-8"))
    d["title"] = "Welcome back"
    w(loc / "ko_b.json", jdump(d))
    r = call("a", svc.i18n_audit_locales, source_path="en.json", target_paths="ko_b.json")
    assert "I18N_W110" in codes(r)
    r = call("a", svc.i18n_audit_locales, source_path="en.json", target_paths="ko_b.json", brand_terms=["Welcome back"])
    assert "I18N_W110" not in codes(r)


def test_empty_nested_object_patch(loc: Path) -> None:
    w(loc / "e.json", '{"app": {}, "other": {"x": "1"}}\n')
    r = call("p", svc.i18n_patch_lossless, target_path="e.json", patches={"app.title": "Title"}, dry_run=False, allow_overwrite=True)
    assert r["data"]["written"] is True, r
    assert json.loads((loc / "e.json").read_text())["app"] == {"title": "Title"}
    w(loc / "e2.json", '{"app": {}}\n')
    r = call("p", svc.i18n_patch_lossless, target_path="e2.json", patches={"app.title": "Title"}, dry_run=False, allow_overwrite=True)
    assert r["data"]["written"] is True, r
    assert json.loads((loc / "e2.json").read_text()) == {"app": {"title": "Title"}}


def test_patch_blocked_when_revalidation_finds_errors(loc: Path) -> None:
    before = (loc / "ko.json").read_bytes()
    r = call("p", svc.i18n_patch_lossless, target_path="ko.json", patches={"greeting": "안녕하세요"}, source_path="en.json", dry_run=False, allow_overwrite=True, replace_existing=True)
    assert r["data"]["written"] is False and r["data"]["blocked_by_validation"] is True
    assert "I18N_E406" in codes(r)
    assert (loc / "ko.json").read_bytes() == before
    r = call("p", svc.i18n_patch_lossless, target_path="ko.json", patches={"brand": "{count, plural, one {broken"}, dry_run=False, allow_overwrite=True, replace_existing=True)
    assert r["data"]["written"] is False
    assert (loc / "ko.json").read_bytes() == before


def test_in_place_addition_without_allow_overwrite_and_existing_protected(loc: Path) -> None:
    d = json.loads((loc / "ko.json").read_text(encoding="utf-8"))
    del d["pct"]
    w(loc / "ko_m.json", jdump(d))
    r = call("p", svc.i18n_patch_lossless, target_path="ko_m.json", patches={"pct": "오늘 50% 할인", "title": "다른 제목"}, dry_run=False)
    assert r["data"]["written"] is True, r
    out = json.loads((loc / "ko_m.json").read_text(encoding="utf-8"))
    assert out["pct"] == "오늘 50% 할인"
    assert out["title"] == "다시 오신 것을 환영합니다"
    assert "I18N_W405" in codes(r)


def test_file_mode_preserved(loc: Path) -> None:
    os.chmod(loc / "ko.json", 0o640)
    r = call("p", svc.i18n_patch_lossless, target_path="ko.json", patches={"pct": "x"}, dry_run=False, allow_overwrite=True, replace_existing=True)
    assert r["data"]["written"] is True
    assert (loc / "ko.json").stat().st_mode & 0o777 == 0o640


def test_missing_keys_capped(loc: Path) -> None:
    w(loc / "big_en.json", jdump({f"k{i}": f"Text number {i} here" for i in range(60)}))
    w(loc / "big_ko.json", "{}\n")
    r = call("a", svc.i18n_audit_locales, source_path="big_en.json", target_paths="big_ko.json")
    t = r["data"]["targets"][0]
    assert len(t["missing_keys"]) == 20 and t["missing_keys_truncated"] is True and r["truncated"] is True
    assert len(r["issues"]) == 20


def test_zero_padded_printf_detected_and_strip_regex_linear() -> None:
    for s in ("%02d:%02d", "Code %04d", "Val %05.2f", "%-05d", "%1$02d"):
        assert analyze(s).printf, s
    assert "I18N_E211" in [f.code for f in compare(analyze("%02d:%02d"), analyze("시간"))]
    t0 = time.monotonic()
    svc._copy_candidate("%" + "0" * 19990 + "!")
    analyze("%" + "0" * 19990 + "!")
    assert time.monotonic() - t0 < 1.0
    assert svc._strip_placeholders("%1$s and ${var}").strip() == "and"
