"""Phase 4: compose pages (images + balloons) and export PDF / fixed-layout EPUB."""
import html
import re
import uuid
import zipfile
from pathlib import Path

from PySide6.QtCore import QBuffer, QMarginsF, QPointF, QRectF, QSizeF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPageSize, QPainter, QPainterPath, QPdfWriter, QPen, QPolygonF

from . import bubbles
from .model import Balloon, Page, Panel, Project

PAGE_W = 1600  # px; height follows project.page_ratio


def panel_rect(project: Project, p: Panel, w: float, h: float) -> QRectF:
    margin, gutter = w * 0.04, w * 0.015
    cw = (w - 2 * margin + gutter) / project.cols
    rh = (h - 2 * margin + gutter) / project.rows
    return QRectF(margin + p.col * cw, margin + p.row * rh, p.w * cw - gutter, p.h * rh - gutter)


def render_page(project: Project, folder: Path, page: Page, width: int = PAGE_W) -> QImage:
    height = round(width * project.page_ratio)
    img = QImage(width, height, QImage.Format_RGB32)
    img.fill(Qt.white)
    qp = QPainter(img)
    qp.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
    for p in page.panels:
        r = panel_rect(project, p, width, height)
        if p.chosen is not None and p.chosen < len(p.variants):
            path = folder / p.variants[p.chosen]
            src = QImage(str(path))
        else:
            src = QImage()
        qp.save()
        qp.setClipRect(r)
        if src.isNull():
            qp.fillRect(r, QColor(235, 235, 235))
            for b in p.balloons:
                draw_balloon(qp, b, r, width)
        else:
            # cover: scale to fill the panel, crop the center
            s = max(r.width() / src.width(), r.height() / src.height())
            whole = QRectF(0, 0, src.width() * s, src.height() * s)
            whole.moveCenter(r.center())
            qp.drawImage(whole, src)
            to_page = lambda fx, fy, fw, fh: QRectF(whole.left() + fx * whole.width(), whole.top() + fy * whole.height(),
                                                    fw * whole.width(), fh * whole.height())
            found = place_balloons(p, path)
            matched = [(b, to_page(*found[id(b)].text)) for b in p.balloons if id(b) in found]
            size = min((fit_size(b.text, rect, width) for b, rect in matched), default=0)  # same lettering size in a panel
            for b in p.balloons:
                if id(b) in found:  # balloon drawn by the image model: clean it and letter it
                    qp.drawImage(whole, bubbles.erase_mask(found[id(b)]))
                    letter(qp, b.text, to_page(*found[id(b)].text), size)
                else:
                    draw_balloon(qp, b, r, width)
        qp.restore()
        qp.setPen(QPen(Qt.black, width * 0.002))
        qp.drawRect(r)
    qp.end()
    return img


def place_balloons(p: Panel, path: Path) -> dict[int, "bubbles.Bubble"]:
    """id(balloon) -> detected balloon, for the speech/thought balloons of a panel image."""
    drawn = [b for b in p.balloons if b.kind in ("speech", "thought")]
    if not drawn or not path.exists():
        return {}
    found = bubbles.detect_file(str(path), path.stat().st_mtime)
    return {id(drawn[i]): bub for i, bub in bubbles.match([b.point for b in drawn], found).items()}


LETTER_FLAGS = Qt.TextWordWrap | Qt.AlignCenter


def fit_size(text: str, rect: QRectF, page_w: float) -> int:
    """Biggest font pixel size that fits text in rect (capped, so short lines do not get huge)."""
    font = QFont("Comic Sans MS")
    lo, hi = max(6, round(page_w * 0.008)), max(7, round(page_w * 0.017))
    while lo < hi:  # binary search
        mid = (lo + hi + 1) // 2
        font.setPixelSize(mid)
        br = QFontMetricsF(font).boundingRect(QRectF(0, 0, rect.width(), 1e6), LETTER_FLAGS, text)
        lo, hi = (mid, hi) if br.height() <= rect.height() and br.width() <= rect.width() else (lo, mid - 1)
    return lo


def letter(qp: QPainter, text: str, rect: QRectF, size: int):
    font = QFont("Comic Sans MS")
    font.setPixelSize(size)
    qp.setFont(font)
    qp.setPen(Qt.black)
    qp.drawText(rect, LETTER_FLAGS, text)


