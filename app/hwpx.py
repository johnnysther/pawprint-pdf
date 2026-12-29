"""Convert a PDF to a Hangul word processor document (HWPX). Text goes into text boxes at its original position, tables with cell borders become Hangul tables, and
photos become images. Other lines and shapes go into a background image behind the text."""
import io
import math
import zipfile
from xml.sax.saxutils import escape

import pymupdf as fitz
from PIL import Image

from .engine import EditError, opened
from .layers import lines, side_gaps, split, step
from .slides import _boxes, _runs, flatten

U = 100  # 1 point is 100 HWPUNIT
RISE = .85  # from the top of a text box to the bottom of the first line's characters. A ratio of the font size
_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>'
_NS = " ".join(f'xmlns:{k}="http://www.hancom.co.kr/hwpml/2011/{v}"' for k, v in (("ha", "app"), ("hp", "paragraph"), ("hs", "section"), ("hc", "core"), ("hh", "head"))) + ' xmlns:opf="http://www.idpf.org/2007/opf/"'
_KINDS = ("HANGUL", "LATIN", "HANJA", "JAPANESE", "OTHER", "SYMBOL", "USER")
_each = lambda v: " ".join(f'{k.lower()}="{v}"' for k in _KINDS)


class _Styles:
    """Numbers of the fonts, character styles and paragraph styles used in the document."""

    def __init__(self):
        self.fonts, self.chars, self.paras, self.fills = {}, {}, {}, {"": 2}  # fills is {cell background color: number of the border and fill style}
        self.char("맑은 고딕", 10, "#000000", False, False, 0)
        self.para("LEFT", 1200)

    def char(self, font, size, color, bold, tilt, gap):
        self.fonts.setdefault(font, len(self.fonts))
        return self.chars.setdefault((font, round(size * 2) / 2, color, bold, tilt, min(max(round(gap), -50), 50)), len(self.chars))

    def fill(self, color):
        return self.fills.setdefault(color, len(self.fills) + 2)

    def para(self, align, line):
        """line is the line spacing (HWPUNIT)."""
        return self.paras.setdefault((align, round(line)), len(self.paras))

    def xml(self, sections):
        fonts = "".join(f'<hh:fontface lang="{k}" fontCnt="{len(self.fonts)}">' + "".join(f'<hh:font id="{i}" face="{escape(f)}" type="TTF" isEmbedded="0"/>' for f, i in self.fonts.items()) + "</hh:fontface>" for k in _KINDS)
        side = lambda n, kind: f'<hh:{n} type="{kind}" width="0.12 mm" color="#000000"/>'
        fills = "".join(f'<hh:borderFill id="{i}" threeD="0" shadow="0" centerLine="NONE" breakCellSeparateLine="0"><hh:slash type="NONE" Crooked="0" isCounter="0"/><hh:backSlash type="NONE" Crooked="0" isCounter="0"/>'
                        + "".join(side(n, kind) for n in ("leftBorder", "rightBorder", "topBorder", "bottomBorder"))
                        + (f'<hc:fillBrush><hc:winBrush faceColor="{color}" hatchColor="#000000" alpha="0"/></hc:fillBrush>' if color else "") + "</hh:borderFill>" for i, kind, color in ((1, "NONE", ""), *((i, "SOLID", c) for c, i in self.fills.items())))
        chars = "".join(
            f'<hh:charPr id="{i}" height="{round(size * U)}" textColor="{color}" shadeColor="none" useFontSpace="1" useKerning="0" symMark="NONE" borderFillIDRef="1"><hh:fontRef {_each(self.fonts[f])}/><hh:ratio {_each(100)}/>'
            f'<hh:spacing {_each(gap)}/><hh:relSz {_each(100)}/><hh:offset {_each(0)}/>{"<hh:italic/>" * tilt}{"<hh:bold/>" * bold}</hh:charPr>' for (f, size, color, bold, tilt, gap), i in self.chars.items())
        paras = "".join(
            f'<hh:paraPr id="{i}" tabPrIDRef="0" condense="0" fontLineHeight="0" snapToGrid="1" suppressLineNumbers="0" checked="0"><hh:align horizontal="{align}" vertical="BASELINE"/><hh:heading type="NONE" idRef="0" level="0"/>'
            f'<hh:breakSetting breakLatinWord="KEEP_WORD" breakNonLatinWord="KEEP_WORD" widowOrphan="0" keepWithNext="0" keepLines="0" pageBreakBefore="0" lineWrap="BREAK"/><hh:autoSpacing eAsianEng="0" eAsianNum="0"/>'
            f'<hh:margin><hc:intent value="0" unit="HWPUNIT"/><hc:left value="0" unit="HWPUNIT"/><hc:right value="0" unit="HWPUNIT"/><hc:prev value="0" unit="HWPUNIT"/><hc:next value="0" unit="HWPUNIT"/></hh:margin>'
            f'<hh:lineSpacing type="FIXED" value="{line}" unit="HWPUNIT"/><hh:border borderFillIDRef="1" offsetLeft="0" offsetRight="0" offsetTop="0" offsetBottom="0" connect="0" ignoreMargin="0"/></hh:paraPr>' for (align, line), i in self.paras.items())
        return (f'{_HEAD}<hh:head {_NS} version="1.4" secCnt="{sections}"><hh:beginNum page="1" footnote="1" endnote="1" pic="1" tbl="1" equation="1"/><hh:refList><hh:fontfaces itemCnt="7">{fonts}</hh:fontfaces>'
                f'<hh:borderFills itemCnt="{len(self.fills) + 1}">{fills}</hh:borderFills><hh:charProperties itemCnt="{len(self.chars)}">{chars}</hh:charProperties>'
                f'<hh:tabProperties itemCnt="1"><hh:tabPr id="0" autoTabLeft="0" autoTabRight="0"/></hh:tabProperties><hh:paraProperties itemCnt="{len(self.paras)}">{paras}</hh:paraProperties>'
                f'<hh:styles itemCnt="1"><hh:style id="0" type="PARA" name="바탕글" engName="Normal" paraPrIDRef="0" charPrIDRef="0" nextStyleIDRef="0" langID="1042" lockForm="0"/></hh:styles></hh:refList>'
                f'<hh:compatibleDocument targetProgram="HWP201X"><hh:layoutCompatibility/></hh:compatibleDocument></hh:head>')


