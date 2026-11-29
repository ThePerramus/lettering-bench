"""Assisted page review: the AI looks at the finished (lettered) page and
lists what needs a second look - text spilling out of its balloon, leftover
original lettering, untranslated text, clear translation mistakes, typos.
It never changes anything: each finding takes you to its spot.
"""

from __future__ import annotations

import json
import logging
import re

import numpy as np
from typing import TYPE_CHECKING

from PySide6 import QtCore, QtGui, QtWidgets

from app.ui.canvas.text_item import TextBlockItem
from app.ui.dayu_widgets.message import MMessage
from modules.translation.processor import Translator
from modules.utils.common_utils import is_close
from modules.utils.language_utils import to_canonical_language_name

if TYPE_CHECKING:
    from controller import ComicTranslate

logger = logging.getLogger(__name__)

ISSUE_TYPES = {
    "overflow": "Overflow",
    "leftover": "Leftover lettering",
    "untranslated": "Untranslated",
    "translation": "Translation",
    "typo": "Typo",
    "other": "Other",
}

_SYSTEM_PROMPT = (
    "You review one page of a comic that was translated from {src} to {tgt} and lettered. "
    "You get the finished page image and a JSON object of its text boxes: each has \"box\" "
    "([x1, y1, x2, y2] in page pixels; the page is {w}x{h}), \"source\" (the original text, "
    "from OCR - it may have OCR errors) and \"translation\" (the lettered text).\n"
    "A box is only roughly where that text is - it is usually larger than the lettering - "
    "so never judge anything from the box coordinates; judge only from what you see.\n"
    "The image has a reference grid, labelled in the margin (small crosses mark the cell "
    "corners; they are not part of the page): columns {first_col}-{last_col} left to right, "
    "rows 1-{rows} top to bottom (cells like \"C7\").\n"
    "List only real problems a careful letterer would fix:\n"
    "- \"overflow\": letters that visibly cross or touch the outline of their balloon or "
    "caption, or are cut off. Text that is close to the edge but inside is fine - do not "
    "report it;\n"
    "- \"leftover\": remains of the original lettering that weren't cleaned;\n"
    "- \"untranslated\": text in {src} left untranslated in the image (signs, captions, sound effects);\n"
    "- \"translation\": a clear mistranslation, omission or a translation that contradicts the image;\n"
    "- \"typo\": spelling or grammar mistakes in the translation;\n"
    "- \"other\": anything else clearly wrong.\n"
    "Do not report style preferences or alternative wordings. At most 15 issues; most important first.\n"
    "Decide each issue before writing it: if you are not sure it is a real problem, leave it out. "
    "Each note is ONE short sentence (at most 25 words) saying what is wrong and the fix - never "
    "your reasoning, doubts or second thoughts.\n"
    "Return only JSON: {{\"issues\": [{{\"block\": \"block_N\" or null, \"cell\": \"C7\", "
    "\"box\": [x1, y1, x2, y2] or null, \"type\": one of the types above, "
    "\"note\": a short explanation in {tgt}}}]}}. "
    "Use \"block\" when the problem is in one of the given boxes. Always give the grid \"cell\" the "
    "problem is in (read it from the grid labels) and, if you can, its \"box\" in page pixels. "
    "Return {{\"issues\": []}} if the page is fine."
)


def parse_issues(response: str, block_count: int) -> list[dict]:
    match = re.search(r"\{[\s\S]*\}", response or "")
    if not match:
        return []
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return []
    issues = []
    for raw in (data.get("issues") or []) if isinstance(data, dict) else []:
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("type") or "other").strip().lower()
        if kind not in ISSUE_TYPES:
            kind = "other"
        block = raw.get("block")
        index = None
        if isinstance(block, str):
            m = re.search(r"(\d+)", block)
            index = int(m.group(1)) if m else None
        elif isinstance(block, int):
            index = block
        if index is not None and not (0 <= index < block_count):
            index = None
        box = raw.get("box")
        if isinstance(box, (list, tuple)) and len(box) == 4:
            try:
                box = [int(round(float(v))) for v in box]
            except (TypeError, ValueError):
                box = None
        else:
            box = None
        note = str(raw.get("note") or "").strip()
        cell = raw.get("cell")
        cell = str(cell).strip().upper() if isinstance(cell, str) and cell.strip() else None
        if index is None and box is None and cell is None and not note:
            continue
        issues.append({"type": kind, "block": index, "box": box, "cell": cell, "note": note})
    return issues


