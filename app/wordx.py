"""Convert a PDF to a Word document (DOCX). Text goes in text boxes at its original position, tables with cell borders become Word tables, photos are images, and
the remaining lines and shapes form a background image behind the text."""
import math
import zipfile
from xml.sax.saxutils import escape

from .engine import EditError, opened
from .layers import lines, side_gaps, split, step
from .slides import EMU, _boxes, _runs, flatten

RISE = .8  # with fixed line spacing, the glyph bottom sits this far below the top of the line
_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
       'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
       'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"')
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
_NONE = '<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="20" w:lineRule="exact"/></w:pPr></w:p>'
twip = lambda v: round(v * 20)
emu = lambda v: round(v * EMU)


class _Paper:
    def __init__(self):
        self.n, self.images = 0, []

    def id(self):
        self.n += 1
        return self.n

    def line(self, p, high, how="LEFT"):
        runs = "".join(
            f'<w:r><w:rPr><w:rFonts w:ascii="{(f := escape(name, {chr(34): "&quot;"}))}" w:hAnsi="{f}" w:eastAsia="{f}" w:cs="{f}" w:hint="eastAsia"/>{"<w:b/>" * key[3]}{"<w:i/>" * key[4]}<w:color w:val="{key[2][1:]}"/>'
            f'<w:spacing w:val="{twip(gap)}"/><w:kern w:val="0"/><w:position w:val="{round(key[5] * key[1] * 2)}"/><w:sz w:val="{min(max(2, round(key[1] * 2)), 3276)}"/></w:rPr><w:t xml:space="preserve">{escape(s)}</w:t></w:r>' for s, key, name, gap in _runs(p)) if p else ""
        return (f'<w:p><w:pPr><w:wordWrap w:val="0"/><w:autoSpaceDE w:val="0"/><w:autoSpaceDN w:val="0"/><w:snapToGrid w:val="0"/><w:spacing w:before="0" w:after="0" w:line="{min(max(20, twip(high)), 31680)}" w:lineRule="exact"/>'
                f'<w:jc w:val="{how.lower()}"/></w:pPr>{runs}</w:p>')

    def _hang(self, x, y, w, h, body, behind=False):
        """Place an object at a position measured from the top left of the paper."""
        n = self.id()
        return (f'<w:r><w:drawing><wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="{n}" behindDoc="{behind:d}" locked="0" layoutInCell="1" allowOverlap="1"><wp:simplePos x="0" y="0"/>'
                f'<wp:positionH relativeFrom="page"><wp:posOffset>{emu(x)}</wp:posOffset></wp:positionH><wp:positionV relativeFrom="page"><wp:posOffset>{emu(y)}</wp:posOffset></wp:positionV><wp:extent cx="{emu(w)}" cy="{emu(h)}"/>'
                f'<wp:effectExtent l="0" t="0" r="0" b="0"/><wp:wrapNone/><wp:docPr id="{n}" name="개체 {n}"/><wp:cNvGraphicFramePr/><a:graphic>{body(n)}</a:graphic></wp:anchor></w:drawing></w:r>')

    def box(self, x, y, w, h, inner, turn=0):
        """Text box without border or fill."""
        rot = f' rot="{round(math.degrees(turn) % 360 * 60000)}"' if abs(turn) > .001 else ""
        return self._hang(x, y, w, h, lambda n: (
            f'<a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"><wps:wsp><wps:cNvSpPr txBox="1"/><wps:spPr><a:xfrm{rot}><a:off x="0" y="0"/><a:ext cx="{emu(w)}" cy="{emu(h)}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
            f'<a:noFill/><a:ln><a:noFill/></a:ln></wps:spPr><wps:txbx><w:txbxContent>{inner}</w:txbxContent></wps:txbx><wps:bodyPr rot="0" vert="horz" wrap="square" lIns="0" tIns="0" rIns="0" bIns="0" anchor="t" anchorCtr="0"><a:noAutofit/></wps:bodyPr></wps:wsp></a:graphicData>'))

    def text(self, box):
        first, size = box[0], max(c["size"] for c in box[0])
        high = box[1][0]["o"].y - box[0][0]["o"].y if len(box) > 1 else size * 1.2
        d, o = first[0]["dir"], first[0]["o"]
        w = max(math.hypot(p[-1]["o"].x - p[0]["o"].x, p[-1]["o"].y - p[0]["o"].y) for p in box) * 1.03 + size * 2.5  # leave a little slack so the line does not wrap
        h, up, turn = high * len(box) + size * .3, high * RISE, math.atan2(d[1], d[0])
        cx, cy = o.x + math.cos(turn) * w / 2 - math.sin(turn) * (h / 2 - up), o.y + math.sin(turn) * w / 2 + math.cos(turn) * (h / 2 - up)
        return self.box(cx - w / 2, cy - h / 2, w, h, "".join(self.line(p, high) for p in box), turn)

    def table(self, xs, ys, cells):
        """A table inside a text box. A table left floating on its own gets repositioned by Word around neighboring objects."""
        at = {(c[4], c[3]): c for c in cells}
        rows = []
        for r in range(len(ys) - 1):
            tcs, c = [], 0
            while c < len(xs) - 1:
                x = at.get((r, c))
                over = None if x else next(k for k in cells if k[4] < r < k[6] and k[3] <= c < k[5])  # merged cell continuing from above
                b, cs, color, c0, r0, c1, r1 = x or over
                ps = lines(cs) if x else []
                how, left, right = side_gaps(ps, b)
                edge = "" if b else "<w:tcBorders>" + "".join(f'<w:{k} w:val="nil"/>' for k in ("top", "left", "bottom", "right")) + "</w:tcBorders>"
                tcs.append(f'<w:tc><w:tcPr><w:tcW w:w="{twip(xs[c1] - xs[c0])}" w:type="dxa"/>{f"<w:gridSpan w:val={chr(34)}{c1 - c0}{chr(34)}/>" if c1 - c0 > 1 else ""}'
                           f'{"" if r1 - r0 < 2 else "<w:vMerge w:val={0}restart{0}/>".format(chr(34)) if x else "<w:vMerge/>"}{edge}{f"<w:shd w:val={chr(34)}clear{chr(34)} w:color={chr(34)}auto{chr(34)} w:fill={chr(34)}{color[1:]}{chr(34)}/>" if color else ""}'
                           f'<w:tcMar><w:left w:w="{twip(left)}" w:type="dxa"/><w:right w:w="{twip(right)}" w:type="dxa"/></w:tcMar><w:vAlign w:val="center"/></w:tcPr>{"".join(self.line(p, step(ps), how) for p in ps) or _NONE}</w:tc>')
                c = c1
            rows.append(f'<w:tr><w:trPr><w:cantSplit/><w:trHeight w:val="{twip(ys[r + 1] - ys[r])}" w:hRule="exact"/></w:trPr>{"".join(tcs)}</w:tr>')
        line = "".join(f'<w:{k} w:val="single" w:sz="4" w:space="0" w:color="000000"/>' for k in ("top", "left", "bottom", "right", "insideH", "insideV"))
        w, h = xs[-1] - xs[0], ys[-1] - ys[0]
        grid = "".join(f'<w:gridCol w:w="{twip(b - a)}"/>' for a, b in zip(xs, xs[1:]))
        body = (f'<w:tbl><w:tblPr><w:tblW w:w="{twip(w)}" w:type="dxa"/><w:tblInd w:w="0" w:type="dxa"/><w:tblBorders>{line}</w:tblBorders><w:tblLayout w:type="fixed"/><w:tblCellMar><w:left w:w="0" w:type="dxa"/><w:right w:w="0" w:type="dxa"/></w:tblCellMar></w:tblPr>'
                f'<w:tblGrid>{grid}</w:tblGrid>{"".join(rows)}</w:tbl>{_NONE}')
        return self.box(xs[0], ys[0], w + 4, h + 6, body)

    def image(self, data, ext, r, behind=False):
        self.images.append((data, ext))
        rid = f"rIdImg{len(self.images)}"
        return self._hang(r.x0, r.y0, r.width, r.height, lambda n: (
            f'<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic><pic:nvPicPr><pic:cNvPr id="{n}" name="이미지 {n}"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{emu(r.width)}" cy="{emu(r.height)}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData>'), behind)


