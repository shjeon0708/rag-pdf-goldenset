#!/usr/bin/env python3
"""RAG PDF goldenset generator — pure standard library, no dependencies.

Writes real PDF files by hand (objects + xref table) using an
Identity-H CID font (CID = Unicode codepoint) with a ToUnicode CMap,
so both Latin and Korean text extract correctly with pdftotext and
similar tools without embedding a font file. Viewers substitute a
CJK-capable font for rendering; see README for the tradeoff.

All document content is synthetic and generated here; no third-party
or copyrighted material is used.
"""
from __future__ import annotations

import argparse
import json
import unicodedata
import zlib
from pathlib import Path

PAGE_W, PAGE_H = 595.28, 841.89  # A4 in points
MARGIN = 56.0


_REAL_WIDTHS: dict[int, float] = {}   # codepoint -> em fraction, if font embedded
_GID_OF: dict[int, int] = {}          # codepoint -> glyph id, if font embedded


def char_width(ch: str, size: float) -> float:
    """Advance width matching the /W array declared in the PDF."""
    if ord(ch) in _REAL_WIDTHS:
        return _REAL_WIDTHS[ord(ch)] * size
    if ord(ch) < 127:
        return 0.5 * size
    return 1.0 * size


def text_width(s: str, size: float) -> float:
    return sum(char_width(c, size) for c in s)


def wrap(s: str, width: float, size: float) -> list[str]:
    """Greedy wrap; breaks long words (needed for spaceless Korean)."""
    lines: list[str] = []
    cur = ""
    for token in _tokens(s):
        cand = cur + token
        if text_width(cand, size) <= width or not cur:
            cur = cand
        else:
            lines.append(cur.rstrip())
            cur = token.lstrip()
        while text_width(cur, size) > width and len(cur) > 1:
            cut = 1
            while cut < len(cur) and text_width(cur[: cut + 1], size) <= width:
                cut += 1
            lines.append(cur[:cut])
            cur = cur[cut:]
    if cur.strip():
        lines.append(cur.rstrip())
    return lines


def _tokens(s: str) -> list[str]:
    out, cur = [], ""
    for ch in s:
        cur += ch
        if ch == " ":
            out.append(cur)
            cur = ""
    if cur:
        out.append(cur)
    return out


class Canvas:
    """One page: collects content-stream operators and used codepoints."""

    def __init__(self, rotate: int = 0):
        self.ops: list[str] = []
        self.used: dict[int, int] = {}  # CID -> Unicode codepoint
        self.rotate = rotate

    def text(self, x, y, s, size=11, color=(0, 0, 0)):
        s = unicodedata.normalize("NFC", s)
        cids = []
        for c in s:
            cid = _GID_OF.get(ord(c), ord(c)) if _GID_OF else ord(c)
            cids.append(cid)
            self.used[cid] = ord(c)
        hexs = b"".join(cid.to_bytes(2, "big") for cid in cids).hex()
        r, g, b = color
        self.ops.append(
            f"BT {r:.2f} {g:.2f} {b:.2f} rg /F1 {size:.1f} Tf "
            f"{x:.1f} {y:.1f} Td <{hexs}> Tj ET"
        )
        return y

    def paragraph(self, x, y, s, width, size=11, leading=None, color=(0, 0, 0)):
        leading = leading or size * 1.45
        for line in wrap(s, width, size):
            self.text(x, y, line, size, color)
            y -= leading
        return y

    def line(self, x1, y1, x2, y2, width=0.7, color=(0.25, 0.25, 0.25)):
        r, g, b = color
        self.ops.append(
            f"{r:.2f} {g:.2f} {b:.2f} RG {width:.2f} w "
            f"{x1:.1f} {y1:.1f} m {x2:.1f} {y2:.1f} l S"
        )

    def rect(self, x, y_top, w, h, fill=None, stroke=(0.25, 0.25, 0.25), width=0.7):
        y = y_top - h
        if fill:
            r, g, b = fill
            self.ops.append(f"{r:.2f} {g:.2f} {b:.2f} rg {x:.1f} {y:.1f} {w:.1f} {h:.1f} re f")
        if stroke:
            r, g, b = stroke
            self.ops.append(
                f"{r:.2f} {g:.2f} {b:.2f} RG {width:.2f} w {x:.1f} {y:.1f} {w:.1f} {h:.1f} re S"
            )

    def table(self, x, y_top, col_widths, rows, row_h=22, size=10.5,
              spans=(), header_rows=1, align_right_from=None):
        """Draw a grid table. spans: (row, col, rowspan, colspan)."""
        span_map = {(r, c): (rs, cs) for r, c, rs, cs in spans}
        covered = set()
        for r, c, rs, cs in spans:
            for dr in range(rs):
                for dc in range(cs):
                    if dr or dc:
                        covered.add((r + dr, c + dc))
        xs = [x]
        for w in col_widths:
            xs.append(xs[-1] + w)
        for r, row in enumerate(rows):
            y = y_top - r * row_h
            for c, cell in enumerate(row):
                if (r, c) in covered:
                    continue
                rs, cs = span_map.get((r, c), (1, 1))
                w = sum(col_widths[c:c + cs])
                h = row_h * rs
                fill = (0.90, 0.93, 0.97) if r < header_rows else None
                self.rect(xs[c], y, w, h, fill=fill)
                if cell:
                    tx = xs[c] + 6
                    if align_right_from is not None and c >= align_right_from and r >= header_rows:
                        tx = xs[c] + w - 6 - text_width(str(cell), size)
                    ty = y - h / 2 - size * 0.35
                    self.text(tx, ty, str(cell), size)
        return y_top - len(rows) * row_h

    def stream(self) -> bytes:
        return ("\n".join(self.ops) + "\n").encode("ascii")