class _Paper:
    """Stack up the document's paragraphs in order. Each page hangs all of its objects on one empty paragraph."""

    def __init__(self):
        self.look, self.out, self.images, self.n, self.objects = _Styles(), [], [], 0, []

    def take(self):
        """Take out the content of the pages finished so far."""
        out, self.out = "".join(self.out), []
        return out

    def id(self):
        self.n += 1
        return self.n

    def turn(self):
        """Finish one page with the objects placed so far."""
        self.out.append(f'<hp:p id="{self.id()}" paraPrIDRef="0" styleIDRef="0" pageBreak="{bool(self.out):d}" columnBreak="0" merged="0"><hp:run charPrIDRef="0">{"".join(self.objects)}<hp:t/></hp:run></hp:p>')
        self.objects = []

    def runs(self, cs):
        """Characters grouped by identical style. Letter spacing is matched to the original width."""
        out = []
        for s, key, name, gap in _runs(cs):
            size = key[1]
            out.append(f'<hp:run charPrIDRef="{self.look.char(name, size, key[2], key[3], key[4], gap / size * 100)}"><hp:t>{escape(s)}</hp:t></hp:run>')
        return "".join(out)

    def lines(self, ps, align, step):
        k = self.look.para(align, step * U)
        return "".join(f'<hp:p id="{self.id()}" paraPrIDRef="{k}" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">{self.runs(p) if p else "<hp:run charPrIDRef={0}0{0}><hp:t/></hp:run>".format(chr(34))}</hp:p>' for p in ps)

    def _where(self, r, z):
        """Size and position measured from the top left of the paper."""
        return (f'<hp:sz width="{round(r.width * U)}" widthRelTo="ABSOLUTE" height="{round(r.height * U)}" heightRelTo="ABSOLUTE" protect="0"/><hp:pos treatAsChar="0" affectLSpacing="0" flowWithText="0" allowOverlap="1" holdAnchorAndSO="0" '
                f'vertRelTo="PAPER" horzRelTo="PAPER" vertAlign="TOP" horzAlign="LEFT" vertOffset="{max(0, round(r.y0 * U))}" horzOffset="{max(0, round(r.x0 * U))}"/><hp:outMargin left="0" right="0" top="0" bottom="0"/>')

    def _form(self, w, h, turn=0):
        """Marker for an object that is not resized or rotated. For rotated text, its angle is written."""
        c, n = math.cos(math.radians(turn)), math.sin(math.radians(turn))
        e, f = w / 2 - c * w / 2 + n * h / 2, h / 2 - n * w / 2 - c * h / 2
        return (f'<hp:offset x="0" y="0"/><hp:orgSz width="{w}" height="{h}"/><hp:curSz width="{w}" height="{h}"/><hp:flip horizontal="0" vertical="0"/><hp:rotationInfo angle="{round(turn) % 360}" centerX="{w // 2}" centerY="{h // 2}" rotateimage="1"/>'
                '<hp:renderingInfo><hc:transMatrix e1="1" e2="0" e3="0" e4="0" e5="1" e6="0"/><hc:scaMatrix e1="1" e2="0" e3="0" e4="0" e5="1" e6="0"/>'
                f'<hc:rotMatrix e1="{c:.6f}" e2="{-n:.6f}" e3="{e:.2f}" e4="{n:.6f}" e5="{c:.6f}" e6="{f:.2f}"/></hp:renderingInfo>')

    def text(self, box):
        """Text box holding consecutive lines. The text box has no border or background."""
        first, size = box[0], max(c["size"] for c in box[0])
        step = box[1][0]["o"].y - box[0][0]["o"].y if len(box) > 1 else size * 1.2
        d, o = first[0]["dir"], first[0]["o"]
        w = max(math.hypot(p[-1]["o"].x - p[0]["o"].x, p[-1]["o"].y - p[0]["o"].y) for p in box) * 1.03 + size * 2.5  # leave a little extra room so that lines do not wrap
        h, up, turn = max(step, size * 1.2) * len(box), size * RISE, math.atan2(d[1], d[0])
        cx, cy = o.x + math.cos(turn) * w / 2 - math.sin(turn) * (h / 2 - up), o.y + math.sin(turn) * w / 2 + math.cos(turn) * (h / 2 - up)
        r, W, H, n = fitz.Rect(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), round(w * U), round(h * U), self.id()
        self.objects.append(
            f'<hp:rect id="{n}" zOrder="{n}" numberingType="NONE" textWrap="IN_FRONT_OF_TEXT" textFlow="BOTH_SIDES" lock="0" dropcapstyle="None" href="" groupLevel="0" instid="{n}" ratio="0">{self._form(W, H, math.degrees(turn))}'
            '<hp:lineShape color="#000000" width="0" style="NONE" endCap="FLAT" headStyle="NORMAL" tailStyle="NORMAL" headfill="1" tailfill="1" headSz="SMALL_SMALL" tailSz="SMALL_SMALL" outlineStyle="NORMAL" alpha="0"/>'
            f'<hp:drawText lastWidth="{W}" name="" editable="0"><hp:subList id="" textDirection="HORIZONTAL" lineWrap="BREAK" vertAlign="TOP" linkListIDRef="0" linkListNextIDRef="0" textWidth="0" textHeight="0" hasTextRef="0" hasNumRef="0">'
            f'{self.lines(box, "LEFT", step)}</hp:subList><hp:textMargin left="0" right="0" top="0" bottom="0"/></hp:drawText><hc:pt0 x="0" y="0"/><hc:pt1 x="{W}" y="0"/><hc:pt2 x="{W}" y="{H}"/><hc:pt3 x="0" y="{H}"/>{self._where(r, n)}</hp:rect>')

    def table(self, xs, ys, cells):
        """Table. xs and ys are the cell boundaries and cells is [(rectangle, characters, background color, column, row, end column, end row)]. Without a rectangle, the
    spot was empty in the original."""
        rows = {}
        for b, cs, color, c0, r0, c1, r1 in cells:
            ps = lines(cs)
            side, left, right = side_gaps(ps, b)
            left, right = round(left * U), round(right * U)
            rows.setdefault(r0, []).append((c0, f'<hp:tc name="" header="0" hasMargin="1" protect="0" editable="0" dirty="0" borderFillIDRef="{self.look.fill(color) if b else 1}"><hp:subList id="" textDirection="HORIZONTAL" lineWrap="BREAK" vertAlign="CENTER" linkListIDRef="0" '
                                                f'linkListNextIDRef="0" textWidth="0" textHeight="0" hasTextRef="0" hasNumRef="0">{self.lines(ps or [[]], side, step(ps))}</hp:subList><hp:cellAddr colAddr="{c0}" rowAddr="{r0}"/><hp:cellSpan colSpan="{c1 - c0}" rowSpan="{r1 - r0}"/>'
                                                f'<hp:cellSz width="{round((xs[c1] - xs[c0]) * U)}" height="{round((ys[r1] - ys[r0]) * U)}"/><hp:cellMargin left="{left}" right="{right}" top="0" bottom="0"/></hp:tc>'))
        body = "".join(f'<hp:tr>{"".join(x for _, x in sorted(rows.get(r, []), key=lambda t: t[0]))}</hp:tr>' for r in range(len(ys) - 1))
        n = self.id()
        self.objects.append(f'<hp:tbl id="{n}" zOrder="{n}" numberingType="TABLE" textWrap="IN_FRONT_OF_TEXT" textFlow="BOTH_SIDES" lock="0" dropcapstyle="None" pageBreak="NONE" repeatHeader="0" '
                            f'rowCnt="{len(ys) - 1}" colCnt="{len(xs) - 1}" cellSpacing="0" borderFillIDRef="2" noAdjust="0">{self._where(fitz.Rect(xs[0], ys[0], xs[-1], ys[-1]), n)}<hp:inMargin left="100" right="100" top="0" bottom="0"/>{body}</hp:tbl>')

    def image(self, data, ext, r, wrap="IN_FRONT_OF_TEXT"):
        with Image.open(io.BytesIO(data)) as im:
            pw, ph = im.size
        w, h, name, dim, n = round(r.width * U), round(r.height * U), f"image{len(self.images) + 1}", (pw * 75, ph * 75), self.id()
        self.images.append((name, "jpg" if ext == "jpeg" else ext, data))
        self.objects.append(f'<hp:pic id="{n}" zOrder="{n}" numberingType="PICTURE" textWrap="{wrap}" textFlow="BOTH_SIDES" lock="0" dropcapstyle="None" href="" groupLevel="0" instid="{n}" reverse="0">{self._form(w, h)}'
                            f'<hc:img binaryItemIDRef="{name}" bright="0" contrast="0" effect="REAL_PIC" alpha="0"/><hp:imgRect><hc:pt0 x="0" y="0"/><hc:pt1 x="{w}" y="0"/><hc:pt2 x="{w}" y="{h}"/><hc:pt3 x="0" y="{h}"/></hp:imgRect>'
                            f'<hp:imgClip left="0" right="{dim[0]}" top="0" bottom="{dim[1]}"/><hp:inMargin left="0" right="0" top="0" bottom="0"/><hp:imgDim dimwidth="{dim[0]}" dimheight="{dim[1]}"/><hp:effects/>{self._where(r, n)}</hp:pic>')