# Longer notes are cut in the list (full text in the tooltip).
NOTE_DISPLAY_CHARS = 160

GRID_COLUMNS = 8
_GRID_MARGIN = 28


def grid_layout(width: int, height: int) -> tuple[int, int]:
    """(columns, rows) of roughly square cells."""
    cols = GRID_COLUMNS
    rows = max(1, int(round(cols * height / max(1, width))))
    return cols, rows


def draw_grid(image: np.ndarray) -> np.ndarray:
    """The page with a light labelled grid and a margin for the labels, so
    the model can say where something is reliably (models disagree on
    coordinate conventions; reading a grid label they don't)."""
    h, w = image.shape[:2]
    cols, rows = grid_layout(w, h)
    m = _GRID_MARGIN
    canvas = QtGui.QImage(w + 2 * m, h + 2 * m, QtGui.QImage.Format.Format_RGB888)
    canvas.fill(QtGui.QColor("white"))
    src = np.ascontiguousarray(image[:, :, :3])
    page = QtGui.QImage(src.data, w, h, 3 * w, QtGui.QImage.Format.Format_RGB888).copy()
    p = QtGui.QPainter(canvas)
    p.drawImage(m, m, page)
    # No lines across the page (they read as outlines crossing the text):
    # ticks in the margin and a small cross at each cell corner.
    p.setPen(QtGui.QPen(QtGui.QColor(0, 120, 255, 170), 1))
    arm = 5
    for c in range(cols + 1):
        x = m + c * w / cols
        p.drawLine(QtCore.QPointF(x, 0), QtCore.QPointF(x, m))
        p.drawLine(QtCore.QPointF(x, m + h), QtCore.QPointF(x, h + 2 * m))
        for r in range(rows + 1):
            y = m + r * h / rows
            p.drawLine(QtCore.QPointF(x - arm, y), QtCore.QPointF(x + arm, y))
            p.drawLine(QtCore.QPointF(x, y - arm), QtCore.QPointF(x, y + arm))
    for r in range(rows + 1):
        y = m + r * h / rows
        p.drawLine(QtCore.QPointF(0, y), QtCore.QPointF(m, y))
        p.drawLine(QtCore.QPointF(m + w, y), QtCore.QPointF(w + 2 * m, y))
    font = p.font()
    font.setPixelSize(16)
    font.setBold(True)
    p.setFont(font)
    p.setPen(QtGui.QColor(0, 90, 200))
    for c in range(cols):
        x = m + (c + 0.5) * w / cols
        for y in (0, m + h):
            p.drawText(QtCore.QRectF(x - 20, y, 40, m), QtCore.Qt.AlignmentFlag.AlignCenter, chr(65 + c))
    for r in range(rows):
        y = m + (r + 0.5) * h / rows
        for x in (0, m + w):
            p.drawText(QtCore.QRectF(x, y - 12, m, 24), QtCore.Qt.AlignmentFlag.AlignCenter, str(r + 1))
    p.end()
    arr = np.array(canvas.constBits()).reshape(canvas.height(), canvas.bytesPerLine())[:, :canvas.width() * 3]
    return arr.reshape(canvas.height(), canvas.width(), 3).copy()


def cell_rect(cell, width: int, height: int):
    m = re.fullmatch(r"([A-Z])\s*(\d+)", cell or "")
    if not m:
        return None
    cols, rows = grid_layout(width, height)
    c, r = ord(m.group(1)) - 65, int(m.group(2)) - 1
    if not (0 <= c < cols and 0 <= r < rows):
        return None
    cw, ch = width / cols, height / rows
    return QtCore.QRectF(c * cw, r * ch, cw, ch)


