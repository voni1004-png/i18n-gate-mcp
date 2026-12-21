from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import codes, jdump, w
from i18n_gate_mcp import service as svc
from i18n_gate_mcp.placeholders import analyze, compare
from i18n_gate_mcp.service import visual_width


def call(tool, fn, **kw):
    return svc.run_guarded(tool, fn, **kw)


# ---------------------------------------------------------------- normal samples: zero false positives

@pytest.mark.parametrize("src,tgt", [("en.json", "ko.json"), ("nested_en.json", "nested_ko.json"), ("app_en.arb", "app_ko.arb")])
def test_normal_samples_have_no_findings(loc: Path, src: str, tgt: str) -> None:
    for fn, name in ((svc.i18n_audit_locales, "audit"), (svc.i18n_check_placeholders, "ph"), (svc.i18n_check_glossary_length, "gl")):
        r = call(name, fn, source_path=src, target_paths=[tgt])
        assert r["status"] == "PASS", (name, r["issues"])
        assert r["issues"] == []
    r = call("x", svc.i18n_extract_missing, source_path=src, target_paths=tgt)
    assert r["data"]["items"] == []


def test_directory_target_and_envelope_shape(loc: Path) -> None:
    r = call("i18n_audit_locales", svc.i18n_audit_locales, source_path="en.json", target_paths=".")
    for k in ("schema_version", "ok", "tool", "status", "summary", "issues", "data", "next_action", "truncated"):
        assert k in r
    files = {t["file"] for t in r["data"]["targets"]}
    assert "ko.json" in files and "en.json" not in files


def test_same_language_copy_is_not_untranslated(loc: Path) -> None:
    w(loc / "en-US.json", (loc / "en.json").read_text(encoding="utf-8"))
    r = call("a", svc.i18n_audit_locales, source_path="en.json", target_paths="en-US.json")
    assert "I18N_W110" not in codes(r)


# ---------------------------------------------------------------- defects: zero misses

def test_audit_detects_all_defect_kinds(loc: Path) -> None:
    bad = {
        "title": "Welcome back",          # untranslated copy
        "greeting": "{name}님, 안녕하세요",
        "items": "",                       # empty
        "progress": 3,                     # type mismatch
        "disk": "%d files copied",         # untranslated copy
        "tpl": "안녕하세요 ${user}",
        "terms": "먼저 <a>약관</a>을 읽어 주세요",
        "save": "변경 사항 저장",
        "orphan": "고아 키",
    }
    w(loc / "ko_bad.json", jdump(bad))
    r = call("a", svc.i18n_audit_locales, source_path="en.json", target_paths="ko_bad.json", verbose=True)
    c = codes(r)
    assert r["status"] == "FAIL"
    assert c.count("I18N_E103") == 2  # brand, pct missing
    assert "I18N_E105" in c
    assert "I18N_E106" in c
    assert "I18N_W108" in c
    assert c.count("I18N_W110") == 2
    t = r["data"]["targets"][0]
    assert set(t["missing_keys"]) == {"brand", "pct"}


def test_duplicate_keys_and_syntax_errors(loc: Path) -> None:
    w(loc / "ko_dup.json", '{\n  "title": "a",\n  "title": "b"\n}\n')
    r = call("a", svc.i18n_audit_locales, source_path="en.json", target_paths="ko_dup.json")
    assert "I18N_E107" in codes(r)
    w(loc / "ko_syn.json", '{\n  "title": "a",\n}\n')
    r = call("a", svc.i18n_audit_locales, source_path="en.json", target_paths="ko_syn.json")
    assert "I18N_E101" in codes(r)
    w(loc / "ko_arr.json", '[1, 2]')
    r = call("a", svc.i18n_audit_locales, source_path="en.json", target_paths="ko_arr.json")
    assert "I18N_E102" in codes(r)


