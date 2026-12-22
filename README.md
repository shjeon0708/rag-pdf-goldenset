# RAG PDF Goldenset — parser & chunking test documents with ground truth

Your RAG pipeline is only as good as its PDF parser, and you cannot
measure a parser with documents whose correct extraction you do not
know. This goldenset is a set of synthetic PDFs, each shipped with
machine-readable ground truth (reading-order text, table cells,
footnotes, headers/footers, order anchors), plus a scorer that turns
any parser's text output into a 0–100 report.

## Document types (free sample)

| Type | What it traps |
|---|---|
| Merged-cell table | Row/col spans detaching labels from rows |
| Two-column layout | Line-level interleaving of columns |
| Footnotes | Notes dropped or merged into body text |
| Header/footer | Boilerplate leaking into chunks |
| Table spanning pages | Repeated header, rows lost at page breaks |
| Nested lists | Hierarchy flattened or numbering mangled |
| Equations & special chars | Greek, ∑, ≤, subscripts, ₩, % |
| Korean + English mixed | Morphology, mixed scripts, ₩ amounts |

The full set adds 3 variants of each type plus table of contents,
sidebar/callout, multi-level header tables, references,
numbers/dates/IDs, and a rotated page (30 documents), a chunking
failure analyser, and a multi-parser comparison report.

## Quick start

```bash
# 1. Generate the sample documents (pure standard library)
python3 goldenset.py --out sample

# 2. Run your parser over them, one <id>.txt per document, then score
python3 evaluate.py --dir sample/goldenset --outputs my-parser-output/
```

Metrics: token recall / missing rate, line recall, table-cell
accuracy, table-row integrity, reading-order score (anchor
inversions), footnote recall, header/footer leakage. `--json` for
machine output, `--min-score` for CI gating.

For reference, `pdftotext -layout` scores **95.6/100** on the sample:
it loses points on two-column reading order, merged-table row
integrity, and header/footer leakage — exactly the failures that
quietly poison retrieval.

## How the PDFs are made

No third-party documents: every page is generated from synthetic
content by `goldenset.py`, which writes PDF objects and the xref
table by hand using only the Python standard library. Text uses an
Identity-H CID font with a ToUnicode CMap so Latin and Korean extract
correctly everywhere (the predefined UniKS-UCS2-H CMap returns empty
text in Poppler builds without poppler-data — we checked).

Optionally, `--font /path/to/NotoSansCJK-Regular.ttc` subset-embeds
an OFL font (requires fontTools) so the shipped PDFs also *render*
identically in every viewer. The sample PDFs in this repo are built
that way; without `--font` they still extract correctly but viewers
substitute a font for display.

## Licence

Free sample: MIT. Full set: commercial licence via Gumroad ($30) —
use it in your own CI and client work; do not redistribute the
documents themselves.

**[Get the full RAG PDF Goldenset on Gumroad ($30)](https://fwanyo.gumroad.com/l/fbjtgh)**

---

# 한국어 안내

RAG 파이프라인 품질은 PDF 파서가 결정하는데, 정답을 모르는 문서로는
파서를 측정할 수 없습니다. 이 골든셋은 합성 PDF마다 기계 판독 가능한
정답(읽기 순서 텍스트, 표 셀, 각주, 머리말/꼬리말, 순서 앵커)을
동봉하고, 어떤 파서의 텍스트 출력이든 0–100점 리포트로 바꿔 주는
평가 스크립트를 포함합니다.

- 무료 샘플 8종: 병합 셀 표, 2단 레이아웃, 각주, 머리말/꼬리말,
  페이지 걸친 표, 중첩 목록, 수식/특수문자, 한국어+영어 혼합
- 전체 세트(유료 $30): 유형별 3개 변형 + 목차, 사이드바, 다단 헤더 표,
  참고문헌, 숫자/날짜/ID, 회전 페이지 등 30종 + 청킹 실패 분석 +
  파서 비교 리포트
- 참고 점수: `pdftotext -layout` 95.6/100 (2단 순서, 병합 표 행 무결성,
  머리말 누출에서 감점)
- 모든 문서는 자체 생성한 합성 콘텐츠이며 저작권 있는 문서를 쓰지
  않았습니다. 생성기는 표준 라이브러리만으로 동작합니다.