def locate_finding(finding: dict, width: int, height: int):
    """Where a finding without a block is on the page: its box, read the
    way that agrees with its grid cell (pixels, or 0-1000 normalized in
    x,y or y,x order, as Gemini answers), or else the cell itself."""
    cell = cell_rect(finding.get("cell"), width, height)
    box = finding.get("box")
    candidates = []
    if box:
        a, b, c, d = [float(v) for v in box]
        raw = [
            (a, b, c, d),                                                                # pixels, x/y
            (a * width / 1000, b * height / 1000, c * width / 1000, d * height / 1000),  # 0-1000 x/y
            (b * width / 1000, a * height / 1000, d * width / 1000, c * height / 1000),  # 0-1000 y/x
            (b, a, d, c),                                                                # pixels, y/x
        ]
        for x1, y1, x2, y2 in raw:
            rect = QtCore.QRectF(QtCore.QPointF(x1, y1), QtCore.QPointF(x2, y2)).normalized()
            if rect.width() > 1 and rect.height() > 1 and rect.right() <= width * 1.02 and rect.bottom() <= height * 1.02:
                candidates.append(rect)
    if cell is not None:
        # The reading whose center is nearest the cell's (within half a cell
        # around it); several readings can land near the same cell.
        zone = cell.adjusted(-cell.width() / 2, -cell.height() / 2, cell.width() / 2, cell.height() / 2)
        near = [r for r in candidates if zone.contains(r.center())]
        if near:
            cc = cell.center()
            return min(near, key=lambda r: (r.center().x() - cc.x()) ** 2 + (r.center().y() - cc.y()) ** 2)
        return cell
    return candidates[0] if candidates else None