def test_nested_structure_mismatch(loc: Path) -> None:
    w(loc / "nested_ko_bad.json", jdump({"app": "앱", "hello": "{name}님, 안녕하세요"}))
    r = call("a", svc.i18n_audit_locales, source_path="nested_en.json", target_paths="nested_ko_bad.json")
    assert "I18N_E109" in codes(r)


def test_arb_orphan_metadata(loc: Path) -> None:
    w(loc / "app_ko_bad.arb", '{\n  "@@locale": "ko",\n  "hello": "안녕",\n  "@gone": {"description": "x"}\n}\n')
    r = call("a", svc.i18n_audit_locales, source_path="app_en.arb", target_paths="app_ko_bad.arb")
    assert "I18N_W112" in codes(r)


# ---------------------------------------------------------------- placeholders

def _cmp(src: str, tgt: str, loc_: str | None = None):
    return [f.code for f in compare(analyze(src), analyze(tgt), loc_)]


@pytest.mark.parametrize(
    "src,tgt,expected",
    [
        ("Hello {name}", "안녕", "I18N_E211"),
        ("Hello {name}", "안녕 {nom}", "I18N_E212"),
        ("{{count}} items", "항목", "I18N_E211"),
        ("%d files", "%s 파일", "I18N_E211"),
        (r"%1$s of %2$s", r"%1$s", "I18N_E211"),
        ("Hi ${user}", "안녕", "I18N_E211"),
        ("Read <a>terms</a>", "약관 읽기", "I18N_E223"),
        ("{count, plural, one {one} other {other}", "x", "I18N_E201"),
        ("{n, plural, one {a}}", "x", "I18N_E206"),
        ("{n, plural, ones {a} other {b}}", "x", "I18N_E205"),
        ("Hello }", "x", "I18N_E201"),
        ("{n, plural, one {a} other {b}}", "{n, select, a {b} other {c}}", "I18N_E213"),
    ],
)
def test_placeholder_defects(src: str, tgt: str, expected: str) -> None:
    assert expected in _cmp(src, tgt) or expected in [f.code for f in analyze(src).findings], (src, _cmp(src, tgt))


@pytest.mark.parametrize(
    "s",
    [
        "Save 50% today", "100%", "10% of users", "Price $5 and $ 10", "a < b and c > d", "mail help@example.com",
        "Don't stop {name}", "It''s {x}", "'{literal}' and {real}", "{g, select, male {He} female {She} other {They}}",
        "{n, plural, offset:1 =0 {none} one {# one} other {# many}}", "{v, number, ::currency/USD}", "<b>bold</b> <br/> <0>x</0>",
        "{{count}} / {{total}}", "${a} ${b}", "Visit https://example.com/%20x",
    ],
)
def test_placeholder_valid_strings_no_syntax_findings(s: str) -> None:
    assert analyze(s).findings == [], (s, analyze(s).findings)


def test_icu_plural_categories_warning_for_russian() -> None:
    assert "I18N_W214" in _cmp("{n, plural, one {#} other {#}}", "{n, plural, other {#}}", "ru")
    assert "I18N_W214" not in _cmp("{n, plural, one {#} other {#}}", "{n, plural, other {#}}", "ko")


def test_placeholder_tool_reports_mismatch(loc: Path) -> None:
    bad = json.loads((loc / "ko.json").read_text(encoding="utf-8"))
    bad["greeting"] = "안녕하세요"
    bad["disk"] = "%s개 파일"
    bad["terms"] = "먼저 약관을 읽어 주세요"
    w(loc / "ko_ph.json", jdump(bad))
    r = call("p", svc.i18n_check_placeholders, source_path="en.json", target_paths="ko_ph.json")
    keys = {i["location"]["key"] for i in r["issues"]}
    assert {"greeting", "disk", "terms"} <= keys
    assert r["status"] == "FAIL"


# ---------------------------------------------------------------- glossary & length

