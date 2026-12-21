# hwpx-fill-mcp

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-voni1004-png-hwpx-fill-mcp-ba3c9aab/badge.svg)](https://www.tensorblock.co/mcp/servers/github-voni1004-png-hwpx-fill-mcp-ba3c9aab)

**AI 에이전트를 위한 무손실 KS X 6101 HWPX MCP 서버 & CLI.**

한국 공공·기업용 `.hwpx` 문서를 **원본 서식·글꼴(`charPrIDRef`)·병합 표·머리말·꼬리말을 전혀 깨뜨리지 않고** 읽고·채우고·검증합니다.

## 주요 기능

- **쪼개진 `<hp:run>/<hp:t>` 병합 치환**: 한컴오피스에서 `{{co` + `mpany}}`처럼 여러 런으로 나뉜 플레이스홀더도 첫 번째 런 서식을 유지한 채 안전하게 치환합니다.
- **동적 표 행 복제 및 좌표 재계산**: `<hp:tbl rowCnt>`, `<hp:cellAddr rowAddr>`, 관통 세로 병합셀(`rowSpan`)을 자동 재계산하고, 변경 문단의 `<hp:linesegarray>`를 안전하게 정리합니다.
- **BinData 이미지 교체**: PNG/JPEG/GIF/BMP 매직 바이트 검증 및 `Contents/content.hpf` 매니페스트 자동 동기화.
- **KS X 6101 표준 ZIP 패킹**: `mimetype`을 0번 엔트리 + 무압축(`ZIP_STORED`)으로 원자적 저장.
- **납품 전 구조·품질 게이트(`hwpx_validate`)**: `mimetype` 순서/압축, 필수 파트, XML 문법, 미치환 변수, `rowCnt`/`cellAddr`, `BinData` 누락, 고정폭 셀 넘침 위험(`CELL_OVERFLOW_RISK`)을 검사하고 `fix_hint`를 반환합니다.
- **보안 가드**: `HWPX_ALLOWED_DIRS`, 경로 이탈(`..`)·심볼릭 링크·UNC·URL 차단, 50MB/Zip-bomb 스트리밍 차단, XXE(`<!DOCTYPE`/`<!ENTITY`) 완전 차단.

## MCP 툴 5종

1. `hwpx_inspect(file_path)` — 플레이스홀더·반복 마커·표·이미지·구조 이슈 탐지
2. `hwpx_fill(template_path, output_path, values, tables?, images?, strict?)` — 무손실 치환·동적 행 복제·이미지 교체
3. `hwpx_extract_text(file_path, format="markdown"|"json", include_tables=True)` — 본문·표·머리말·꼬리말 결정론적 추출
4. `hwpx_validate(file_path)` — KS X 6101 구조·품질 게이트 검증(`gate_passed`)
5. `hwpx_check_credits()` — 로컬 무료 무제한 모드 및 향후 호스팅 배치/PDF 변환 안내

## 빠른 시작 (CLI)

```bash
hwpx-fill inspect template.hwpx
hwpx-fill fill template.hwpx output.hwpx --values '{"company_name": "로아엔지니어링(주)"}' --strict
hwpx-fill extract output.hwpx --format markdown
hwpx-fill validate output.hwpx
```

## 라이선스

MIT
