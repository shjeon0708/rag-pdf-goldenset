#!/usr/bin/env python3
"""Score a PDF parser's text output against goldenset ground truth.

Usage:
  evaluate.py EXPECTED.json PARSER_OUTPUT.txt [--json] [--min-score 80]
  evaluate.py --dir GOLDENSET_DIR --outputs PARSER_DIR [--json]

In --dir mode, PARSER_DIR must contain one <id>.txt per document.
Metrics: token recall / missing rate, line recall, table-cell accuracy
(and row integrity), reading-order error (anchor inversions),
footnote capture, and header/footer leakage. No dependencies.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path


def norm(s: str) -> str:
    s = unicodedata.normalize("NFC", s)
    s = s.replace("\u00ad", "")  # soft hyphen
    return re.sub(r"\s+", " ", s).strip().lower()


def tokens(s: str) -> list[str]:
    return re.findall(r"[^\W_]+(?:[.,]\d+)?%?|[^\s\w]", norm(s), flags=re.UNICODE)


def recall(expected: list[str], got_text_norm: str, got_tokens: Counter) -> float:
    """Set-based token recall (ground truth lists table cells separately
    from body text, so multiset counting would double-count them)."""
    uniq = set(expected)
    if not uniq:
        return 1.0
    return sum(1 for tok in uniq if got_tokens.get(tok, 0) > 0) / len(uniq)


def score_document(exp: dict, output: str) -> dict:
    out_norm = norm(output)
    out_tokens = Counter(tokens(output))

    exp_tokens = tokens(exp["text"])
    # Table cell text is part of ground truth too.
    cells: list[str] = []
    rows: list[list[str]] = []
    for table in exp.get("tables", []):
        rows.append(table["header"])
        rows.extend(table["rows"])
        for row in [table["header"]] + table["rows"]:
            cells.extend(c for c in row if c)
    exp_tokens += tokens(" ".join(cells))

    token_recall = recall(exp_tokens, out_norm, out_tokens)

    lines = [b["text"] for b in exp["blocks"]]
    line_hits = sum(1 for ln in lines if norm(ln) in out_norm)
    line_recall = line_hits / len(lines) if lines else 1.0

    cell_hits = sum(1 for c in cells if norm(c) in out_norm)
    cell_acc = cell_hits / len(cells) if cells else 1.0
    missing_cells = [c for c in cells if norm(c) not in out_norm][:20]

    # Row integrity: non-empty cells of a row appear in order, close together.
    row_ok = row_total = 0
    for row in rows:
        vals = [norm(c) for c in row if c]
        if len(vals) < 2:
            continue
        row_total += 1
        pos, ok = -1, True
        for v in vals:
            nxt = out_norm.find(v, pos + 1)
            if nxt == -1 or (pos >= 0 and nxt - pos > 400):
                ok = False
                break
            pos = nxt
        row_ok += ok
    row_integrity = row_ok / row_total if row_total else 1.0

    # Reading order via anchors.
    anchors = exp.get("order_anchors", [])
    positions = [out_norm.find(norm(a)) for a in anchors]
    found = [p for p in positions if p >= 0]
    inversions = sum(1 for i in range(len(found)) for j in range(i + 1, len(found))
                     if found[i] > found[j])
    pairs = len(found) * (len(found) - 1) // 2
    order_score = 1.0 - (inversions / pairs if pairs else 0.0)
    anchor_recall = len(found) / len(anchors) if anchors else 1.0

    notes = exp.get("footnotes", [])
    note_hits = sum(1 for n in notes if norm(n["text"]) in out_norm)
    footnote_recall = note_hits / len(notes) if notes else 1.0

    leakage_items = exp.get("headers", []) + exp.get("footers", [])
    leakage = sum(out_norm.count(norm(h)) for h in leakage_items if h)

    if cells:
        total = (40 * token_recall + 15 * line_recall + 20 * cell_acc
                 + 10 * row_integrity + 15 * order_score * anchor_recall)
    else:  # no table: redistribute table weight, no free points
        total = (55 * token_recall + 25 * line_recall
                 + 20 * order_score * anchor_recall)
    if notes:
        total = total * 0.92 + 8 * footnote_recall
    total -= min(10, leakage * 2)
    total = max(0.0, min(100.0, total))

    return {
        "id": exp["id"], "category": exp["category"], "score": round(total, 1),
        "token_recall": round(token_recall, 4),
        "missing_rate": round(1 - token_recall, 4),
        "line_recall": round(line_recall, 4),
        "table_cell_accuracy": round(cell_acc, 4),
        "table_row_integrity": round(row_integrity, 4),
        "order_score": round(order_score, 4),
        "anchor_recall": round(anchor_recall, 4),
        "footnote_recall": round(footnote_recall, 4),
        "header_footer_leakage": leakage,
        "missing_cells_sample": missing_cells,
    }


def render_markdown(results: list[dict]) -> str:
    avg = sum(r["score"] for r in results) / len(results) if results else 0
    lines = [f"# Parser evaluation — average score {avg:.1f} / 100", "",
             "| Document | Category | Score | Missing | Cell acc. | Row integ. | Order | Footnotes | Leakage |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in results:
        lines.append(
            f"| {r['id']} | {r['category']} | {r['score']:.1f} | "
            f"{r['missing_rate']:.1%} | {r['table_cell_accuracy']:.1%} | "
            f"{r['table_row_integrity']:.1%} | {r['order_score']:.2f} | "
            f"{r['footnote_recall']:.1%} | {r['header_footer_leakage']} |")
    for r in results:
        if r["missing_cells_sample"]:
            lines += ["", f"Missing cells in `{r['id']}` (sample): "
                      + ", ".join(f"`{c}`" for c in r["missing_cells_sample"][:10])]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("expected", nargs="?")
    ap.add_argument("output", nargs="?")
    ap.add_argument("--dir", help="goldenset directory with *.expected.json")
    ap.add_argument("--outputs", help="directory with <id>.txt parser outputs")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--min-score", type=float, default=0,
                    help="exit 1 if average score is below this")
    args = ap.parse_args(argv)

    results = []
    if args.dir:
        if not args.outputs:
            ap.error("--outputs is required with --dir")
        for exp_path in sorted(Path(args.dir).glob("*.expected.json")):
            exp = json.loads(exp_path.read_text(encoding="utf-8"))
            out_path = Path(args.outputs) / f"{exp['id']}.txt"
            if not out_path.exists():
                results.append({**score_document(exp, ""), "score": 0.0,
                                "missing_output": True})
            else:
                results.append(score_document(
                    exp, out_path.read_text(encoding="utf-8", errors="replace")))
    elif args.expected and args.output:
        exp = json.loads(Path(args.expected).read_text(encoding="utf-8"))
        results.append(score_document(
            exp, Path(args.output).read_text(encoding="utf-8", errors="replace")))
    else:
        ap.error("give EXPECTED.json OUTPUT.txt or --dir/--outputs")

    avg = sum(r["score"] for r in results) / len(results) if results else 0
    if args.json:
        print(json.dumps({"average_score": round(avg, 1), "documents": results},
                         ensure_ascii=False, indent=2))
    else:
        print(render_markdown(results), end="")
    return 1 if avg < args.min_score else 0


if __name__ == "__main__":
    sys.exit(main())