def test_glossary_and_length(loc: Path) -> None:
    bad = json.loads((loc / "ko.json").read_text(encoding="utf-8"))
    bad["save"] = "세이브"  # forbidden translation
    bad["brand"] = "아크메"  # brand translated
    bad["title"] = "다시 오신 것을 환영합니다 그리고 매우 매우 매우 매우 매우 매우 매우 긴 문장입니다 정말로 깁니다"
    w(loc / "ko_gl.json", jdump(bad))
    g = {
        "terms": [{"source": "Save", "targets": {"ko": ["저장"]}, "forbidden": {"ko": ["세이브"]}}],
        "do_not_translate": ["ACME"],
    }
    r = call("g", svc.i18n_check_glossary_length, source_path="en.json", target_paths="ko_gl.json", glossary=g)
    c = codes(r)
    assert "I18N_E302" in c and "I18N_E303" in c and "I18N_W305" in c
    # required term missing
    bad["save"] = "보관하기"
    w(loc / "ko_gl.json", jdump(bad))
    r = call("g", svc.i18n_check_glossary_length, source_path="en.json", target_paths="ko_gl.json", glossary=g)
    assert "I18N_W301" in codes(r)
    r = call("g", svc.i18n_check_glossary_length, source_path="en.json", target_paths="ko_gl.json", glossary_path=None, max_length=5)
    assert "I18N_W304" in codes(r)


def test_visual_width() -> None:
    assert visual_width("abc") == 3
    assert visual_width("한글") == 4
    assert visual_width("e\u0301") == 1


# ---------------------------------------------------------------- extract

def test_extract_batches_only_pending_keys(loc: Path) -> None:
    bad = json.loads((loc / "ko.json").read_text(encoding="utf-8"))
    del bad["items"]
    bad["greeting"] = ""
    bad["title"] = "Welcome back"
    w(loc / "ko_x.json", jdump(bad))
    r = call("e", svc.i18n_extract_missing, source_path="en.json", target_paths="ko_x.json", batch_size=2)
    items = r["data"]["items"]
    assert len(items) == 2 and r["data"]["next_offset"] == 2
    r2 = call("e", svc.i18n_extract_missing, source_path="en.json", target_paths="ko_x.json", batch_size=10)
    reasons = {i["key"]: i["reason"] for i in r2["data"]["items"]}
    assert reasons == {"title": "untranslated", "greeting": "empty", "items": "missing"}
    it = next(i for i in r2["data"]["items"] if i["key"] == "items")
    assert it["placeholders"] == ["{count, plural}"]
    a = call("e", svc.i18n_extract_missing, source_path="app_en.arb", target_paths="app_ko.arb")
    assert a["data"]["items"] == []


def test_extract_includes_arb_description(loc: Path) -> None:
    w(loc / "app_ja.arb", '{\n  "@@locale": "ja",\n  "bye": "さようなら"\n}\n')
    r = call("e", svc.i18n_extract_missing, source_path="app_en.arb", target_paths="app_ja.arb")
    hello = next(i for i in r["data"]["items"] if i["key"] == "hello")
    assert hello["description"] == "Greeting on the home screen"


# ---------------------------------------------------------------- patch

def test_patch_dry_run_does_not_write(loc: Path) -> None:
    before = (loc / "ko.json").read_bytes()
    r = call("p", svc.i18n_patch_lossless, target_path="ko.json", patches={"title": "새 제목"}, allow_overwrite=True)
    assert r["data"]["dry_run"] is True and r["data"]["written"] is False
    assert (loc / "ko.json").read_bytes() == before


def test_patch_preserves_format_and_arb_metadata(loc: Path) -> None:
    raw = '\ufeff{\r\n    "@@locale": "ko",\r\n    "hello": "안녕 {name}",\r\n    "@hello": {\r\n        "description": "인사"\r\n    }\r\n}\r\n'
    w(loc / "app_ko2.arb", raw)
    r = call("p", svc.i18n_patch_lossless, target_path="app_ko2.arb", patches={"bye": "안녕히 가세요", "hello": "반가워요 {name}"}, source_path="app_en.arb", dry_run=False, allow_overwrite=True, replace_existing=True)
    assert r["data"]["written"] is True, r
    out = (loc / "app_ko2.arb").read_text(encoding="utf-8", newline="")
    assert out == '\ufeff{\r\n    "@@locale": "ko",\r\n    "hello": "반가워요 {name}",\r\n    "@hello": {\r\n        "description": "인사"\r\n    },\r\n    "bye": "안녕히 가세요"\r\n}\r\n'


