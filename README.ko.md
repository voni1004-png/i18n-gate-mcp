<!-- mcp-name: io.github.voni1004-png/i18n-gate-mcp -->
# i18n-gate-mcp
[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-voni1004-png-i18n-gate-mcp-dca31a2d/badge.svg)](https://www.tensorblock.co/mcp/servers/github-voni1004-png-i18n-gate-mcp-dca31a2d)


[English README](README.md)

**AI 에이전트용 다국어(JSON 평면/중첩, Flutter ARB) 로컬라이제이션 게이트.** 누락·잉여·빈 값·중복·미번역 키를 찾고, 플레이스홀더와 ICU MessageFormat을 검증하며, 용어집·UI 길이 규칙을 점검하고, 번역이 필요한 키만 소량 추출한 뒤, **키 순서·들여쓰기·줄바꿈·ARB `@key` 메타데이터를 보존한 채** 번역을 병합합니다.

## AI 에이전트용 즉시 실행 (GitHub)

```bash
uvx --from git+https://github.com/voni1004-png/i18n-gate-mcp.git i18n-gate-mcp     # MCP 서버 (stdio)
uvx --from git+https://github.com/voni1004-png/i18n-gate-mcp.git i18n-gate audit locales/en.json locales/ko.json --json
```

## 권장 작업 흐름

`i18n_audit_locales` → `i18n_extract_missing`(소량 배치) → 번역 → `i18n_patch_lossless`(dry-run 후 쓰기) → `i18n_check_placeholders` + `i18n_check_glossary_length` → `i18n_audit_locales`

## MCP 툴 5종

| 툴 | 기능 |
| :--- | :--- |
| `i18n_audit_locales` | 기준 로케일 대비 누락 키, 잉여(고아) 키, 빈 값, 타입·구조 불일치, 중복 키, 구문 오류, 원문 복사(미번역) 의심, ARB 고아 메타데이터 감사 |
| `i18n_check_placeholders` | `{name}`, `{{count}}`, `%s`/`%d`/`%1$s`, `${var}`, ICU plural/select/selectordinal(브레이스 균형·카테고리·other 필수·변수명·CLDR 복수 카테고리), HTML/마크다운 인라인 태그 보존 검증 |
| `i18n_check_glossary_length` | 용어집(필수 번역어·금지어·브랜드명 원문 유지) 준수와 UI 문자열 길이·팽창률(시각 폭, CJK=2) 검증 |
| `i18n_extract_missing` | 누락·빈 값·미번역 키만 소량 배치로 추출(원문·플레이스홀더 메타·ARB 설명 포함)하여 토큰 절감 |
| `i18n_patch_lossless` | 번역 패치를 무손실 병합. 기본 `dry_run=true`, 기존 번역 교체는 `replace_existing=true` 필요, 기존 번역을 바꾸는 제자리 쓰기는 `allow_overwrite=true` 필요(누락 키 추가·빈 값 채우기는 제자리 쓰기 허용), 원자적 쓰기, 패치 후 자동 재검증 |

## 보안 기본값

- `I18N_GATE_ALLOWED_DIRS`(기본: 현재 작업 폴더) 밖 접근 차단, `..`, 심볼릭 링크/Junction, UNC, URL, `~`, Windows 예약어, 콜론, 제어문자 차단
- 파일당 8 MiB 상한, JSON 깊이 64 제한, 호출당 타깃 파일 최대 50개, 선형 스캔으로 ReDoS 방지
- 오류 메시지에 절대경로를 포함하지 않음

## 범위

v0.1.0은 JSON(평면/중첩)과 Flutter ARB를 지원합니다. YAML, PO, XLIFF, Android XML은 v0.2 이후 예정입니다. 순수 Python이며 `mcp` SDK 외 의존성과 시스템 바이너리가 없습니다.

## 라이선스

MIT