def _size(r):
    """Paper. Word cannot use paper with a side over 22 inches."""
    w, h = (min(max(twip(v), 144), 31680) for v in (r.width, r.height))
    return f'<w:sectPr><w:type w:val="nextPage"/><w:pgSz w:w="{w}" w:h="{h}"{" w:orient={0}landscape{0}".format(chr(34)) if w > h else ""}/><w:pgMar w:top="0" w:right="0" w:bottom="0" w:left="0" w:header="0" w:footer="0" w:gutter="0"/></w:sectPr>'


def to_word(data, dst, step_=lambda i, n: None, scans=()):
    """Write the Word document to dst and return the numbers of the pages inserted as images."""
    bad, paper, out, sec = [], _Paper(), [], ""
    small = '<w:spacing w:before="0" w:after="0" w:line="20" w:lineRule="exact"/>'
    with opened(data) as doc:
        n = len(doc)
        if not n:
            raise EditError("저장할 페이지가 없습니다.")
        flatten(doc)
        for i, page in enumerate(split(doc, scans)):
            now = _size(page.rect)
            if sec and now != sec:
                out.append(f"<w:p><w:pPr>{small}{sec}</w:pPr></w:p>")
            put = [paper.image(*page.back, page.rect, True)] if page.back else []
            put += [paper.table(*t) for t in page.tables] + [paper.image(b, ext, r) for _, r, b, ext in page.photos] + [paper.text(b) for b in _boxes(page.texts)]
            out.append(f'<w:p><w:pPr>{"<w:pageBreakBefore/>" if sec == now else ""}{small}</w:pPr>{"".join(put)}</w:p>')
            sec = now
            if page.flat:
                bad.append(i)
            step_(i + 1, n)
    kind = "application/vnd.openxmlformats-officedocument.wordprocessingml."
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", _HEAD + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
                   f'<Default Extension="png" ContentType="image/png"/><Default Extension="jpeg" ContentType="image/jpeg"/><Override PartName="/word/document.xml" ContentType="{kind}document.main+xml"/><Override PartName="/word/styles.xml" ContentType="{kind}styles+xml"/>'
                   f'<Override PartName="/word/settings.xml" ContentType="{kind}settings+xml"/></Types>')
        rel = lambda rows: _HEAD + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + "".join(f'<Relationship Id="{a}" Type="{_REL}{b}" Target="{c}"/>' for a, b, c in rows) + "</Relationships>"
        z.writestr("_rels/.rels", rel([("rId1", "officeDocument", "word/document.xml")]))
        z.writestr("word/_rels/document.xml.rels", rel([("rId1", "styles", "styles.xml"), ("rId2", "settings", "settings.xml")] + [(f"rIdImg{i}", "image", f"media/image{i}.{ext}") for i, (_, ext) in enumerate(paper.images, 1)]))
        z.writestr("word/styles.xml", f'{_HEAD}<w:styles {_NS}><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="맑은 고딕" w:hAnsi="맑은 고딕" w:eastAsia="맑은 고딕"/><w:lang w:val="en-US" w:eastAsia="ko-KR"/></w:rPr></w:rPrDefault></w:docDefaults>'
                   '<w:style w:type="paragraph" w:default="1" w:styleId="a"><w:name w:val="Normal"/></w:style></w:styles>')
        z.writestr("word/settings.xml", f'{_HEAD}<w:settings {_NS}><w:compat><w:compatSetting w:name="compatibilityMode" w:uri="http://schemas.microsoft.com/office/word" w:val="15"/></w:compat></w:settings>')
        z.writestr("word/document.xml", f'{_HEAD}<w:document {_NS}><w:body>{"".join(out)}{sec}</w:body></w:document>')
        for i, (b, ext) in enumerate(paper.images, 1):
            z.writestr(zipfile.ZipInfo(f"word/media/image{i}.{ext}", (2026, 1, 1, 0, 0, 0)), b)
    return bad