class EmbeddedFont:
    """Optional subset embedding (requires fontTools; the generator
    itself runs without it and falls back to a non-embedded CID font).
    Use an OFL font such as Noto Sans CJK so shipped PDFs may embed it.
    """

    def __init__(self, path: str, index: int = 1, ps_name: str = "NotoSansCJKkr"):
        from fontTools.ttLib import TTFont
        self.path, self.index, self.ps_name = path, index, ps_name
        font = TTFont(path, fontNumber=index, lazy=True)
        self.cmap = font.getBestCmap()
        self.upm = font["head"].unitsPerEm
        hmtx = font["hmtx"]
        gid_by_name = {name: i for i, name in enumerate(font.getGlyphOrder())}
        self.gid_of = {cp: gid_by_name[name] for cp, name in self.cmap.items()}
        self.widths = {cp: hmtx[name][0] / self.upm
                       for cp, name in self.cmap.items()}
        font.close()
        _REAL_WIDTHS.update(self.widths)
        _GID_OF.update(self.gid_of)

    def subset_bytes(self, used_cps: set[int]) -> bytes:
        import io
        from fontTools import subset
        from fontTools.ttLib import TTFont
        font = TTFont(self.path, fontNumber=self.index)
        opts = subset.Options()
        opts.retain_gids = True
        opts.layout_features = []
        opts.name_IDs = []
        opts.notdef_outline = True
        ss = subset.Subsetter(opts)
        ss.populate(unicodes=sorted(used_cps))
        ss.subset(font)
        buf = io.BytesIO()
        font.save(buf)
        return buf.getvalue()


