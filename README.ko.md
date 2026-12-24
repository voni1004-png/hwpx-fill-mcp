# hwpx-fill-mcp

**AI 에이전트를 위한 무손실 KS X 6101 HWPX MCP 서버 & CLI.**

한국 공공·기업용 `.hwpx` 문서를 **원본 서식·글꼴(`charPrIDRef`)·병합 표·머리말·꼬리말을 전혀 깨뜨리지 않고** 읽고·채우고·검증합니다.

## 주요 기능

- **쪼개진 `<hp:run>/<hp:t>` 병합 치환**: 한컴오피스에서 `{{co` + `mpany}}`처럼 여러 런으로 나뉜 플레이스홀더도 첫 번째 런 서식을 유지한 채 안전하게 치환합니다.
- **동적 표 행 복제 및 좌표 재계산**: `<hp:tbl rowCnt>`, `<hp:cellAddr rowAddr>`, 관통 세로 병합셀(`rowSpan`)을 자동 재계산하고, 변경 문단의 `<hp:linesegarray>`를 안전하게 정리합니다.
- **BinData 이미지 교체**: PNG/JPEG/GIF/BMP 매직 바이트 검증 및 `Contents/content.hpf` 매니페스트 자동 동기화.
- **KS X 6101 표준 ZIP 패킹**: `mimetype`을 0번 엔트리 + 무압축(`ZIP_STORED`)으로 원자적 저장.
- **납품 전 구조·품질 게이트(`hwpx_validate`)**: `mimetype` 순서/압축, 필수 파트, XML 문법, 미치환 변수, `rowCnt`/`cellAddr`, `BinData` 누락, 고정폭 셀 넘침 위험(`CELL_OVERFLOW_RISK`)을 검사하고 `fix_hint`를 반환합니다.
- **보안 가드**: `HWPX_ALLOWED_DIRS`, 경로 이탈(`..`)·심볼릭 링크·UNC·URL 차단, 50MB/Zip-bomb 스트리밍 차단, XXE(`<!DOCTYPE`/`<!ENTITY`) 완전 차단.

## MCP 툴 8종

1. `hwpx_inspect(file_path)` — 플레이스홀더·반복 마커·표·이미지·구조 이슈 탐지
2. `hwpx_fill(template_path, output_path, values, tables?, images?, strict?)` — 무손실 치환·동적 행 복제·이미지 교체
3. `hwpx_extract_text(file_path, format="markdown"|"json", include_tables=True)` — 본문·표·머리말·꼬리말 결정론적 추출
4. `hwpx_validate(file_path)` — KS X 6101 구조·품질 게이트 검증(`gate_passed`)
5. `hwpx_check_credits()` — 로컬 무료 무제한 모드 및 향후 호스팅 배치/PDF 변환 안내
6. `hwpx_xref_excel(hwpx_path, statement_path, sync?, output_path?)` — HWPX 표·본문의 수량·단가·금액·합계를 XLSX/CSV 내역서와 교차검증, 선택적으로 교정 사본 생성
7. `hwpx_submission_audit(file_path, write_masked_copy?)` — 제출 전 검수: KS X 6101 구조, 표 산술(수량×단가=금액, 합계), 미치환 필드, 깨진 이미지, 한국 개인정보 탐지 및 마스킹 사본
8. `hwpx_batch_fill(template_path, data_path, output_dir)` — CSV/XLSX 행마다 필지·시설물 조서 등 `.hwpx` 다건 생성

## v0.2.0 방향

일반 변환·양식 채우기 도구와 경쟁하기보다, **제출 전에 HWPX 문서와 엑셀 내역서를 대조하고, 검수하고, 개인정보를 가리는** 보완 도구로 씁니다. 입력 파일은 절대 덮어쓰지 않고 결과는 항상 새 파일로 저장합니다. 결과는 `schema_version`, 오류 코드, `next_step` 안내가 포함된 JSON입니다.

![교차검증 전후](docs/demo/before_after.png)

```bash
hwpx-fill xref doc.hwpx statement.xlsx
hwpx-fill xref doc.hwpx statement.xlsx --sync --output doc_synced.hwpx
hwpx-fill audit doc.hwpx --mask
hwpx-fill batch ledger_template.hwpx parcels.csv out_dir --filename-pattern "ledger_{parcel_id}.hwpx"
```

### 알려진 한계

- 표는 머리글 이름(품명/품목 + 수량/단가/금액)으로 찾고, 행은 품명으로 맞춥니다.
- 엑셀 수식은 저장된 계산값을 읽고, 캐시가 없으면 단순 수식(`=B2*C2`, `=SUM`, `ROUND`)만 계산합니다.
- 동기화는 숫자만 고치며, 한쪽에만 있는 항목의 행을 추가·삭제하지 않습니다.
- 개인정보 탐지는 패턴 기반이라 이름·주소는 찾지 못합니다. 마스킹 사본은 반드시 사람이 확인하세요.
- `hwpx_batch_fill`은 단일 플레이스홀더만 채웁니다(반복 표 행·이미지 제외).

## 빠른 시작 (CLI)

```bash
hwpx-fill inspect template.hwpx
hwpx-fill fill template.hwpx output.hwpx --values '{"company_name": "로아엔지니어링(주)"}' --strict
hwpx-fill extract output.hwpx --format markdown
hwpx-fill validate output.hwpx
```

## 라이선스

MIT
