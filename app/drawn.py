"""Whether each character on a page is visible on screen. If redrawing without a character leaves the screen unchanged, the character is invisible. Imported when
used."""
import numpy as np
import pymupdf as fitz

_SAME = ("clip_path", "clip_stroke_path", "clip_text", "clip_stroke_text", "ignore_text", "clip_image_mask", "pop_clip",
         "begin_mask", "begin_group", "end_group", "end_tile", "render_flags", "set_default_colorspaces")


_PAINT = "fill_path", "stroke_path", "fill_shade"  # Things that can cover what was drawn before


def _pass(name):
    draw = getattr(fitz.mupdf._mupdf, "ll_fz_" + name)
    return lambda self, ctx, *a: draw(self.to, *a)


def _paint(name):
    draw = getattr(fitz.mupdf._mupdf, "ll_fz_" + name)

    def one(self, ctx, *a):
        self.coat += 1
        if self.pictures or "image" not in name:
            draw(self.to, *a)
    return one


class _Copy(fitz.mupdf.FzDevice2):
    """Draws what it receives into to unchanged. Characters are numbered in drawing order, and those numbered in skip are not drawn. If pictures is False, images are
    not drawn.
    Given a list in glyphs, records for each character (char, drawing start position, inked rectangle, font, size, number of shapes and images drawn so far). With
    only, draws characters only."""

    def __init__(self, to, skip=(), pictures=True, glyphs=None, only=False):
        super().__init__()
        self.to, self.skip, self.pictures, self.glyphs, self.n = to.m_internal, skip, pictures, glyphs, 0
        self.coat = 0
        for k in ("fill_text", "stroke_text", *(() if only else (*_SAME, *_PAINT, "end_mask", "begin_tile", "fill_image", "fill_image_mask"))):
            getattr(self, "use_virtual_" + k)()

    def _left(self, text, ctm):
        """text with the characters to remove taken out. Unchanged if there is nothing to remove, None if nothing remains. The second value is True if a new one was
        made."""
        m, span, spans, cut, keep = fitz.mupdf, text.head, [], False, False
        while span:
            items = m.FzTextSpan(span).items
            t, rows, name = span.trm, [], self.glyphs is not None and m.ll_fz_font_name(span.font).split("+")[-1]
            for i in map(items, range(span.len)):
                k, self.n = self.n, self.n + 1
                if self.glyphs is not None:
                    at = m.ll_fz_concat(m.ll_fz_make_matrix(t.a, t.b, t.c, t.d, i.x, i.y), ctm)
                    r = m.ll_fz_bound_glyph(span.font, i.gid, at) if i.gid >= 0 else None
                    self.glyphs.append((i.ucs, (at.e, at.f), (r.x0, r.y0, r.x1, r.y1) if r else (0, 0, 0, 0), name, m.ll_fz_matrix_expansion(at), self.coat))
                if k in self.skip:
                    cut = True
                else:
                    keep = True
                    rows.append((i.x, i.y, i.gid, i.ucs))
            spans.append((span, rows))
            span = span.next
        if not cut:
            return text, False
        if not keep:
            return None, False
        new = m.ll_fz_new_text()
        for span, rows in spans:
            t = span.trm
            for x, y, gid, ucs in rows:
                m.ll_fz_show_glyph(new, span.font, m.ll_fz_make_matrix(t.a, t.b, t.c, t.d, x, y), gid, ucs, span.wmode, span.bidi_level, span.markup_dir, span.language)
        return new, True

    def _text(self, draw, text, ctm, *a):
        text, made = self._left(text, ctm)
        if text:
            draw(self.to, text, *a)
        if made:
            fitz.mupdf.ll_fz_drop_text(text)

    def fill_text(self, ctx, text, ctm, *a):
        self._text(fitz.mupdf._mupdf.ll_fz_fill_text, text, ctm, ctm, *a)

    def stroke_text(self, ctx, text, stroke, ctm, *a):
        self._text(fitz.mupdf._mupdf.ll_fz_stroke_text, text, ctm, stroke, ctm, *a)

    def end_mask(self, ctx, fn=None):
        fitz.mupdf._mupdf.ll_fz_end_mask_tr(self.to, fn)

    def begin_tile(self, ctx, *a):
        return fitz.mupdf._mupdf.ll_fz_begin_tile_tid(self.to, *a)


