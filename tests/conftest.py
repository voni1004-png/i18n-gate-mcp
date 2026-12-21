from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def w(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8", newline="")
    return path


def jdump(obj, indent=2) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=indent) + "\n"


EN_FLAT = {
    "title": "Welcome back",
    "greeting": "Hello {name}",
    "items": "{count, plural, one {# item} other {# items}}",
    "progress": "{{done}} of {{total}}",
    "disk": "%d files copied",
    "tpl": "Hi ${user}",
    "terms": "Read the <a>terms</a> first",
    "save": "Save changes",
    "brand": "ACME",
    "pct": "Save 50% today",
}

KO_FLAT_OK = {
    "title": "다시 오신 것을 환영합니다",
    "greeting": "{name}님, 안녕하세요",
    "items": "{count, plural, other {# 개 항목}}",
    "progress": "{{total}} 중 {{done}}",
    "disk": "파일 %d개 복사됨",
    "tpl": "안녕하세요 ${user}",
    "terms": "먼저 <a>약관</a>을 읽어 주세요",
    "save": "변경 사항 저장",
    "brand": "ACME",
    "pct": "오늘 50% 할인",
}

EN_NESTED = {
    "app": {"title": "Welcome back", "menu": {"file": "File", "edit": "Edit"}},
    "hello": "Hello {name}",
}

KO_NESTED_OK = {
    "app": {"title": "다시 오신 것을 환영합니다", "menu": {"file": "파일", "edit": "편집"}},
    "hello": "{name}님, 안녕하세요",
}

EN_ARB = """{
  "@@locale": "en",
  "hello": "Hello {name}",
  "@hello": {
    "description": "Greeting on the home screen",
    "placeholders": {"name": {"type": "String"}}
  },
  "bye": "Goodbye",
  "items": "{count, plural, one {{count} item} other {{count} items}}"
}
"""

KO_ARB_OK = """{
  "@@locale": "ko",
  "hello": "{name}님, 안녕하세요",
  "@hello": {
    "description": "홈 화면 인사말"
  },
  "bye": "안녕히 가세요",
  "items": "{count, plural, other {{count}개 항목}}"
}
"""


@pytest.fixture()
def loc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("I18N_GATE_ALLOWED_DIRS", str(tmp_path))
    monkeypatch.delenv("I18N_GATE_MAX_FILE_BYTES", raising=False)
    w(tmp_path / "en.json", jdump(EN_FLAT))
    w(tmp_path / "ko.json", jdump(KO_FLAT_OK))
    w(tmp_path / "nested_en.json", jdump(EN_NESTED))
    w(tmp_path / "nested_ko.json", jdump(KO_NESTED_OK))
    w(tmp_path / "app_en.arb", EN_ARB)
    w(tmp_path / "app_ko.arb", KO_ARB_OK)
    return tmp_path


def codes(res: dict) -> list[str]:
    return [i["code"] for i in res["issues"]]