def draw_balloon(qp: QPainter, b: Balloon, r: QRectF, page_w: float):
    """Fallback: the app draws the whole balloon (captions, sfx, and balloons the image model did not draw)."""
    font = QFont("Comic Sans MS" if b.kind != "sfx" else "Impact")
    font.setPixelSize(round(page_w * (0.03 if b.kind == "sfx" else 0.016)))
    font.setBold(b.kind == "sfx")
    qp.setFont(font)
    fm = QFontMetricsF(font)
    maxw = max(r.width() * 0.45, fm.horizontalAdvance("M" * 8))
    text_r = fm.boundingRect(QRectF(0, 0, maxw, 10_000), Qt.TextWordWrap | Qt.AlignCenter, b.text)
    pad = fm.height() * 0.3
    box = text_r.adjusted(-pad, -pad, pad, pad)
    if b.kind in ("speech", "thought"):  # an ellipse must be ~1.41x the text box to contain it
        box.setSize(box.size() * 1.42)
    center = QPointF(r.left() + b.point[0] * r.width(), r.top() + b.point[1] * r.height())
    box.moveCenter(center)
    # keep the balloon inside the panel
    box.moveLeft(min(max(box.left(), r.left() + 4), r.right() - box.width() - 4))
    box.moveTop(min(max(box.top(), r.top() + 4), r.bottom() - box.height() - 4))
    pen = QPen(Qt.black, page_w * 0.0015)
    if b.kind == "sfx":
        path = QPainterPath()
        path.addText(0, 0, font, b.text)
        path.translate(box.center() - path.boundingRect().center())
        qp.setPen(QPen(Qt.white, page_w * 0.004))
        qp.drawPath(path)
        qp.fillPath(path, Qt.black)
        return
    qp.setPen(pen)
    qp.setBrush(QColor(255, 250, 220) if b.kind == "caption" else Qt.white)
    if b.kind == "caption":
        qp.drawRect(box)
    else:
        if b.kind == "thought":
            pen.setStyle(Qt.DashLine)
            qp.setPen(pen)
        tail = QPolygonF([QPointF(box.center().x() - box.width() * 0.08, box.bottom() - pad),
                          QPointF(box.center().x() + box.width() * 0.08, box.bottom() - pad),
                          QPointF(box.center().x() - box.width() * 0.05, box.bottom() + fm.height() * 1.2)])
        shape = QPainterPath()
        shape.addEllipse(box)
        tail_path = QPainterPath()
        tail_path.addPolygon(tail)
        qp.drawPath(shape.united(tail_path))
    qp.setPen(Qt.black)
    qp.drawText(box, Qt.TextWordWrap | Qt.AlignCenter, b.text)


def export_pdf(project: Project, folder: Path, out: Path, width: int = PAGE_W, **_):
    w = QPdfWriter(str(out))
    w.setTitle(project.title)
    w.setResolution(150)
    w.setPageSize(QPageSize(QSizeF(210, 210 * project.page_ratio), QPageSize.Millimeter))
    w.setPageMargins(QMarginsF(0, 0, 0, 0))
    qp = QPainter(w)
    for i, page in enumerate(project.pages):
        if i:
            w.newPage()
        qp.drawImage(QRectF(0, 0, w.width(), w.height()), render_page(project, folder, page, width))
    qp.end()


def export_png(project: Project, folder: Path, out: Path, width: int = PAGE_W, **_):
    """One PNG per page in the folder out. The names hold title and language, so exports do not overwrite each other."""
    name = re.sub(r'[\\/:*?"<>|]', "_", project.title).strip() or "page"  # characters Windows refuses in file names
    for i, page in enumerate(project.pages, 1):
        path = out / f"{name} ({project.language}) {i:03}.png"
        if not render_page(project, folder, page, width).save(str(path)):
            raise OSError(f"cannot write {path}")


def _encode(img: QImage, fmt: str, quality: int) -> bytes:
    buf = QBuffer()
    buf.open(QBuffer.WriteOnly)
    img.save(buf, fmt.upper(), quality if fmt == "jpg" else -1)
    return bytes(buf.data())


def export_epub(project: Project, folder: Path, out: Path, width: int = PAGE_W, image: str = "jpg", quality: int = 90, **_):
    """EPUB 3 fixed layout: one full-page image per page, JPEG (small) or PNG (lossless, much bigger)."""
    w, h = width, round(width * project.page_ratio)
    ext, mime = ("png", "image/png") if image == "png" else ("jpg", "image/jpeg")
    title = html.escape(project.title)
    n = len(project.pages)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)  # must be first, uncompressed
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                   '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        for i, page in enumerate(project.pages, 1):
            z.writestr(f"OEBPS/img/p{i}.{ext}", _encode(render_page(project, folder, page, w), ext, quality),
                       compress_type=zipfile.ZIP_STORED)  # images are compressed already
            z.writestr(f"OEBPS/p{i}.xhtml", f'<?xml version="1.0" encoding="utf-8"?><!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml">'
                       f'<head><title>{title} {i}</title><meta name="viewport" content="width={w}, height={h}"/>'
                       f'<style>body{{margin:0}}img{{width:{w}px;height:{h}px;display:block}}</style></head>'
                       f'<body><img src="img/p{i}.{ext}" alt="{i}"/></body></html>')
        z.writestr("OEBPS/nav.xhtml", '<?xml version="1.0" encoding="utf-8"?><!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml" '
                   f'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>{title}</title></head><body><nav epub:type="toc"><ol>'
                   + "".join(f'<li><a href="p{i}.xhtml">{i}</a></li>' for i in range(1, n + 1)) + "</ol></nav></body></html>")
        items = "".join(f'<item id="p{i}" href="p{i}.xhtml" media-type="application/xhtml+xml"/>'
                        f'<item id="i{i}" href="img/p{i}.{ext}" media-type="{mime}"{" properties=\"cover-image\"" if i == 1 else ""}/>'
                        for i in range(1, n + 1))
        spine = "".join(f'<itemref idref="p{i}"/>' for i in range(1, n + 1))
        z.writestr("OEBPS/content.opf", f'<?xml version="1.0" encoding="utf-8"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
                   f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="uid">urn:uuid:{uuid.uuid4()}</dc:identifier>'
                   f'<dc:title>{title}</dc:title><dc:language>{project.language}</dc:language>'
                   '<meta property="dcterms:modified">2000-01-01T00:00:00Z</meta>'
                   '<meta property="rendition:layout">pre-paginated</meta><meta property="rendition:spread">none</meta></metadata>'
                   f'<manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>{items}</manifest>'
                   f'<spine page-progression-direction="{"rtl" if project.rtl else "ltr"}">{spine}</spine></package>')