class PDFWriter:
    def __init__(self, title: str, embedded: EmbeddedFont | None = None):
        self.title = title
        self.embedded = embedded
        self.objects: list[bytes] = []

    def add(self, body: bytes) -> int:
        self.objects.append(body)
        return len(self.objects)

    def build(self, pages: list[Canvas]) -> bytes:
        used: dict[int, int] = {}
        for p in pages:
            used.update(p.used)
        cmap = self._tounicode(sorted(used.items()))
        cmap_id = self.add(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(cmap), cmap))
        # Identity-H + ToUnicode CMap. (The Adobe UniKS-UCS2-H predefined
        # CMap fails in Poppler builds without poppler-data, returning
        # empty text; Identity-H extracts correctly everywhere.)
        if self.embedded:
            emb = self.embedded
            data = zlib.compress(emb.subset_bytes(set(used.values())))
            ff_id = self.add(
                b"<< /Length %d /Filter /FlateDecode /Subtype /OpenType >>\n"
                b"stream\n%s\nendstream" % (len(data), data))
            base = f"ABCDEF+{emb.ps_name}".encode()
            fd_id = self.add(
                b"<< /Type /FontDescriptor /FontName /%s /Flags 6 "
                b"/FontBBox [0 -120 1000 880] /Ascent 880 /Descent -120 "
                b"/CapHeight 700 /StemV 80 /FontFile3 %d 0 R >>" % (base, ff_id))
            w = b" ".join(b"%d [%d]" % (cid, round(emb.widths.get(cp, 1.0) * 1000))
                          for cid, cp in sorted(used.items()))
            cid_id = self.add(
                b"<< /Type /Font /Subtype /CIDFontType0 /BaseFont /%s "
                b"/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> "
                b"/FontDescriptor %d 0 R /DW 1000 /W [%s] >>" % (base, fd_id, w))
        else:
            base = b"GoldensetSans"
            fd_id = self.add(
                b"<< /Type /FontDescriptor /FontName /%s /Flags 6 "
                b"/FontBBox [0 -120 1000 880] /Ascent 880 /Descent -120 "
                b"/CapHeight 700 /StemV 80 >>" % base)
            cid_id = self.add(
                b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /%s "
                b"/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> "
                b"/FontDescriptor %d 0 R /DW 1000 /CIDToGIDMap /Identity "
                b"/W [32 126 500 161 65535 1000] >>" % (base, fd_id))
        font_id = self.add(
            b"<< /Type /Font /Subtype /Type0 /BaseFont /%s "
            b"/Encoding /Identity-H /DescendantFonts [%d 0 R] /ToUnicode %d 0 R >>"
            % (base, cid_id, cmap_id)
        )
        page_ids = []
        content_ids = []
        for p in pages:
            data = zlib.compress(p.stream())
            content_ids.append(self.add(
                b"<< /Length %d /Filter /FlateDecode >>\nstream\n%s\nendstream"
                % (len(data), data)))
        pages_id = len(self.objects) + len(pages) + 1  # reserved below
        for i, p in enumerate(pages):
            rot = b" /Rotate %d" % p.rotate if p.rotate else b""
            page_ids.append(self.add(
                b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %.2f %.2f] "
                b"/Resources << /Font << /F1 %d 0 R >> >> /Contents %d 0 R%s >>"
                % (pages_id, PAGE_W, PAGE_H, font_id, content_ids[i], rot)))
        kids = b" ".join(b"%d 0 R" % i for i in page_ids)
        real_pages_id = self.add(
            b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(pages)))
        assert real_pages_id == pages_id, (real_pages_id, pages_id)
        catalog_id = self.add(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id)
        title_hex = self.title.encode("utf-16-be").hex().encode()
        info_id = self.add(
            b"<< /Title <FEFF%s> /Producer (rag-pdf-goldenset) >>" % title_hex)

        out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
        offsets = []
        for i, body in enumerate(self.objects, start=1):
            offsets.append(len(out))
            out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
        xref = len(out)
        out += b"xref\n0 %d\n" % (len(self.objects) + 1)
        out += b"0000000000 65535 f \n"
        for off in offsets:
            out += b"%010d 00000 n \n" % off
        out += (b"trailer\n<< /Size %d /Root %d 0 R /Info %d 0 R >>\n"
                b"startxref\n%d\n%%%%EOF\n"
                % (len(self.objects) + 1, catalog_id, info_id, xref))
        return bytes(out)

    @staticmethod
    def _tounicode(pairs: list[tuple[int, int]]) -> bytes:
        lines = [
            "/CIDInit /ProcSet findresource begin",
            "12 dict begin",
            "begincmap",
            "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
            "/CMapName /Adobe-Identity-UCS def",
            "/CMapType 2 def",
            "1 begincodespacerange",
            "<0000> <FFFF>",
            "endcodespacerange",
        ]
        for i in range(0, len(pairs), 100):
            chunk = pairs[i:i + 100]
            lines.append(f"{len(chunk)} beginbfchar")
            for cid, cp in chunk:
                lines.append(f"<{cid:04X}> <{cp:04X}>")
            lines.append("endbfchar")
        lines += ["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"]
        return ("\n".join(lines)).encode("ascii")