for _k in _SAME:
    setattr(_Copy, _k, _pass(_k))
for _k in (*_PAINT, "fill_image", "fill_image_mask"):
    setattr(_Copy, _k, _paint(_k))


def draw(page, z, box, back=255, only=False, **how):
    """(height, width, 4) pixels of the page rectangle box (pixels) rendered. With only, draws just the characters on a transparent background. how is the same as in
    _Copy."""
    m, pm = fitz.mupdf, fitz.Pixmap(fitz.csRGB, box, 1)
    if only:
        m.fz_clear_pixmap(pm.this)
    else:
        pm.clear_with(back)
    to = m.fz_new_draw_device(m.FzMatrix(), pm.this)
    dev = _Copy(to, only=only, **how)
    (m.fz_run_page_contents if only else m.fz_run_page)(page.this, dev, m.FzMatrix(z, 0, 0, z, 0, 0), m.FzCookie())
    m.fz_close_device(dev)
    m.fz_close_device(to)
    return np.frombuffer(pm.samples, "uint8").reshape(pm.height, pm.width, 4).astype("int16")


def _units(glyphs, z, size):
    """Groups [[(character numbers, rectangle)]] of characters that do not overlap each other. The same character drawn twice in a row to look bold counts as one. If
    something else was drawn between them, it may be a cover and rewrite. Those overlapping too much to separate are left out."""
    same, units = {}, []
    for k, (ucs, (x, y), r, font, tall, coat) in enumerate(glyphs):
        if r[2] <= r[0] or r[3] <= r[1] or r[2] <= 0 or r[3] <= 0 or r[0] >= size[1] or r[1] >= size[0]:
            continue
        a, b = int(x / z), int(y / z)
        near = next((u for i in (-1, 0, 1) for j in (-1, 0, 1) for u in same.get((ucs, font, coat, a + i, b + j), ()) if abs(u[1][0] - x) + abs(u[1][1] - y) < z and abs(u[2][3] - u[2][1] - r[3] + r[1]) < z), None)
        if near:
            near[0].append(k)
            near[2] = [min(near[2][0], r[0]), min(near[2][1], r[1]), max(near[2][2], r[2]), max(near[2][3], r[3])]
        else:
            units.append([[k], (x, y), list(r)])
            same.setdefault((ucs, font, coat, a, b), []).append(units[-1])
    groups, full = [], []
    for ks, _, r in units:
        x0, y0, x1, y1 = max(0, int(r[0])), max(0, int(r[1])), int(np.ceil(r[2])), int(np.ceil(r[3]))
        dx, dy = int(x1 - x0 > 6), int(y1 - y0 > 6)  # Touching a neighboring character is fine
        for g, on in zip(groups, full):
            if not on[y0 + dy:y1 - dy, x0 + dx:x1 - dx].any():
                break
        else:
            if len(groups) == 12:
                continue
            groups.append(g := [])
            full.append(on := np.zeros(size, bool))
        on[y0 + dy:y1 - dy, x0 + dx:x1 - dx] = True
        g.append((ks, (slice(y0, y1), slice(x0, x1))))
    return groups