class ReviewController:
    def __init__(self, main: ComicTranslate):
        self.main = main
        self.findings: dict[str, list[dict]] = {}
        self._highlight = None

    # --- panel -------------------------------------------------------------

    def toggle_panel(self):
        visible = self.main.review_panel_toggle_button.isChecked()
        self.main.review_section_widget.setVisible(visible)
        if visible:
            self.show_findings_for_current_page()
        self.main._reposition_canvas_overlays()

    def _current_file(self) -> str | None:
        files = self.main.image_files
        if files and 0 <= self.main.curr_img_idx < len(files):
            return files[self.main.curr_img_idx]
        return None

    def show_findings_for_current_page(self):
        widget = self.main.review_list
        widget.clear()
        file_path = self._current_file()
        findings = self.findings.get(file_path) if file_path else None
        if findings is None:
            self.main.review_status_label.setText(self.main.tr("This page hasn't been reviewed yet."))
            return
        if not findings:
            self.main.review_status_label.setText(self.main.tr("No problems found on this page."))
            return
        self.main.review_status_label.setText(
            self.main.tr("{0} thing(s) to check - click one to go there.").format(len(findings)))
        for finding in findings:
            label = self.main.tr(ISSUE_TYPES.get(finding["type"], "Other"))
            where = f" (#{finding['block'] + 1})" if finding.get("block") is not None else ""
            note = finding["note"]
            # A model that "thinks out loud" can write a whole paragraph;
            # the list shows its start, the tooltip all of it.
            shown = note if len(note) <= NOTE_DISPLAY_CHARS else note[:NOTE_DISPLAY_CHARS].rstrip() + "\u2026"
            item = QtWidgets.QListWidgetItem(f"{label}{where}: {shown}")
            item.setData(QtCore.Qt.ItemDataRole.UserRole, finding)
            item.setToolTip("<div style='max-width: 420px'>" + note.replace("<", "&lt;") + "</div>")
            widget.addItem(item)

    # --- running a review ----------------------------------------------------

    def review_page(self):
        file_path = self._current_file()
        viewer = self.main.image_viewer
        if not file_path or not viewer.hasPhoto() or self.main.webtoon_mode:
            return
        src = to_canonical_language_name(self.main.s_combo.currentText(), self.main.lang_mapping)
        tgt = to_canonical_language_name(self.main.t_combo.currentText(), self.main.lang_mapping)
        try:
            translator = Translator(self.main, src, tgt)
        except Exception:
            translator = None
        engine = getattr(translator, "engine", None)
        if (translator is None or not translator.is_llm_engine
                or not getattr(engine, "img_as_llm_input", False)
                or not getattr(engine, "supports_images", True)):
            MMessage.error(
                text=self.main.tr("The page review needs an LLM translator that is sent the page image "
                                  "(GPT, Claude, Gemini or Custom, with image input on in Settings)."),
                parent=self.main, duration=None, closable=True,
            )
            return

        self._clear_highlight()
        viewer.deselect_all()
        # The finished page, as it will be exported (text included) - taken
        # here, on the UI thread.
        image = viewer.get_image_array(paint_all=True)
        if image is None:
            return
        h, w = image.shape[:2]
        blocks = {}
        for index, blk in enumerate(self.main.blk_list):
            blocks[f"block_{index}"] = {
                "box": [int(v) for v in blk.xyxy],
                "source": blk.text or "",
                "translation": (blk.translation or "").replace("­", ""),
            }
        cols, rows = grid_layout(w, h)
        system_prompt = _SYSTEM_PROMPT.format(
            src=translator.source_lang_en, tgt=translator.target_lang_en, w=w, h=h,
            first_col="A", last_col=chr(64 + cols), rows=rows,
        )
        sent_image = draw_grid(image)
        extra_context = self.main.settings_page.get_llm_settings().get("extra_context", "")
        user_prompt = f"{extra_context}\n{json.dumps(blocks, ensure_ascii=False, indent=2)}"
        block_count = len(self.main.blk_list)

        def run():
            response = engine._perform_translation(user_prompt, system_prompt, sent_image)
            return parse_issues(response, block_count)

        def done(issues):
            for issue in issues or []:
                issue["page_size"] = (w, h)
            self.findings[file_path] = issues or []
            logger.info("Page review: %d issue(s) on %s", len(issues or []), file_path)
            if file_path == self._current_file():
                self.main.review_panel_toggle_button.setChecked(True)
                self.main.review_section_widget.setVisible(True)
                self.show_findings_for_current_page()
                self.main._reposition_canvas_overlays()

        self.main.review_status_label.setText(self.main.tr("Reviewing..."))
        self.main.loading.setVisible(True)
        self.main.disable_hbutton_group()
        self.main.run_task_threaded(
            self.main.tr("Reviewing page"), run, done,
            self.main.default_error_handler, self.main.on_manual_finished,
        )

    # --- going to a finding ------------------------------------------------

    def _clear_highlight(self):
        item = self._highlight
        self._highlight = None
        if item is None:
            return
        try:
            scene = item.scene()
            if scene is not None:
                scene.removeItem(item)
        except RuntimeError:
            pass  # already deleted with the scene (page switch)

    def _text_item_for_block(self, blk) -> TextBlockItem | None:
        for item in self.main.image_viewer.text_items:
            pos = item.pos()
            if is_close(pos.x(), float(blk.xyxy[0]), 5) and is_close(pos.y(), float(blk.xyxy[1]), 5):
                return item
        return None

    def go_to_finding(self, list_item: QtWidgets.QListWidgetItem):
        finding = list_item.data(QtCore.Qt.ItemDataRole.UserRole) if list_item else None
        if not finding:
            return
        viewer = self.main.image_viewer
        self._clear_highlight()
        rect = None
        index = finding.get("block")
        if index is not None and index < len(self.main.blk_list):
            blk = self.main.blk_list[index]
            text_item = self._text_item_for_block(blk)
            if text_item is not None:
                viewer.deselect_all()
                text_item.selected = True
                text_item.setSelected(True)
                text_item.item_selected.emit(text_item)
                rect = text_item.mapRectToScene(text_item.boundingRect())
            else:
                x1, y1, x2, y2 = [float(v) for v in blk.xyxy]
                rect = QtCore.QRectF(x1, y1, x2 - x1, y2 - y1)
        else:
            w, h = finding.get("page_size") or (0, 0)
            if not w:
                photo = viewer.photo.boundingRect()
                w, h = int(photo.width()), int(photo.height())
            rect = locate_finding(finding, w, h)
        if rect is None:
            return
        pad = 6
        highlight = QtWidgets.QGraphicsRectItem(rect.adjusted(-pad, -pad, pad, pad))
        pen = QtGui.QPen(QtGui.QColor(230, 40, 40), 3, QtCore.Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        highlight.setPen(pen)
        highlight.setZValue(2000)
        viewer._scene.addItem(highlight)
        self._highlight = highlight
        viewer.centerOn(rect.center())