# ---------------------------------------------------------------- documents
# Each builder returns (pages, expected). Expected is the ground truth a
# perfect parser should recover: reading-order text, tables, footnotes,
# headers/footers (to be stripped), and order anchors.

def _doc(doc_id, title, category, pages, blocks, tables=(), footnotes=(),
         headers=(), footers=(), anchors=(), extra=None):
    text = "\n".join(b["text"] for b in blocks)
    exp = {
        "id": doc_id, "title": title, "category": category,
        "page_count": len(pages), "text": text, "blocks": blocks,
        "tables": list(tables), "footnotes": list(footnotes),
        "headers": list(headers), "footers": list(footers),
        "order_anchors": list(anchors),
    }
    if extra:
        exp.update(extra)
    return pages, exp


def build_merged_table(variant=0):
    p = Canvas()
    title = f"Quarterly Sales by Region (Set {variant + 1})"
    intro = ("The table below merges region cells across product lines. "
             "A correct parser keeps each merged label attached to every row it spans.")
    base = 120 + variant * 37
    rows = [
        ["Region", "Product line", "Q1", "Q2", "Total"],
        ["North", "Widgets", str(base), str(base + 20), str(base * 2 + 20)],
        ["", "Gadgets", str(base + 40), str(base + 55), str(base * 2 + 95)],
        ["South", "Widgets", str(base + 10), str(base + 5), str(base * 2 + 15)],
        ["", "Gadgets", str(base + 70), str(base + 80), str(base * 2 + 150)],
        ["Combined total", "", "", "", str(base * 8 + 280)],
    ]
    spans = [(1, 0, 2, 1), (3, 0, 2, 1), (5, 0, 1, 4)]
    y = PAGE_H - MARGIN
    p.text(MARGIN, y, title, 17); y -= 34
    y = p.paragraph(MARGIN, y, intro, PAGE_W - 2 * MARGIN, 11); y -= 16
    y = p.table(MARGIN, y, [110, 130, 80, 80, 83], rows, row_h=26,
                spans=spans, align_right_from=2)
    note = "Note: totals include returns processed before the quarter close."
    p.text(MARGIN, y - 28, note, 10, (0.35, 0.35, 0.35))
    blocks = [{"type": "title", "page": 1, "text": title},
              {"type": "paragraph", "page": 1, "text": intro},
              {"type": "note", "page": 1, "text": note}]
    table = {"page": 1, "header": rows[0], "rows": rows[1:],
             "merged_cells": [{"row": r, "col": c, "rowspan": rs, "colspan": cs,
                               "value": rows[r][c]} for r, c, rs, cs in spans]}
    return _doc(f"merged-table-{variant}", title, "merged_table", [p], blocks,
                tables=[table], anchors=[title, "North", "South", "Combined total", note])


