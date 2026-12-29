"""Exports PDF tables to Excel. Makes one sheet per table and matches merged cells, fill color, font style, alignment, column widths and row heights to the
original."""
import pymupdf as fitz

from .engine import EditError, opened
from .layers import _grid, _paint, lines, side_gaps
from .slides import HURT, _runs, lift, lines_of


def _parted(cell, xs):
    """If the text of a cell spanning several columns is divided by column, split the cell too. A table drawn with broken vertical lines reads as if cells were
    merged."""
    b, on, color, c0, r0, c1, r1 = cell
    at = [next((c for c in range(c0, c1) if xs[c] - 2 <= p[0]["r"].x0 and p[-1]["r"].x1 <= xs[c + 1] + 2), -1) for p in on]
    if not b or c1 - c0 < 2 or -1 in at or len(set(at)) < 2:
        return [cell]
    return [(fitz.Rect(xs[c], b.y0, xs[c + 1], b.y1), [p for p, k in zip(on, at) if k == c], color, c, r0, c + 1, r1) for c in range(c0, c1)]


def _found(doc):
    """[(page, vertical edges, horizontal edges, [(rect, texts, fill color, column, row, end column, end row)])]"""
    from .blanks import _cells
    out = []
    for n in range(len(doc)):
        with fitz.open() as one:  # Reading strips the text out, so work on a copy
            try:
                one.insert_pdf(doc, from_page=n, to_page=n)
            except HURT:
                continue
            page = one[0]
            try:
                tables = _cells(page)
                if not tables:
                    continue
                ps, bare = lift(page, lines_of(page), 1.5)
            except HURT:  # Skip broken pages and export the tables from the rest
                continue
            mid = lambda p: ((p[0]["r"].x0 + p[-1]["r"].x1) / 2, (p[0]["r"].y0 + p[0]["r"].y1) / 2)
            for cells in tables:
                got = _grid([c[0] for c in cells])
                if not got:
                    continue
                xs, ys, at = got
                taken, own = set(), []
                for b, *place in at:
                    on = [p for p in ps if b and id(p) not in taken and b.contains(mid(p))]
                    taken |= {id(p) for p in on}
                    own.append((b, on, _paint(bare, b, 1.5) if b else "", *place))
                if taken:
                    out.append((n, xs, ys, [x for c in own for x in _parted(c, xs)]))
    return out


def tables_to_excel(data, dst):
    """Writes the Excel file to dst and returns the number of tables."""
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.page import PageMargins
    from openpyxl.worksheet.properties import PageSetupProperties
    from .ops import _numbers
    with opened(data) as doc:
        found = _found(doc)
    if not found:
        raise EditError("표를 찾지 못했습니다. 스캔 이미지에서는 표의 테두리를 인식하지 못할 수 있습니다.")
    wb, thin = Workbook(), Side(style="thin", color="000000")
    wb.remove(wb.active)
    for k, (n, xs, ys, cells) in enumerate(found, 1):
        ws = wb.create_sheet(f"{n + 1}페이지_표{k}")
        ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)  # When printed, the width fits on one sheet
        ws.page_setup.fitToHeight, ws.page_setup.paperSize = 0, 9
        ws.page_setup.orientation = "landscape" if xs[-1] - xs[0] > 560 else "portrait"
        ws.page_margins = PageMargins(.4, .4, .4, .4, 0, 0)
        text = [[""] * (len(xs) - 1) for _ in ys[1:]]
        for _, on, _, c, r, *_ in cells:
            text[r][c] = "\n".join("".join(x["c"] for x in p) for p in lines(on))
        told = _numbers(text)  # Numbers are decided by looking at the other values in the same column too
        for b, on, color, c0, r0, c1, r1 in cells:
            if not b:
                continue
            x, (v, form), ps = ws.cell(r0 + 1, c0 + 1), told[r0][c0], lines(on)
            if v != "":
                x.value = ILLEGAL_CHARACTERS_RE.sub("", v) if isinstance(v, str) else v
                if form is None:
                    x.data_type = "s"  # Keep text starting with = from turning into a formula
                else:
                    x.number_format = form
            if ps:
                _, key, face, _ = max((r for p in ps for r in _runs(p)), key=lambda t: len(t[0]))
                ink = key[2][1:].upper() if color or min(int(key[2][i:i + 2], 16) for i in (1, 3, 5)) < 200 else "000000"  # Avoid white text on a white background
                x.font = Font(name=face, size=min(max(key[1], 1), 409), bold=key[3], italic=key[4], color="FF" + ink)
            x.alignment = Alignment(horizontal=side_gaps(ps, b)[0].lower(), vertical="center", wrap_text=True)
            for r in range(r0, r1):
                for c in range(c0, c1):
                    y = ws.cell(r + 1, c + 1)
                    y.border = Border(thin, thin, thin, thin)
                    if color:
                        y.fill = PatternFill("solid", fgColor="FF" + color[1:])
            if r1 - r0 > 1 or c1 - c0 > 1:
                ws.merge_cells(start_row=r0 + 1, start_column=c0 + 1, end_row=r1, end_column=c1)
        for i, (a, b) in enumerate(zip(xs, xs[1:])):
            ws.column_dimensions[get_column_letter(i + 1)].width = min(max((b - a) / 5.4 + .7, 1.5), 250)
        for i, (a, b) in enumerate(zip(ys, ys[1:])):
            ws.row_dimensions[i + 1].height = min(max(b - a + 1, 4), 409)
    wb.save(dst)
    return len(found)