def _add(paper, page):
    """Convert one page."""
    if page.back:
        paper.image(*page.back, page.rect, "BEHIND_TEXT")
    for t in page.tables:
        paper.table(*t)
    for _, r, data, ext in page.photos:
        paper.image(data, ext, r)
    for box in _boxes(page.texts):
        paper.text(box)
    paper.turn()


def _section(paper, size, body):
    """One section made of pages of the same size."""
    W, H = (round(v * U) for v in size)
    note = lambda k: (f'<hp:{k}><hp:autoNumFormat type="DIGIT" userChar="" prefixChar="" suffixChar=")" supscript="0"/><hp:noteLine length="-1" type="SOLID" width="0.12 mm" color="#000000"/>'
                      '<hp:noteSpacing betweenNotes="283" belowLine="567" aboveLine="850"/><hp:numbering type="CONTINUOUS" newNum="1"/>' + ('<hp:placement place="EACH_COLUMN" beneathText="0"/>' if k == "footNotePr" else '<hp:placement place="END_OF_DOCUMENT" beneathText="0"/>') + f"</hp:{k}>")
    sec = (f'<hp:run charPrIDRef="0"><hp:secPr id="" textDirection="HORIZONTAL" spaceColumns="1134" tabStop="8000" outlineShapeIDRef="0" memoShapeIDRef="0" textVerticalWidthHead="0" masterPageCnt="0"><hp:grid lineGrid="0" charGrid="0" wonggojiFormat="0"/>'
           '<hp:startNum pageStartsOn="BOTH" page="0" pic="0" tbl="0" equation="0"/><hp:visibility hideFirstHeader="0" hideFirstFooter="0" hideFirstMasterPage="0" border="SHOW_ALL" fill="SHOW_ALL" hideFirstPageNum="0" hideFirstEmptyLine="0" showLineNumber="0"/>'
           f'<hp:pagePr landscape="{"NARROWLY" if W > H else "WIDELY"}" width="{min(W, H)}" height="{max(W, H)}" gutterType="LEFT_ONLY"><hp:margin header="0" footer="0" gutter="0" left="0" right="0" top="0" bottom="0"/></hp:pagePr>'
           f'{note("footNotePr")}{note("endNotePr")}</hp:secPr><hp:ctrl><hp:colPr id="" type="NEWSPAPER" layout="LEFT" colCount="1" sameSz="1" sameGap="0"/></hp:ctrl></hp:run>')
    at = body.index(">", body.index("<hp:p ")) + 1
    return f"{_HEAD}<hs:sec {_NS}>{body[:at]}{sec}{body[at:]}</hs:sec>"