def build_two_column(variant=0):
    p = Canvas()
    title = f"Field Notes on Urban Gardens (Set {variant + 1})"
    left = [
        "LEFT COLUMN START. Community plots succeed when watering rotas are boring and predictable. "
        "The north beds received drip lines in March, and losses fell by a third within one season.",
        "Volunteers recorded soil moisture every Monday. Dry weeks clustered in late July, "
        "which argues for mulch rather than larger tanks.",
    ]
    right = [
        "RIGHT COLUMN START. Seed libraries work best when packets carry the harvest year in large print. "
        "Germination tests on ten seeds predict the bed better than any catalogue claim.",
        "A shared tool shed cut duplicate purchases. The logbook, not the lock, turned out to be the security system.",
    ]
    y = PAGE_H - MARGIN
    p.text(MARGIN, y, title, 16); y -= 40
    col_w = (PAGE_W - 2 * MARGIN - 28) / 2
    ly = y
    for para in left:
        ly = p.paragraph(MARGIN, ly, para, col_w, 10.5) - 10
    ry = y
    for para in right:
        ry = p.paragraph(MARGIN + col_w + 28, ry, para, col_w, 10.5) - 10
    blocks = [{"type": "title", "page": 1, "text": title}] + \
             [{"type": "paragraph", "page": 1, "column": 1, "text": t} for t in left] + \
             [{"type": "paragraph", "page": 1, "column": 2, "text": t} for t in right]
    return _doc(f"two-column-{variant}", title, "two_column", [p], blocks,
                anchors=[title, "LEFT COLUMN START",
                         "mulch rather than larger tanks", "RIGHT COLUMN START",
                         "security system"])


def build_footnotes(variant=0):
    p = Canvas()
    title = f"A Short History of the Metric Second (Set {variant + 1})"
    body = [
        "The second was once defined by the rotation of the Earth.[1] "
        "That definition drifted as tidal friction slowed the planet, "
        "so metrologists moved to atomic transitions.[2]",
        "Caesium clocks now realise the definition with an uncertainty "
        "near one part in 10^16, and optical clocks promise a hundredfold gain.[3]",
    ]
    notes = [
        "[1] Mean solar time was the practical standard until 1960.",
        "[2] The caesium-133 hyperfine transition was adopted in 1967.",
        "[3] Optical lattice clocks reached 10^-18 instability in laboratory trials.",
    ]
    y = PAGE_H - MARGIN
    p.text(MARGIN, y, title, 15); y -= 36
    for para in body:
        y = p.paragraph(MARGIN, y, para, PAGE_W - 2 * MARGIN, 11) - 12
    fy = MARGIN + 110
    p.line(MARGIN, fy + 26, MARGIN + 170, fy + 26)
    for n in notes:
        fy = p.paragraph(MARGIN, fy, n, PAGE_W - 2 * MARGIN, 9.5,
                         color=(0.3, 0.3, 0.3)) - 4
    blocks = [{"type": "title", "page": 1, "text": title}] + \
             [{"type": "paragraph", "page": 1, "text": t} for t in body] + \
             [{"type": "footnote", "page": 1, "text": t} for t in notes]
    return _doc(f"footnotes-{variant}", title, "footnotes", [p], blocks,
                footnotes=[{"marker": f"[{i+1}]", "text": n} for i, n in enumerate(notes)],
                anchors=[title, "rotation of the Earth", "Optical lattice clocks"])


def build_header_footer(variant=0):
    header = "INTERNAL REVIEW — DO NOT DISTRIBUTE"
    pages, blocks, footers = [], [], []
    title = f"Warehouse Safety Review (Set {variant + 1})"
    bodies = [
        ["Forklift lanes were repainted in April. Near-miss reports fell from nine to three per month.",
         "Pallet stacking above two metres now requires a second checker on the night shift."],
        ["The loading dock door sensor failed twice in May. A spare is kept in cabinet B.",
         "Training records for agency staff were incomplete; HR now audits them weekly."],
    ]
    for i, paras in enumerate(bodies):
        p = Canvas()
        p.text(MARGIN, PAGE_H - 36, header, 9, (0.45, 0.45, 0.45))
        p.line(MARGIN, PAGE_H - 44, PAGE_W - MARGIN, PAGE_H - 44, 0.5, (0.7, 0.7, 0.7))
        footer = f"Page {i + 1} of 2"
        footers.append(footer)
        p.text(PAGE_W / 2 - text_width(footer, 9) / 2, 36, footer, 9, (0.45, 0.45, 0.45))
        y = PAGE_H - 84
        if i == 0:
            p.text(MARGIN, y, title, 16); y -= 36
            blocks.append({"type": "title", "page": 1, "text": title})
        for para in paras:
            y = p.paragraph(MARGIN, y, para, PAGE_W - 2 * MARGIN, 11) - 12
            blocks.append({"type": "paragraph", "page": i + 1, "text": para})
        pages.append(p)
    return _doc(f"header-footer-{variant}", title, "header_footer", pages, blocks,
                headers=[header], footers=footers,
                anchors=[title, "Forklift lanes", "loading dock door sensor"])


