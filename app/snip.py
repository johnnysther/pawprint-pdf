"""Area copy. Redraws a rectangle of the page into an image, or extracts the visible text in it in reading order. Loaded when used."""
import numpy as np
import pymupdf as fitz

from . import drawn, engine, ocr, ops

MOST = 36_000_000  # Pixel limit of the image


def image(data, n, r, dpi=200):
    """(PNG, resolution) of rectangle r on page n. If too large, the resolution is lowered."""
    with engine.opened(data) as d:
        p = d[n]
        r = fitz.Rect(r) & p.rect
        k = min(dpi / 72, (MOST / max(1, abs(r))) ** .5, 16000 / max(r.width, r.height, 1))
        return p.get_pixmap(matrix=fitz.Matrix(k, k), clip=r, alpha=False).tobytes("png"), k * 72


def _tables(page):
    """Tables on the page. On scanned pages, lines found in the image are used."""
    from .blanks import _scan_lines
    try:
        ts = page.find_tables().tables
        if not ts and page.get_image_info():
            ls = _scan_lines(page)
            ts = page.find_tables(add_lines=ls).tables if 4 <= len(ls) <= 400 else []
        return ts
    except (*engine.BAD, ValueError, IndexError):
        return []


def _said(cs):
    return "".join(c["c"] for c in cs).strip()


def _mid(r):
    return (r.tl + r.br) / 2


def _grid(t, r, mids):
    """Cells of table t whose center is in rectangle r or that hold chosen characters (mids). [[cell rectangle]]; a merged cell appears only the first time."""
    rows = [[c and fitz.Rect(c) for c in row.cells] for row in t.rows]

    def inside(c):
        return c is not None and bool(_mid(c) in r or ((mids[:, 0] >= c.x0) & (mids[:, 0] < c.x1) & (mids[:, 1] >= c.y0) & (mids[:, 1] < c.y1)).any())
    on = [list(map(inside, row)) for row in rows]
    keep = [i for i, row in enumerate(on) if any(row)]
    cols = [k for k in range(max(map(len, rows), default=0)) if any(k < len(on[i]) and on[i][k] for i in keep)]
    return [[rows[i][k] if k < len(on[i]) and on[i][k] else None for k in cols] for i in keep]