class Screen:
    """What is visible in page rectangle r."""

    def __init__(self, page, r, step=lambda i, n: None):
        self.page, self.step = page, step
        r = fitz.Rect(r) & page.rect
        self.z = z = min(3, (9_000_000 / max(1, abs(r))) ** .5)
        self.box = (r * z).irect
        self.glyphs = []
        self.now = draw(page, z, self.box, glyphs=self.glyphs)[..., :3]
        pm = page.get_pixmap(matrix=fitz.Matrix(z, z), clip=self.box / z, colorspace=fitz.csRGB, alpha=False)
        real, both = self.now.copy(), fitz.IRect(pm.irect) & self.box
        a = np.frombuffer(pm.samples, "uint8").reshape(pm.height, pm.width, 3)
        real[both.y0 - self.box.y0:both.y1 - self.box.y0, both.x0 - self.box.x0:both.x1 - self.box.x0] = a[both.y0 - pm.y:both.y1 - pm.y, both.x0 - pm.x:both.x1 - pm.x]
        self.real = real  # How the engine draws it on screen. Spot colors differ slightly in color
        self.glyphs = [(u, (x - self.box.x0, y - self.box.y0), (q[0] - self.box.x0, q[1] - self.box.y0, q[2] - self.box.x0, q[3] - self.box.y0), font, tall / z, coat) for u, (x, y), q, font, tall, coat in self.glyphs]
        self.shown, self.where, self.bare, self.taken = set(), {}, None, set()
        for k, (_, (x, y), *_) in enumerate(self.glyphs):
            self.where.setdefault((int(x // z), int(y // z)), []).append(k)
        every = set(range(len(self.glyphs)))
        for g in _units(self.glyphs, z, self.now.shape[:2]):
            step(0, 0)
            mine = {k for ks, _ in g for k in ks}
            diff = (abs(self.now - draw(page, z, self.box, skip=mine)[..., :3]).max(2) > 8)
            ink = draw(page, z, self.box, only=True, skip=every - mine)[..., 3]
            for ks, at in g:
                full = ink[at] > min(100, ink[at].max(initial=0) * .5)  # Thin characters like quotation marks leave only faint ink
                n = np.count_nonzero(full)
                if n and np.count_nonzero(full & diff[at]) >= .7 * n and self._agree(at):
                    self.shown.update(ks)

    def _agree(self, at):
        """Whether something is clearly visible here in the on-screen rendering too. If drawn differently, visibility cannot be known."""
        a, b = (np.ptp(v[at], axis=(0, 1)).max() for v in (self.real, self.now))
        return a >= .3 * b

    def _near(self, c):
        """Numbers of the same character that started drawing at the position of character c."""
        x, y, z = c["o"].x * self.z - self.box.x0, c["o"].y * self.z - self.box.y0, self.z
        a, b = int(x // z), int(y // z)
        near = [k for i in (-1, 0, 1) for j in (-1, 0, 1) for k in self.where.get((a + i, b + j), ()) if abs(self.glyphs[k][1][0] - x) + abs(self.glyphs[k][1][1] - y) < z]
        return [k for k in near if chr(max(0, self.glyphs[k][0])) == c["c"]] or (near if len(near) == 1 else [])

    def letters(self, cs):
        """Whether each character in one line cs of engine.page_lines is visible. If text overlaps at the same position, picks the one whose font and size best match
        the line; if it cannot be told which, it counts as invisible."""
        near, votes = [self._near(c) for c in cs], {}
        for c, ks in zip(cs, near):
            for f in {self.glyphs[k][3:5] for k in ks if abs(self.glyphs[k][4] - c["size"]) < .5 or len(ks) == 1}:
                votes[c["font"], f] = votes.get((c["font"], f), 0) + 1
        out = []
        for c, ks in zip(cs, near):
            fs = sorted({self.glyphs[k][3:5] for k in ks}, key=lambda f: -votes.get((c["font"], f), 0))
            if len(fs) > 1 and votes.get((c["font"], fs[0]), 0) == votes.get((c["font"], fs[1]), 0):
                ks = []
            k = next((k for k in ks if self.glyphs[k][3:5] == fs[0] and k in self.shown and k not in self.taken), None)
            self.taken.add(k)
            out.append(k is not None)
        return out

    def pictured(self, r):
        """Whether an image is visible in rectangle r and there is text or a picture there."""
        if self.bare is None:
            light, dark = (draw(self.page, self.z, self.box, back=k, pictures=False)[..., :3] for k in (255, 0))
            self.bare = ((abs(self.now - light).max(2) > 8) | (abs(self.now - dark).max(2) > 8))
        x0, y0, x1, y1 = (int(v) for v in fitz.Rect(r) * self.z + (-self.box.x0, -self.box.y0) * 2)
        dy = (y1 - y0) // 7
        at = slice(max(0, y0 + dy), max(0, y1 - dy)), slice(max(0, x0), max(0, x1))
        on = self.bare[at]
        if not on.size or np.count_nonzero(on) < .7 * on.size or not self._agree(at):
            return False
        return np.subtract(*np.percentile(self.now[at].mean(2)[on], (99, 1))) >= 14