def build_spanning_table(variant=0):
    header = ["SKU", "Item", "Stock", "Reorder point"]
    items = ["Hex bolt M6", "Washer M6", "Cable tie 200mm", "Heat-shrink tube",
             "Fuse 5A", "Terminal block", "LED strip 1m", "Battery AA",
             "Solder wire 0.8mm", "Flux pen", "Enclosure IP65", "Grommet 12mm"]
    rows = []
    for i in range(30):
        stock = (i * 7 + variant * 13) % 90 + 3
        rows.append([f"SKU-{1000 + i}", items[i % len(items)], str(stock), str(10 + i % 5 * 5)])
    title = f"Inventory Snapshot (Set {variant + 1})"
    intro = "This table spans multiple pages; the header row repeats on each page."
    pages, blocks = [], [{"type": "title", "page": 1, "text": title},
                         {"type": "paragraph", "page": 1, "text": intro}]
    per_page = [14, 16]
    idx = 0
    for pi, count in enumerate(per_page):
        p = Canvas()
        y = PAGE_H - MARGIN
        if pi == 0:
            p.text(MARGIN, y, title, 16); y -= 32
            y = p.paragraph(MARGIN, y, intro, PAGE_W - 2 * MARGIN, 11) - 14
        chunk = [header] + rows[idx:idx + count]
        p.table(MARGIN, y, [100, 190, 90, 103], chunk, row_h=24, align_right_from=2)
        idx += count
        pages.append(p)
    table = {"pages": [1, 2], "header": header, "rows": rows,
             "header_repeated": True, "merged_cells": []}
    return _doc(f"spanning-table-{variant}", title, "spanning_table", pages, blocks,
                tables=[table], anchors=[title, "SKU-1000", "SKU-1029"])


def build_nested_list(variant=0):
    p = Canvas()
    title = f"Release Checklist (Set {variant + 1})"
    tree = [
        ("1. Prepare", [("1.1 Freeze the schema", ["1.1.1 Export the migration plan",
                                                   "1.1.2 Tag the release candidate"]),
                        ("1.2 Notify support", [])]),
        ("2. Deploy", [("2.1 Run smoke tests", ["2.1.1 Login flow", "2.1.2 Checkout flow"]),
                       ("2.2 Watch error budget", [])]),
        ("3. Announce", [("3.1 Publish changelog", [])]),
    ]
    y = PAGE_H - MARGIN
    p.text(MARGIN, y, title, 16); y -= 38
    blocks = [{"type": "title", "page": 1, "text": title}]

    def emit(nodes, depth):
        nonlocal y
        for label, children in nodes:
            x = MARGIN + depth * 30
            p.text(x, y, label, 11.5 - depth)
            blocks.append({"type": "list_item", "page": 1, "depth": depth, "text": label})
            y -= 24
            emit([(c, []) if isinstance(c, str) else c for c in children], depth + 1)

    emit(tree, 0)
    return _doc(f"nested-list-{variant}", title, "nested_list", [p], blocks,
                extra={"list_tree": json.loads(json.dumps(tree))},
                anchors=[title, "1. Prepare", "2. Deploy", "3. Announce"])