def test_patch_nested_insert_and_conflict(loc: Path) -> None:
    r = call("p", svc.i18n_patch_lossless, target_path="nested_ko.json", patches={"app.menu.view": "보기", "help.title": "도움말"}, source_path=None, dry_run=False, allow_overwrite=True)
    assert r["data"]["added"] == ["app.menu.view", "help.title"], r
    data = json.loads((loc / "nested_ko.json").read_text(encoding="utf-8"))
    assert data["app"]["menu"]["view"] == "보기" and data["help"]["title"] == "도움말"
    assert list(data) == ["app", "hello", "help"]
    r = call("p", svc.i18n_patch_lossless, target_path="nested_ko.json", patches={"app": "충돌"}, dry_run=False, allow_overwrite=True)
    assert "I18N_E403" in codes(r)
    assert json.loads((loc / "nested_ko.json").read_text(encoding="utf-8"))["app"]["title"]


def test_patch_does_not_overwrite_existing_translation_by_default(loc: Path) -> None:
    r = call("p", svc.i18n_patch_lossless, target_path="ko.json", patches={"title": "다른 제목"}, dry_run=False, output_path="ko_out.json")
    assert "I18N_W405" in codes(r)
    assert json.loads((loc / "ko_out.json").read_text(encoding="utf-8"))["title"] == "다시 오신 것을 환영합니다"


def test_patch_fills_empty_value_without_overwrite_flag(loc: Path) -> None:
    d = json.loads((loc / "ko.json").read_text(encoding="utf-8"))
    d["title"] = ""
    w(loc / "ko_e.json", jdump(d))
    r = call("p", svc.i18n_patch_lossless, target_path="ko_e.json", patches={"title": "다시 오신 것을 환영합니다"}, dry_run=False, allow_overwrite=True)
    assert r["data"]["updated"] == ["title"]


def test_patch_rechecks_placeholders(loc: Path) -> None:
    r = call("p", svc.i18n_patch_lossless, target_path="ko.json", patches={"greeting": "안녕하세요"}, source_path="en.json", allow_overwrite=True, replace_existing=True)
    assert "I18N_E211" in codes(r)


def test_patch_rejects_unknown_source_key_and_bad_input(loc: Path) -> None:
    r = call("p", svc.i18n_patch_lossless, target_path="ko.json", patches={"nope": "x"}, source_path="en.json")
    assert "I18N_W402" in codes(r)
    r = call("p", svc.i18n_patch_lossless, target_path="ko.json", patches={"title": 3})
    assert codes(r) == ["I18N_E401"]
    r = call("p", svc.i18n_patch_lossless, target_path="ko.json", patches={"@title": "x"})
    assert codes(r) == ["I18N_E401"]


def test_patch_output_path_existing_blocked(loc: Path) -> None:
    w(loc / "exists.json", "{}\n")
    r = call("p", svc.i18n_patch_lossless, target_path="ko.json", patches={"pct": "x"}, output_path="exists.json", dry_run=False)
    assert codes(r) == ["I18N_S008"]
    r = call("p", svc.i18n_patch_lossless, target_path="ko.json", patches={"title": "x"}, dry_run=False, replace_existing=True)
    assert codes(r) == ["I18N_S008"]  # replacing an existing translation in place needs allow_overwrite
    r = call("p", svc.i18n_patch_lossless, target_path="ko.json", patches={"title": "x"}, dry_run=False)
    assert "I18N_W405" in codes(r) and r["data"]["written"] is False or r["data"]["written"] is True