def _columns(lines):
    """Join a table row without vertical lines into one line with tabs between cells. Treated so only when short texts are set apart sideways. Body text in columns is
left as is."""
    box = {}
    for i, cs in enumerate(lines):
        rs = [c["r"] for c in cs if c["c"].strip()]
        box[i] = min(q.x0 for q in rs), min(q.y0 for q in rs), max(q.x1 for q in rs), max(q.y1 for q in rs)
    rows = []
    for i in sorted(box, key=lambda i: box[i][1] + box[i][3]):
        a = box[i]
        if rows and (b := box[rows[-1][0]]) and abs(a[1] + a[3] - b[1] - b[3]) < min(a[3] - a[1], b[3] - b[1]):
            rows[-1].append(i)
        else:
            rows.append([i])
    many = [k for k, row in enumerate(rows) if len(row) > 1]
    said = lambda i: len(_said(lines[i]))
    high = max((q[3] - q[1] for q in box.values()), default=0)
    tall = lambda i: box[i][3] - box[i][1]

    def grid(rows):
        """[left, right] of each column when the lines are viewed as one table. None if two cells of one line fall in the same column. Single-cell lines spanning several
columns are not counted."""
        cols = []
        for row in sorted(rows, key=lambda row: len(row) == 1):
            for i in row:
                hit = [c for c in cols if box[i][0] < c[1] and box[i][2] > c[0]]
                if len(row) > 1 or len(hit) < 2:
                    cols = [c for c in cols if c not in hit] + [[min([box[i][0], *(c[0] for c in hit)]), max([box[i][2], *(c[1] for c in hit)])]]
        cols.sort()
        where = lambda i: next(k for k, c in enumerate(cols) if c[0] <= box[i][0] and box[i][2] <= c[1])
        return cols if all(len(set(map(where, row))) == len(row) for row in rows if len(row) > 1) else None
    out, at, back = [], 0, 0
    while many:
        top = low = many.pop(0)
        near = lambda a, b: box[rows[b][0]][1] - box[rows[a][0]][3] < high * 2.5
        while low + 1 < len(rows) and near(low, low + 1) and (len(rows[low + 1]) > 1 or said(rows[low + 1][0]) <= 14):  # A line with only one value is also a table row
            low += 1
        first = next((k for k in range(top, min(top + 3, low + 1)) if len(rows[k]) > 1 and low - k and grid(rows[k:low + 1])), top)  # Leave out the title line right above the table
        out += [lines[i] for i in sorted(i for row in rows[at:first] for i in row)]
        at = top = first
        cols = grid(rows[top:low + 1])
        while cols and top > back and near(top - 1, top) and len(rows[top - 1]) == 1 and out and out[-1] is lines[rows[top - 1][0]]:
            i = rows[top - 1][0]
            hit = [k for k, c in enumerate(cols) if box[i][0] < c[1] and box[i][2] > c[0]]
            if said(i) > 14 or len(hit) != 1 or not hit[0] or tall(i) > 1.3 * tall(rows[top][0]):  # A title in the first column or spanning several columns is not a table row
                break
            out.pop()
            top -= 1
            at = top
            cols = grid(rows[top:low + 1])
        many = [k for k in many if k > low]
        block = rows[top:low + 1]
        spot = lambda i: next((k for k, c in enumerate(cols) if c[0] <= box[i][0] and box[i][2] <= c[1]), None)
        short = sorted(said(i) for row in block if len(row) > 1 for i in row)
        at = back = low + 1
        if not cols or len(cols) < 2 or short[len(short) // 2] > 14:
            out += [lines[i] for i in sorted(i for row in block for i in row)]
            continue
        for row in block:
            if spot(row[0]) is None:
                out.append(lines[row[0]])
                continue
            cells, cs = {spot(i): lines[i] for i in row}, []
            for k in range(len(cols)):
                cs += [{**lines[row[0]][0], "c": "\t"}] * (k > 0) + [c for c in cells.get(k, []) if c["c"] not in "\r\n"]
            out.append(cs)
    out += [lines[i] for i in sorted(i for row in rows[at:] for i in row)]
    return out if any(c["c"] == "\t" for cs in out for c in cs) else lines


def _slant(page, r):
    """Direction the text in the rectangle runs. For text lying sideways, the angle to rotate the page to set it upright."""
    turn = [0, 0, 0, 0]
    m = page.rotation_matrix
    for ln in engine.page_lines(page):
        x, y = ln[0]["dir"]
        x, y = x * m.a + y * m.c, x * m.b + y * m.d
        turn[(2 if x < 0 else 0) if abs(x) >= abs(y) else 3 if y > 0 else 1] += sum(bool(c["c"].strip()) and _mid(c["r"]) in r for c in ln)
    return turn.index(max(turn)) * 90


def _merged(d, n):
    """Merge visible field values and text boxes so they can be read like page content text. Used only on a throwaway document."""
    off = ops._hidden_layers(d)
    xs = {x for x, kind, _ in engine._boxes(d[n]) if kind not in (*ops.ICONS, fitz.PDF_ANNOT_LINK, fitz.PDF_ANNOT_REDACT) and not (engine._flags(d, x) & 34 or engine._on_layer(d, x, off))}
    if xs:
        engine.part_contents(d, d[n].xref)
        engine.merge_notes(d, [n], xs, off)
    return bool(xs)


def _seen(page, r, step):
    """(lines, whether characters were removed) keeping only the on-screen visible characters among the lines of rectangle r. A character is invisible if the screen
looks the same when drawn without it.
    Text laid over a scanned image is invisible by nature, so check that an image shows at that position and what is drawn there."""
    lines = [cs for ln in engine.page_lines(page) for cs in [[c for c in ln if _mid(c["r"]) in r]] if _said(cs)]
    if not lines:
        return [], False
    pics = [fitz.Rect(i["bbox"]) for i in page.get_image_info()]
    try:
        screen = drawn.Screen(page, r + (-3, -3, 3, 3), step)
    except engine.BAD:  # Drop it if visibility can't be determined. Text that is in an image is recognized and read
        return [], True
    out, left = [], False
    for k, cs in enumerate(lines):
        if k % 50 == 0:
            step(0, 0)
        run, ink = [], [c for c in cs if c["seen"] and c["c"].strip()]
        seen = dict(zip(map(id, ink), screen.letters(ink)))
        for c in cs:
            if c["c"] == "\ufffd" or c["c"] in "\u200b\u200c\u200d\ufeff":  # A glyph with no record of which character it is
                continue
            if not c["c"].strip():
                if run:
                    run.append(c)
            elif seen[id(c)] if id(c) in seen else any(_mid(c["r"]) in p for p in pics) and screen.pictured(c["r"]):
                run.append(c)
            else:
                left = True
                if c["c"].isalnum():  # Split so that the text around a removed digit doesn't join into a different value
                    if _said(run):
                        out.append(run)
                    run = []
        if _said(run):
            out.append(run)
    return out, left


def _text(lines, tables, r, step):
    """The lines joined into text. In a table, cells are separated by tabs."""
    if not lines:
        return ""
    mids = np.array([tuple(_mid(c["r"])) for cs in lines for c in cs if c["c"].strip()])
    grids = [g for t in tables if fitz.Rect(t.bbox).intersects(r) for g in [_grid(t, r, mids)] if g and len(g[0]) * len(g) > 1]
    if not grids:
        lines = _columns(lines)
    cells = [(g, i, j, *q) for g, rows in enumerate(grids) for i, row in enumerate(rows) for j, q in enumerate(row) if q]
    where_is, boxes = [c[:3] for c in cells], np.array([c[3:] for c in cells]).reshape(-1, 4)

    def spot(c):
        """The (table, row, column) that holds the character."""
        x, y = _mid(c["r"])
        at = np.flatnonzero((boxes[:, 0] <= x) & (x < boxes[:, 2]) & (boxes[:, 1] <= y) & (y < boxes[:, 3]))
        return where_is[at[0]] if len(at) else None
    out, told, held = [], set(), {}
    for k, cs in enumerate(lines):
        if k % 50 == 0:
            step(0, 0)
        where, run = object(), []
        for c in cs:  # Characters that run on as one line are still split by cell
            at = spot(c)
            if at != where:
                run = []
                (held.setdefault(at, []) if at else out).append(run)
                if at and at[0] not in told:
                    told.add(at[0])
                    out.append(at[0])
                where = at
            run.append(c)
    done = []
    for x in out:
        if isinstance(x, int):
            done += ["\t".join(" ".join(filter(None, map(_said, held.get((x, i, j), [])))) for j in range(len(row))) for i, row in enumerate(grids[x])]
        elif _said(x):
            done.append("".join(c["c"] for c in x).rstrip(" \r\n"))
    return "\n".join(done)


def _by_ocr(page, r, lines, step):
    """(lines, tables) recognized from just the appearance of rectangle r. lines have already been read, so they are erased before recognition."""
    im, z = ocr.page_image(page)
    near = (r + (-14, -14, 14, 14)) & page.rect  # Read a little wider so that lines half inside the rectangle aren't misread, and use only what is inside it
    only, box = ocr.Image.new("RGB", im.size, "white"), [round(v / z) for v in near]
    part = im.crop(box)
    paper = tuple(int(v) for v in np.median(np.asarray(part).reshape(-1, 3), 0))
    only.paste(part, box[:2])
    for cs in lines:
        q = fitz.Rect(min(c["r"].x0 for c in cs), min(c["r"].y0 for c in cs), max(c["r"].x1 for c in cs), max(c["r"].y1 for c in cs)) / z
        only.paste(paper, [round(v) for v in q])
    step(0, 0)
    with fitz.open() as d:  # Lay the text on a new page that has only the visible appearance
        p = d.new_page(width=page.rect.width, height=page.rect.height)
        pm = fitz.Pixmap(fitz.csRGB, only.width, only.height, only.tobytes(), False)
        p.insert_image(p.rect, pixmap=pm, keep_proportion=False)
        if not ocr._recognize(p, only, z, near):
            return [], []
        step(0, 0)
        p = d.reload_page(p)
        return [cs for ln in engine.page_lines(p) for cs in [[c for c in ln if _mid(c["r"]) in r]] if _said(cs)], _tables(p)


def text(data, n, r, step=lambda i, n: None):
    """(text, whether any characters were dropped as invisible) seen in rectangle r of page n. Table cells are separated by tabs. For an unrecognized scan, only that
    rectangle is recognized."""
    r = fitz.Rect(r)
    with engine.opened(data) as d:  # Moving the page to another document turns on hidden layers, so open the document as it is
        p = d[n]
        r &= p.rect
        turn = _slant(p, r)
        spin = p.rotation or turn
        if spin:  # Rotate so the text is upright, then read
            r = r * p.derotation_matrix
            p.set_rotation((p.rotation + turn) % 360)
            r = (r * p.rotation_matrix).normalize()
            data = engine.stand(d.tobytes(), [n])
    with engine.opened(data) as d:
        if _merged(d, n):
            data = d.tobytes()
    step(0, 0)
    with engine.opened(data) as d:
        p = d[n]
        read, needs, tables = ocr.was_read(p), ocr.needs(p), _tables(p)
        step(0, 0)
        lines, left = _seen(p, r, step)
    with engine.opened(data) as d:
        p = d[n]
        seen = any(fitz.Rect(i["bbox"]).intersects(r) for i in p.get_image_info())
        if not lines and (seen or needs) or lines and not read and seen and needs:
            more, grids = _by_ocr(p, r, lines, step)
            tables = tables or grids
            lines = sorted(lines + more, key=lambda cs: (round(cs[0]["o"].y / max(4, cs[0]["size"])), cs[0]["r"].x0)) if lines else more
        return _text(lines, tables, r, step), left