def build_equations(variant=0):
    p = Canvas()
    title = f"Formula Sheet: Signals (Set {variant + 1})"
    lines = [
        "Energy-mass equivalence: E = mc²",
        "Euler identity: e^(iπ) + 1 = 0",
        "Sum of first n integers: ∑ k = n(n+1)/2",
        "Standard deviation: σ = √( Σ(x − μ)² / N )",
        "Inequality: α ≤ β ⇒ α² ≤ β² for α, β ≥ 0",
        "Temperature conversion: °C = (°F − 32) × 5/9",
        "Subscripts: a₁ + a₂ + … + aₙ → ∞ as n grows",
        "Fractions and roots: x = (−b ± √(b² − 4ac)) / 2a",
        "Greek check: α β γ δ ε θ λ μ π σ φ ω",
        "Currency and percent: ₩1,234,500 · $19.99 · 12.5% · ±0.3",
    ]
    y = PAGE_H - MARGIN
    p.text(MARGIN, y, title, 16); y -= 40
    blocks = [{"type": "title", "page": 1, "text": title}]
    for ln in lines:
        p.text(MARGIN, y, ln, 12)
        blocks.append({"type": "equation", "page": 1, "text": ln})
        y -= 30
    return _doc(f"equations-{variant}", title, "equations_special_chars", [p], blocks,
                anchors=[title, "E = mc²", "Greek check", "Currency and percent"])


def build_ko_en(variant=0):
    p = Canvas()
    title = f"제품 출시 노트 Product Launch Notes (Set {variant + 1})"
    paras = [
        "이번 릴리스에서는 검색 응답 속도를 개선했습니다. Median latency dropped from 240ms to 96ms.",
        "한국어 형태소 분석기는 복합 명사를 분리합니다. For example, 인공지능모델 becomes 인공지능 + 모델.",
        "가격 정책은 월 29,000원이며, annual billing saves 20% compared with monthly billing.",
        "문의는 support@example.com 으로 보내 주세요. Response time is one business day.",
    ]
    rows = [["항목 Item", "이전 Before", "이후 After"],
            ["응답 시간 Latency", "240ms", "96ms"],
            ["오류율 Error rate", "1.8%", "0.4%"],
            ["월 가격 Price", "₩32,000", "₩29,000"]]
    y = PAGE_H - MARGIN
    p.text(MARGIN, y, title, 15); y -= 36
    blocks = [{"type": "title", "page": 1, "text": title}]
    for para in paras:
        y = p.paragraph(MARGIN, y, para, PAGE_W - 2 * MARGIN, 11) - 10
        blocks.append({"type": "paragraph", "page": 1, "text": para})
    y -= 8
    p.table(MARGIN, y, [200, 140, 143], rows, row_h=26)
    table = {"page": 1, "header": rows[0], "rows": rows[1:], "merged_cells": []}
    return _doc(f"ko-en-mixed-{variant}", title, "korean_english_mixed", [p], blocks,
                tables=[table],
                anchors=[title, "검색 응답 속도", "형태소 분석기", "support@example.com"])


BUILDERS = [build_merged_table, build_two_column, build_footnotes,
            build_header_footer, build_spanning_table, build_nested_list,
            build_equations, build_ko_en]


def generate(out_dir: Path, variants: int = 1, builders=BUILDERS,
             embedded: EmbeddedFont | None = None) -> list[dict]:
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = []
    for builder in builders:
        for v in range(variants):
            pages, exp = builder(v)
            pdf_bytes = PDFWriter(exp["title"], embedded).build(pages)
            (out_dir / f"{exp['id']}.pdf").write_bytes(pdf_bytes)
            (out_dir / f"{exp['id']}.expected.json").write_text(
                json.dumps(exp, ensure_ascii=False, indent=2), encoding="utf-8")
            manifest.append({"id": exp["id"], "category": exp["category"],
                             "pages": exp["page_count"], "pdf_bytes": len(pdf_bytes)})
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main():
    ap = argparse.ArgumentParser(description="Generate the RAG PDF goldenset sample.")
    ap.add_argument("--out", default="sample/goldenset")
    ap.add_argument("--variants", type=int, default=1)
    ap.add_argument("--font", help="optional OTF/TTC to subset-embed (needs fontTools)")
    ap.add_argument("--font-index", type=int, default=1)
    args = ap.parse_args()
    embedded = EmbeddedFont(args.font, args.font_index) if args.font else None
    manifest = generate(Path(args.out), args.variants, embedded=embedded)
    for m in manifest:
        print(f"{m['id']}: {m['category']}, {m['pages']} page(s), {m['pdf_bytes']} bytes")


if __name__ == "__main__":
    main()