def to_hwpx(data, dst, step=lambda i, n: None, scans=()):
    """Write the Hangul document to dst and return the numbers of the pages inserted as images."""
    bad, sections, paper, size = [], [], _Paper(), None
    with opened(data) as doc:
        n = len(doc)
        if not n:
            raise EditError("저장할 페이지가 없습니다.")
        flatten(doc)
        for i, page in enumerate(split(doc, scans)):
            now = round(page.rect.width, 1), round(page.rect.height, 1)
            if size and now != size:  # in Hangul the paper size is set per section
                sections.append(_section(paper, size, paper.take()))
            size = now
            _add(paper, page)
            if page.flat:
                bad.append(i)
            step(i + 1, n)
        sections.append(_section(paper, size, paper.take()))
    mime, names = {"jpg": "image/jpg", "png": "image/png"}, [f"section{i}" for i in range(len(sections))]
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", "application/hwp+zip", zipfile.ZIP_STORED)
        z.writestr("version.xml", f'{_HEAD}<hv:HCFVersion xmlns:hv="http://www.hancom.co.kr/hwpml/2011/version" tagetApplication="WORDPROCESSOR" major="5" minor="1" micro="0" buildNumber="1" os="1" xmlVersion="1.4" application="YorangPDF" appVersion="1"/>')
        z.writestr("META-INF/container.xml", f'{_HEAD}<ocf:container xmlns:ocf="urn:oasis:names:tc:opendocument:xmlns:container"><ocf:rootfiles><ocf:rootfile full-path="Contents/content.hpf" media-type="application/hwpml-package+xml"/></ocf:rootfiles></ocf:container>')
        z.writestr("settings.xml", f'{_HEAD}<ha:HWPApplicationSetting {_NS}><ha:CaretPosition listIDRef="0" paraIDRef="0" pos="0"/></ha:HWPApplicationSetting>')
        for name, ext, b in paper.images:
            z.writestr(zipfile.ZipInfo(f"BinData/{name}.{ext}", (2026, 1, 1, 0, 0, 0)), b)
        z.writestr("Contents/header.xml", paper.look.xml(len(sections)))
        for name, x in zip(names, sections):
            z.writestr(f"Contents/{name}.xml", x)
        z.writestr("Contents/content.hpf", f'{_HEAD}<opf:package {_NS} version="" unique-identifier="" id=""><opf:metadata><opf:title/><opf:language>ko</opf:language></opf:metadata><opf:manifest>'
                   '<opf:item id="header" href="Contents/header.xml" media-type="application/xml"/><opf:item id="settings" href="settings.xml" media-type="application/xml"/>'
                   + "".join(f'<opf:item id="{n}" href="Contents/{n}.xml" media-type="application/xml"/>' for n in names)
                   + "".join(f'<opf:item id="{n}" href="BinData/{n}.{e}" media-type="{mime[e]}" isEmbeded="1"/>' for n, e, _ in paper.images)
                   + '</opf:manifest><opf:spine><opf:itemref idref="header" linear="yes"/>' + "".join(f'<opf:itemref idref="{n}" linear="yes"/>' for n in names) + "</opf:spine></opf:package>")
    return bad
