from __future__ import annotations

import os
import copy
import logging
import numpy as np
from typing import TYPE_CHECKING

from PySide6 import QtCore
from PySide6.QtGui import QColor, QTextCursor

from app.ui.commands.textformat import TextFormatCommand
from app.ui.commands.reshape import ReshapeTextCommand
from app.ui.commands.base import _load_patch_image_rgba
from app.path_materialization import ensure_path_materialized
from app.ui.canvas.text_item import TextBlockState
from app.ui.dayu_widgets.message import MMessage
from modules.utils.balloon_shape import balloon_profile, rotated_balloon_profile
from app.ui.commands.box import AddTextItemCommand, ResizeBlocksCommand
from app.ui.commands.text_edit import TextEditCommand
from app.ui.canvas.text_item import TextBlockItem
from app.ui.canvas.text.text_item_properties import TextItemProperties

from modules.utils.textblock import TextBlock
from modules.rendering.render import TextRenderingSettings, manual_wrap, is_vertical_block, pyside_word_wrap
from modules.utils.pipeline_config import font_selected
from modules.utils.language_utils import get_language_code, get_layout_direction, is_no_space_lang
from modules.utils.language_utils import to_canonical_language_name
from modules.utils.image_utils import get_smart_text_color
from modules.utils.common_utils import is_close
from modules.utils.translator_utils import format_translations, is_renderable_translation
from modules.utils.hyphenation import hyphenate_text
from modules.utils.text_styles import (STYLE_KINDS, apply_style_to_item, block_kind, kind_label, save_default_styles, style_alignment, style_for_block, style_from_item, style_outline_color,
    apply_emphasis, shaped_for_block)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from controller import ComicTranslate

class TextController:
    def __init__(self, main: ComicTranslate):
        self.main = main

        # List of widgets to block signals for during manual rendering
        self.widgets_to_block = [
            self.main.font_dropdown,
            self.main.font_size_dropdown,
            self.main.line_spacing_dropdown,
            self.main.block_font_color_button,
            self.main.outline_font_color_button,
            self.main.outline_width_dropdown,
            self.main.outline_checkbox,
            self.main.text_style_combo,
            self.main.shape_checkbox,
        ]
        self.refresh_text_style_labels()
        self._text_change_timer = QtCore.QTimer(self.main)
        self._text_change_timer.setSingleShot(True)
        self._text_change_timer.setInterval(400)
        self._text_change_timer.timeout.connect(self._commit_pending_text_command)
        self._pending_text_command = None
        self._last_item_text = {}
        self._last_item_html = {}
        self._suspend_text_command = False
        self._is_updating_from_edit = False
        self._render_macro_stack = None

    def connect_text_item_signals(self, text_item: TextBlockItem, force_reconnect: bool = False):
        if getattr(text_item, "_ct_signals_connected", False) and not force_reconnect:
            return

        if force_reconnect:
            try:
                text_item.item_selected.disconnect(self.on_text_item_selected)
            except (TypeError, RuntimeError):
                pass
            try:
                text_item.item_deselected.disconnect(self.on_text_item_deselected)
            except (TypeError, RuntimeError):
                pass
            if hasattr(text_item, "_ct_text_changed_slot"):
                try:
                    text_item.text_changed.disconnect(text_item._ct_text_changed_slot)
                except (TypeError, RuntimeError):
                    pass
            try:
                text_item.text_highlighted.disconnect(self.set_values_from_highlight)
            except (TypeError, RuntimeError):
                pass
            try:
                text_item.format_shortcut.disconnect(self.toggle_format)
            except (TypeError, RuntimeError):
                pass
            try:
                text_item.change_undo.disconnect(self.main.rect_item_ctrl.rect_change_undo)
            except (TypeError, RuntimeError):
                pass

        if not hasattr(text_item, "_ct_text_changed_slot"):
            text_item._ct_text_changed_slot = (
                lambda text, ti=text_item: self.update_text_block_from_item(ti, text)
            )

        text_item.item_selected.connect(self.on_text_item_selected)
        text_item.item_deselected.connect(self.on_text_item_deselected)
        text_item.text_changed.connect(text_item._ct_text_changed_slot)
        text_item.text_highlighted.connect(self.set_values_from_highlight)
        text_item.format_shortcut.connect(self.toggle_format)
        text_item.change_undo.connect(self.main.rect_item_ctrl.rect_change_undo)
        self._last_item_text[text_item] = text_item.toPlainText()
        self._last_item_html[text_item] = text_item.document().toHtml()
        text_item._ct_signals_connected = True

    def clear_text_edits(self):
        self.main.curr_tblock = None
        self.main.curr_tblock_item = None
        self.main.s_text_edit.clear()
        self.main.t_text_edit.clear()

    def on_blk_rendered(self, text: str, font_size: int, blk: TextBlock, image_path: str):
        if not self.main.webtoon_mode:
            if self.main.curr_img_idx < 0 or self.main.curr_img_idx >= len(self.main.image_files):
                return
            current_file = self.main.image_files[self.main.curr_img_idx]
            if os.path.normcase(current_file) != os.path.normcase(image_path):
                return

        if not self.main.image_viewer.hasPhoto():
            print("No main image to add to.")
            return

        target_lang = self.main.lang_mapping.get(self.main.t_combo.currentText(), None)
        trg_lng_cd = get_language_code(target_lang)

        render_settings = self.render_settings()
        font_family = render_settings.font_family
        text_color_str = render_settings.color
        text_color = QColor(text_color_str)

        # Smart Color Override
        text_color = get_smart_text_color(blk.font_color, text_color)

        id = render_settings.alignment_id
        alignment = self.main.button_to_alignment[id]
        line_spacing = float(render_settings.line_spacing)
        outline_color_str = render_settings.outline_color
        outline_color = QColor(outline_color_str) if self.main.outline_checkbox.isChecked() else None
        outline_width = float(render_settings.outline_width)
        bold = render_settings.bold
        italic = render_settings.italic
        underline = render_settings.underline
        direction = render_settings.direction
        vertical = is_vertical_block(blk, trg_lng_cd)

        style = style_for_block(getattr(self.main, "text_styles", {}), blk)
        if style:
            font_family = style.get("font_family") or font_family
            if style.get("text_color"):
                text_color = get_smart_text_color(blk.font_color, QColor(style["text_color"]))
            alignment = style_alignment(style)
            line_spacing = float(style.get("line_spacing") or line_spacing)
            outline_color = style_outline_color(style)
            outline_width = float(style.get("outline_width") or outline_width)
            bold = bool(style.get("bold"))
            italic = bool(style.get("italic"))
            underline = bool(style.get("underline"))

        properties = TextItemProperties(
            text=text,
            font_family=font_family,
            font_size=font_size,
            text_color=text_color,
            alignment=alignment,
            line_spacing=line_spacing,
            outline_color=outline_color,
            outline_width=outline_width,
            bold=bold,
            italic=italic,
            underline=underline,
            direction=direction,
            position=(blk.xyxy[0], blk.xyxy[1]),
            rotation=blk.angle,
            vertical=vertical,
        )
        
        text_item = self.main.image_viewer.add_text_item(properties)
        text_item.set_plain_text(text)

        # manual_wrap() no longer bakes hard line breaks into the text for a
        # normal horizontal, space-based language (see its comment) - it's
        # counting on this box genuinely word-wrapping at the bubble's own
        # width instead, so the text keeps reflowing correctly if the font
        # size changes or the box gets resized later, instead of leaving
        # stale breaks the user has to delete by hand. Vertical/no-space
        # (CJK) text still arrives pre-wrapped and uses its own layout.
        if not vertical and not is_no_space_lang(trg_lng_cd):
            text_item.setTextWidth(blk.xywh[2])

        # Words the AI marked as emphasized in the original go in bold.
        apply_emphasis(text_item, getattr(blk, "emphasis", None))

        # Update or append the block in the main controller's blk_list
        existing_idx = next(
            (
                i for i, b in enumerate(self.main.blk_list)
                if is_close(b.xyxy[0], blk.xyxy[0], 5) and is_close(b.xyxy[1], blk.xyxy[1], 5)
                and is_close(b.angle, blk.angle, 1)
            ),
            None
        )
        if existing_idx is not None:
            self.main.blk_list[existing_idx] = blk
        else:
            self.main.blk_list.append(blk)

        # Oval or rectangle by box type, centered in the balloon. Done before
        # the command is pushed so undo/redo keep the final geometry.
        if not vertical and not is_no_space_lang(trg_lng_cd):
            self.place_in_balloon(
                text_item, blk, shaped_for_block(getattr(self.main, "text_styles", {}), blk))

        command = AddTextItemCommand(self.main, text_item)
        self.main.push_command(command)

    # Inset from the balloon's box edges: its outline and the empty
    # corners of a round balloon.
    BALLOON_INSET = 0.08

    def _balloon_area(self, blk) -> tuple[float, float, float, float]:
        """(x1, y1, x2, y2) the text should sit in: the detected balloon
        minus a margin, or the text's own box when there's no balloon."""
        tx1, ty1, tx2, ty2 = [float(v) for v in blk.xyxy]
        bubble = getattr(blk, "bubble_xyxy", None)
        if bubble is not None:
            bx1, by1, bx2, by2 = [float(v) for v in bubble]
            cx, cy = (tx1 + tx2) / 2, (ty1 + ty2) / 2
            # Only a balloon that actually holds this text.
            if bx2 - bx1 > 4 and by2 - by1 > 4 and bx1 <= cx <= bx2 and by1 <= cy <= by2:
                dx, dy = (bx2 - bx1) * self.BALLOON_INSET, (by2 - by1) * self.BALLOON_INSET
                return bx1 + dx, by1 + dy, bx2 - dx, by2 - dy
        return tx1, ty1, tx2, ty2

    def _shape_page_image(self):
        """The current page as shown (cleaned patches included), for finding
        balloon shapes; fetched once per Render / re-translate."""
        image = getattr(self, "_shape_image_cache", None)
        if image is None:
            image = self.main.image_viewer.get_image_array()
            self._shape_image_cache = image
        return image

    def place_in_balloon(self, text_item: TextBlockItem, blk: TextBlock, shaped: bool, page_image=None):
        """Letters the box as an oval or a rectangle and centers it in its
        balloon. The font size isn't touched: for an oval, the box width is
        chosen so the oval has about the balloon's proportions without
        being wider than it. Text that doesn't fit stays centered and
        overflows evenly. Rotated text works the same, in the balloon
        turned to the text's angle."""
        if blk is None:
            return
        angle = float(getattr(blk, "angle", 0) or 0)
        rotated = abs(angle) > 0.5
        x1, y1, x2, y2 = self._balloon_area(blk)
        area_w, area_h = max(1.0, x2 - x1), max(1.0, y2 - y1)
        center = ((x1 + x2) / 2, (y1 + y2) / 2)
        in_balloon = (x1, y1, x2, y2) != tuple(float(v) for v in blk.xyxy)

        # The balloon's real shape, when it can be found: the lines follow it
        # (and the box takes the free area it leaves) instead of an oval.
        profile = None
        free_w = None
        if shaped and not self.main.webtoon_mode:
            bubble = getattr(blk, "bubble_xyxy", None)
            if bubble is not None and (x1, y1, x2, y2) != tuple(float(v) for v in blk.xyxy):
                if rotated:
                    profile, free_w, _free_h, free_center = rotated_balloon_profile(
                        page_image if page_image is not None else self._shape_page_image(), bubble, angle)
                    if profile is not None:
                        center = free_center
                else:
                    profile, free = balloon_profile(
                        page_image if page_image is not None else self._shape_page_image(), bubble, blk.xyxy)
                    if profile is not None:
                        x1, y1, x2, y2 = free
                        free_w = x2 - x1
                        center = ((x1 + x2) / 2, (y1 + y2) / 2)
        text_item.shape_profile = profile
        text_item.set_shaped(shaped)
        if shaped and profile is not None:
            margin = text_item.document().documentMargin()
            text_item.setTextWidth(free_w + 2 * margin)
        elif shaped:
            target_ratio = area_h / area_w
            best = None  # (key, width)
            step = 0.95
            while step >= 0.35:
                width = area_w * step
                text_item.setTextWidth(width)
                rect = text_item.boundingRect()
                layout = text_item.document().documentLayout()
                ok = bool(getattr(layout, "shaped_ok", True))
                fits = rect.height() <= area_h + 0.5
                # Prefer real ovals that fit, then the closest proportions.
                key = (not ok, not fits, abs(rect.height() / max(1.0, rect.width()) - target_ratio))
                if best is None or key < best[0]:
                    best = (key, width)
                step -= 0.04
            text_item.setTextWidth(best[1])
        elif in_balloon and not rotated:
            # A rectangle inside a detected balloon or caption takes its width
            # (inner margin included), not the original text's, which can be
            # much narrower than a longer translation needs.
            text_item.setTextWidth(area_w)

        # Rotate about the box's own center, then put that center on the
        # balloon's: the same for straight and rotated text.
        text_item.setCenterTransform()
        rect = text_item.boundingRect()
        local_center = rect.center()
        new_x, new_y = center[0] - local_center.x(), center[1] - local_center.y()
        text_item.setPos(new_x, new_y)
        if rotated:
            text_item.setRotation(angle)
        # The block follows its text box: Render and selection match the two
        # by position.
        blk.xyxy = np.array(
            [int(round(new_x)), int(round(new_y)),
             int(round(new_x + rect.width())), int(round(new_y + rect.height()))],
            dtype=np.asarray(blk.xyxy).dtype if hasattr(blk.xyxy, "dtype") else np.int32,
        )

    def _page_image_with_patches(self, file_path: str):
        """A page's image with its cleaned patches painted on (what the
        viewer would show), for finding balloon shapes on pages that aren't
        on screen."""
        image = self.main.manual_workflow_ctrl._load_page_image(file_path)
        if image is None:
            return None
        image = np.array(image[:, :, :3], copy=True)
        height, width = image.shape[:2]
        for patch in sorted(self.main.image_patches.get(file_path, []), key=lambda p: p.get("z", 0.5)):
            try:
                ensure_path_materialized(patch["png_path"])
                rgba = _load_patch_image_rgba(png_path=patch["png_path"])
            except Exception:
                continue
            if rgba is None:
                continue
            x, y, w, h = [int(v) for v in patch["bbox"]]
            x2, y2 = min(width, x + w), min(height, y + h)
            if x2 <= x or y2 <= y or x < 0 or y < 0:
                continue
            src = rgba[: y2 - y, : x2 - x]
            alpha = src[:, :, 3:4].astype(np.float32) / 255.0
            region = image[y:y2, x:x2].astype(np.float32)
            image[y:y2, x:x2] = np.clip(region * (1 - alpha) + src[:, :, :3] * alpha, 0, 255).astype(np.uint8)
        return image

    @staticmethod
    def _detached_text_item(props: TextItemProperties) -> TextBlockItem:
        """A text item built from saved properties like the viewer would,
        but not added to any scene."""
        item = TextBlockItem(
            text=props.text, font_family=props.font_family, font_size=props.font_size,
            render_color=props.text_color, alignment=props.alignment, line_spacing=props.line_spacing,
            outline_color=props.outline_color, outline_width=props.outline_width,
            bold=props.bold, italic=props.italic, underline=props.underline, direction=props.direction,
        )
        item.set_text(props.text, props.width)
        item.set_direction(props.direction)
        item.set_vertical(bool(props.vertical))
        item.set_color(props.text_color)
        item.setPos(QtCore.QPointF(*props.position))
        item.setRotation(props.rotation)
        return item

    def _finish_rendered_pages(self, pending_fit: dict, styles: dict):
        """Multi-page Render's last step, as the single-page Render does per
        box: emphasis in bold, oval/balloon shape by box type, centered in
        the balloon. One page image in memory at a time."""
        for file_path, entries in pending_fit.items():
            state = self.main.image_states.get(file_path)
            if not state:
                continue
            items_state = state.get("viewer_state", {}).get("text_items_state", [])
            page_image = None
            for index, blk in entries:
                if index >= len(items_state):
                    continue
                shaped = shaped_for_block(styles, blk)
                if shaped and page_image is None:
                    page_image = self._page_image_with_patches(file_path)
                try:
                    item = self._detached_text_item(TextItemProperties.from_dict(items_state[index]))
                    apply_emphasis(item, getattr(blk, "emphasis", None))
                    self.place_in_balloon(item, blk, shaped, page_image=page_image)
                    items_state[index] = TextItemProperties.from_text_item(item).to_dict()
                except Exception:
                    logger.exception("Render: couldn't fit a box on %s", file_path)
            page_image = None

    def reshape_after_rotation(self, text_item: TextBlockItem, old_state):
        """A balloon-shaped box was rotated by hand: fit its lines to the
        balloon as seen at the new angle (a rotated letter or newspaper
        cutting becomes a rectangle again), keeping the box's center where
        it was left. Rotation and re-fit are one undo step."""
        old_x, old_y = old_state.rect[0], old_state.rect[1]
        old_rotation = old_state.rotation
        old_origin = (old_state.transform_origin.x(), old_state.transform_origin.y())
        blk = next(
            (b for b in self.main.blk_list
             if is_close(b.xyxy[0], old_x, 5) and is_close(b.xyxy[1], old_y, 5)
             and is_close(b.angle, old_rotation, 1)),
            None,
        )

        def plain_change():
            text_item.change_undo.emit(old_state, TextBlockState.from_item(text_item))

        bubble = getattr(blk, "bubble_xyxy", None) if blk is not None else None
        if blk is None or bubble is None or self.main.webtoon_mode:
            plain_change()
            return

        angle = text_item.rotation()
        self._shape_image_cache = None  # the page may have changed since Render
        image = self._shape_page_image()
        if abs(angle) > 0.5:
            profile, free_w, _free_h, _center = rotated_balloon_profile(image, bubble, angle)
        else:
            profile, free = balloon_profile(image, bubble, blk.xyxy)
            free_w = (free[2] - free[0]) if profile is not None else None
        if profile is None:
            plain_change()
            return

        before = {
            "pos": (float(old_x), float(old_y)), "rotation": float(old_rotation), "origin": old_origin,
            "width": text_item.document().textWidth(), "profile": text_item.shape_profile,
            "blk_xyxy": [int(v) for v in blk.xyxy], "blk_angle": float(blk.angle or 0),
        }
        center = text_item.mapToScene(text_item.boundingRect().center())
        margin = text_item.document().documentMargin()
        text_item.shape_profile = profile
        text_item.sync_shape()
        text_item.setTextWidth(free_w + 2 * margin)
        text_item.setCenterTransform()
        local_center = text_item.boundingRect().center()
        text_item.setPos(center.x() - local_center.x(), center.y() - local_center.y())
        rect = text_item.boundingRect()
        pos = text_item.pos()
        origin = text_item.transformOriginPoint()
        after = {
            "pos": (pos.x(), pos.y()), "rotation": angle, "origin": (origin.x(), origin.y()),
            "width": text_item.document().textWidth(), "profile": profile,
            "blk_xyxy": [int(round(pos.x())), int(round(pos.y())),
                         int(round(pos.x() + rect.width())), int(round(pos.y() + rect.height()))],
            "blk_angle": angle,
        }
        blk.xyxy[:] = after["blk_xyxy"]
        blk.angle = angle
        blk.tr_origin_point = after["origin"]
        self.main.push_command(ReshapeTextCommand(self.main, text_item, before, after))
        self.main.mark_project_dirty()

    def on_text_item_selected(self, text_item: TextBlockItem):
        self._commit_pending_text_command()
        self.main.curr_tblock_item = text_item
        self._last_item_text[text_item] = text_item.toPlainText()
        self._last_item_html[text_item] = text_item.document().toHtml()

        x1, y1 = int(text_item.pos().x()), int(text_item.pos().y())
        rotation = text_item.rotation()

        self.main.curr_tblock = next(
            (
            blk for blk in self.main.blk_list
            if is_close(blk.xyxy[0], x1, 5) and is_close(blk.xyxy[1], y1, 5)
            and is_close(blk.angle, rotation, 1)
            ),
            None
        )

        # Update both s_text_edit and t_text_edit
        if self.main.curr_tblock:
            self.main.s_text_edit.blockSignals(True)
            self.main.s_text_edit.setPlainText(self.main.curr_tblock.text)
            self.main.s_text_edit.blockSignals(False)

        self.main.t_text_edit.blockSignals(True)
        self.main.t_text_edit.setPlainText(text_item.toPlainText())
        self.main.t_text_edit.blockSignals(False)

        self.set_values_for_blk_item(text_item)

    def on_text_item_deselected(self):
        self._commit_pending_text_command()
        selected_items = self.main.image_viewer.get_selected_text_items()
        if selected_items:
            if self.main.curr_tblock_item not in selected_items:
                self.on_text_item_selected(selected_items[-1])
            return
        self.clear_text_edits()

    def _selected_text_items(self) -> list[TextBlockItem]:
        selected_items = self.main.image_viewer.get_selected_text_items()
        if selected_items:
            return selected_items
        return [self.main.curr_tblock_item] if self.main.curr_tblock_item else []

    def _apply_format_to_selected(self, macro_name: str, apply_fn):
        self._apply_format_to_items(self._selected_text_items(), macro_name, apply_fn)

    def _apply_format_to_items(self, items, macro_name: str, apply_fn):
        if not items:
            return

        # Formatting part of a box: its selection must survive the command's
        # redo(), which re-sets the item's HTML and would drop it.
        kept_selections = {}
        for item in items:
            cursor = item.textCursor()
            if item.editing_mode and cursor.hasSelection():
                kept_selections[item] = (cursor.anchor(), cursor.position())

        commands = []
        for item in items:
            command = TextFormatCommand(self.main.image_viewer, item)
            apply_fn(item)
            command.finalize_new_state()
            commands.append(command)

        stack = self.main.undo_group.activeStack()
        if stack is None:
            return

        if len(commands) > 1:
            stack.beginMacro(macro_name)
        try:
            for command in commands:
                stack.push(command)
        finally:
            if len(commands) > 1:
                stack.endMacro()

        for item, (anchor, position) in kept_selections.items():
            cursor = item.textCursor()
            length = item.document().characterCount() - 1
            cursor.setPosition(min(anchor, length))
            cursor.setPosition(min(position, length), QTextCursor.MoveMode.KeepAnchor)
            item.setTextCursor(cursor)

        if self.main.curr_tblock_item in items:
            self.set_values_for_blk_item(self.main.curr_tblock_item)

    def update_text_block(self):
        if self.main.curr_tblock:
            self.main.curr_tblock.text = self.main.s_text_edit.toPlainText()
            self.main.curr_tblock.translation = self.main.t_text_edit.toPlainText()
            self.main.mark_project_dirty()

    def update_text_block_from_edit(self):
        self._is_updating_from_edit = True
        try:
            new_text = self.main.t_text_edit.toPlainText()
            old_translation = None
            old_item_text = None
            if self.main.curr_tblock:
                old_translation = self.main.curr_tblock.translation
                self.main.curr_tblock.translation = new_text

            if self.main.curr_tblock_item and self.main.curr_tblock_item in self.main.image_viewer._scene.items():
                old_item_text = self.main.curr_tblock_item.toPlainText()
                cursor_position = self.main.t_text_edit.textCursor().position()
                self._apply_text_item_text_delta(self.main.curr_tblock_item, new_text)

                # Restore cursor position
                cursor = self.main.t_text_edit.textCursor()
                cursor.setPosition(cursor_position)
                self.main.t_text_edit.setTextCursor(cursor)
            if (old_translation is None or old_translation == new_text) and (
                old_item_text is None or old_item_text == new_text
            ):
                return
        finally:
            self._is_updating_from_edit = False

    def update_text_block_from_item(self, text_item: TextBlockItem, new_text: str):
        if self._suspend_text_command:
            return
        blk = self._find_text_block_for_item(text_item)
        if blk:
            blk.translation = new_text

        if self.main.curr_tblock_item == text_item and not self._is_updating_from_edit:
            self.main.curr_tblock = blk
            self.main.t_text_edit.blockSignals(True)
            self.main.t_text_edit.setPlainText(new_text)
            self.main.t_text_edit.blockSignals(False)

        self._schedule_text_change_command(text_item, new_text, blk)

    def _apply_text_item_text_delta(self, text_item: TextBlockItem, new_text: str):
        old_text = text_item.toPlainText()
        if old_text == new_text:
            return

        prefix = 0
        max_prefix = min(len(old_text), len(new_text))
        while prefix < max_prefix and old_text[prefix] == new_text[prefix]:
            prefix += 1

        suffix = 0
        max_suffix = min(len(old_text) - prefix, len(new_text) - prefix)
        while suffix < max_suffix and old_text[-(suffix + 1)] == new_text[-(suffix + 1)]:
            suffix += 1

        old_mid_end = len(old_text) - suffix
        new_mid_end = len(new_text) - suffix
        old_mid = old_text[prefix:old_mid_end]
        new_mid = new_text[prefix:new_mid_end]

        doc = text_item.document()
        cursor = QTextCursor(doc)
        insert_format = None

        if old_text:
            if prefix < len(old_text):
                cursor.setPosition(prefix)
                insert_format = cursor.charFormat()
            elif prefix > 0:
                cursor.setPosition(prefix - 1)
                insert_format = cursor.charFormat()

        cursor.beginEditBlock()
        if old_mid:
            cursor.setPosition(prefix)
            cursor.setPosition(prefix + len(old_mid), QTextCursor.KeepAnchor)
            cursor.removeSelectedText()
        if new_mid:
            cursor.setPosition(prefix)
            if insert_format is not None:
                cursor.setCharFormat(insert_format)
            cursor.insertText(new_mid)
        cursor.endEditBlock()

    def save_src_trg(self):
        source_lang = to_canonical_language_name(self.main.s_combo.currentText(), self.main.lang_mapping)
        target_lang = to_canonical_language_name(self.main.t_combo.currentText(), self.main.lang_mapping)
        
        if self.main.curr_img_idx >= 0:
            current_file = self.main.image_files[self.main.curr_img_idx]
            self.main.image_states[current_file]['source_lang'] = source_lang
            self.main.image_states[current_file]['target_lang'] = target_lang

        target_en = self.main.lang_mapping.get(target_lang, target_lang)
        t_direction = get_layout_direction(target_en)
        t_text_option = self.main.t_text_edit.document().defaultTextOption()
        t_text_option.setTextDirection(t_direction)
        self.main.t_text_edit.document().setDefaultTextOption(t_text_option)

        if self.main.curr_img_idx >= 0:
            self.main.mark_project_dirty()

    def set_src_trg_all(self):
        source_lang = to_canonical_language_name(self.main.s_combo.currentText(), self.main.lang_mapping)
        target_lang = to_canonical_language_name(self.main.t_combo.currentText(), self.main.lang_mapping)
        for image_path in self.main.image_files:
            self.main.image_states[image_path]['source_lang'] = source_lang
            self.main.image_states[image_path]['target_lang'] = target_lang
        if self.main.image_files:
            self.main.mark_project_dirty()

    def change_all_blocks_size(self, diff: int):
        if len(self.main.blk_list) == 0:
            return
        command = ResizeBlocksCommand(self.main, self.main.blk_list, diff)
        stack = self.main.undo_group.activeStack()
        if stack:
            stack.push(command)
        else:
            command.redo()
            self.main.mark_project_dirty()

    def _find_text_block_for_item(self, text_item: TextBlockItem) -> TextBlock | None:
        if not text_item:
            return None

        x1, y1 = int(text_item.pos().x()), int(text_item.pos().y())
        rotation = text_item.rotation()

        return next(
            (
                blk for blk in self.main.blk_list
                if is_close(blk.xyxy[0], x1, 5)
                and is_close(blk.xyxy[1], y1, 5)
                and is_close(blk.angle, rotation, 1)
            ),
            None
        )

    def _schedule_text_change_command(self, text_item: TextBlockItem, new_text: str, blk: TextBlock | None):
        if self._suspend_text_command:
            return

        pending = self._pending_text_command
        if pending and pending['item'] is not text_item:
            self._commit_pending_text_command()
            pending = None

        new_html = text_item.document().toHtml()
        if pending is None:
            old_text = self._last_item_text.get(text_item, new_text)
            old_html = self._last_item_html.get(text_item, new_html)
            if old_text == new_text:
                self._last_item_text[text_item] = new_text
                self._last_item_html[text_item] = new_html
                return
            pending = {
                'item': text_item,
                'old_text': old_text,
                'new_text': new_text,
                'old_html': old_html,
                'new_html': new_html,
                'blk': blk,
            }
            self._pending_text_command = pending
        else:
            pending['new_text'] = new_text
            pending['new_html'] = new_html
            pending['blk'] = blk

        self._last_item_text[text_item] = new_text
        self._last_item_html[text_item] = new_html
        self._text_change_timer.start()

    def _commit_pending_text_command(self):
        if not self._pending_text_command:
            return
        self._text_change_timer.stop()
        pending = self._pending_text_command
        self._pending_text_command = None

        if pending['old_text'] == pending['new_text']:
            return

        command = TextEditCommand(
            self.main,
            pending['item'],
            pending['old_text'],
            pending['new_text'],
            old_html=pending.get('old_html'),
            new_html=pending.get('new_html'),
            blk=pending['blk']
        )
        stack = self.main.undo_group.activeStack()
        if stack:
            stack.push(command)
        else:
            command.redo()
            self.main.mark_project_dirty()

    def apply_text_from_command(self, text_item: TextBlockItem, text: str,
                                html: str | None = None, blk: TextBlock | None = None):
        self._suspend_text_command = True
        try:
            if text_item and text_item in self.main.image_viewer._scene.items():
                if html is not None:
                    if text_item.document().toHtml() != html:
                        text_item.document().setHtml(html)
                elif text_item.toPlainText() != text:
                    text_item.set_plain_text(text)
            if blk is None:
                blk = self._find_text_block_for_item(text_item)
            if blk:
                blk.translation = text
            if self.main.curr_tblock_item == text_item:
                self.main.curr_tblock = blk
                # Only update if the text is actually different to avoid cursor reset
                if self.main.t_text_edit.toPlainText() != text:
                    self.main.t_text_edit.blockSignals(True)
                    self.main.t_text_edit.setPlainText(text)
                    self.main.t_text_edit.blockSignals(False)
        finally:
            self._suspend_text_command = False
        if text_item:
            self._last_item_text[text_item] = text
            self._last_item_html[text_item] = text_item.document().toHtml()

    # Formatting actions
    def on_font_dropdown_change(self, font_family: str):
        if self._selected_text_items() and font_family:
            font_size = int(self.main.font_size_dropdown.currentText())
            self._apply_format_to_selected(
                "change_text_font",
                lambda item: item.set_font(font_family, font_size),
            )

    def on_font_size_change(self, font_size: str):
        if self._selected_text_items() and font_size:
            font_size = float(font_size)
            self._apply_format_to_selected(
                "change_text_font_size",
                lambda item: item.set_font_size(font_size),
            )

    @staticmethod
    def _parse_number(text: str, default: float) -> float:
        """The editable dropdowns take typed values: accept a decimal comma
        ("0,7") and fall back instead of raising on anything unparseable."""
        try:
            return float((text or "").strip().replace(",", "."))
        except ValueError:
            return default

    def on_line_spacing_change(self, line_spacing: str):
        if self._selected_text_items() and line_spacing:
            spacing = self._parse_number(line_spacing, 0.0)
            if spacing <= 0:
                return
            self._apply_format_to_selected(
                "change_line_spacing",
                lambda item: item.set_line_spacing(spacing),
            )

    def on_font_color_change(self):
        font_color = self.main.get_color()
        if font_color and font_color.isValid():
            self.main.block_font_color_button.setStyleSheet(
                f"background-color: {font_color.name()}; border: none; border-radius: 5px;"
            )
            self.main.block_font_color_button.setProperty('selected_color', font_color.name())
            if self._selected_text_items():
                self._apply_format_to_selected(
                    "change_text_color",
                    lambda item: item.set_color(font_color),
                )

    def left_align(self):
        if self._selected_text_items():
            self._apply_format_to_selected(
                "change_text_alignment",
                lambda item: item.set_alignment(QtCore.Qt.AlignmentFlag.AlignLeft),
            )

    def center_align(self):
        if self._selected_text_items():
            self._apply_format_to_selected(
                "change_text_alignment",
                lambda item: item.set_alignment(QtCore.Qt.AlignmentFlag.AlignCenter),
            )

    def right_align(self):
        if self._selected_text_items():
            self._apply_format_to_selected(
                "change_text_alignment",
                lambda item: item.set_alignment(QtCore.Qt.AlignmentFlag.AlignRight),
            )

    def justify_align(self):
        if self._selected_text_items():
            self._apply_format_to_selected(
                "change_text_alignment",
                lambda item: item.set_alignment(QtCore.Qt.AlignmentFlag.AlignJustify),
            )

    # --- box types and their styles (modules/utils/text_styles.py) -------

    def refresh_text_style_labels(self):
        """Fills the Type combo; types with a saved style get a check mark."""
        combo = self.main.text_style_combo
        current = combo.currentData() if combo.count() else ""
        styles = getattr(self.main, "text_styles", {}) or {}
        with QtCore.QSignalBlocker(combo):
            combo.clear()
            combo.addItem(self.main.tr("(No type)"), "")
            for key, label in STYLE_KINDS:
                text = self.main.tr(label) + ("  \u2713" if key in styles else "")
                combo.addItem(text, key)
            combo.setCurrentIndex(max(0, combo.findData(current or "")))

    def on_text_style_picked(self, index: int):
        """Type picked by hand for the selected box(es): tag them (an LLM
        classification won't change it again) and apply the type's style."""
        kind = self.main.text_style_combo.itemData(index) or ""
        items = self._selected_text_items()
        if not items:
            return
        for item in items:
            blk = self._find_text_block_for_item(item)
            if blk is not None:
                blk.text_style = kind
                blk.text_style_manual = True
        style = (getattr(self.main, "text_styles", {}) or {}).get(kind)
        if style:
            self._apply_format_to_items(items, "apply_text_style", lambda it: apply_style_to_item(it, style))
        self.main.mark_project_dirty()

    def on_shape_toggled(self, checked: bool):
        """Oval (balloon-shaped) lines on/off for the selected boxes."""
        self._apply_format_to_selected("toggle_text_shape", lambda it: it.set_shaped(checked))

    def save_text_style_from_box(self):
        """Saves the selected box's formatting as its type's style, and
        restyles the other boxes of that type on this page."""
        item = self.main.curr_tblock_item
        kind = self.main.text_style_combo.currentData() or ""
        if item is None or not kind:
            MMessage.info(
                text=self.main.tr("Select a text box and pick its type first."),
                parent=self.main, duration=5,
            )
            return
        blk = self._find_text_block_for_item(item)
        if blk is not None:
            blk.text_style = kind
            blk.text_style_manual = True
        style = style_from_item(item)
        self.main.text_styles = dict(getattr(self.main, "text_styles", {}) or {})
        self.main.text_styles[kind] = style
        save_default_styles(self.main.text_styles)
        self.refresh_text_style_labels()

        others = []
        for other in self.main.image_viewer.text_items:
            if other is item:
                continue
            other_blk = self._find_text_block_for_item(other)
            if other_blk is not None and block_kind(other_blk) == kind:
                others.append(other)
        if others:
            self._apply_format_to_items(others, "apply_text_style", lambda it: apply_style_to_item(it, style))
        self.main.mark_project_dirty()
        MMessage.success(
            text=self.main.tr("{0} style saved; applied to {1} other box(es) on this page.").format(
                self.main.tr(kind_label(kind)), len(others)),
            parent=self.main, duration=4,
        )

    _FORMAT_BUTTONS = {"bold": "bold_button", "italic": "italic_button", "underline": "underline_button"}

    def _editing_selection_item(self) -> TextBlockItem | None:
        """The box being edited, if it has words selected in it."""
        item = self.main.curr_tblock_item
        if item is not None and item.editing_mode and item.textCursor().hasSelection():
            return item
        return None

    @staticmethod
    def _selection_has_format(item: TextBlockItem, attribute: str) -> bool:
        return bool(item.get_selected_text_properties(item.textCursor()).get(attribute))

    def toggle_format(self, attribute: str, from_button: bool = False):
        """Bold/italic/underline from the toolbar button or Ctrl+B/I/U.

        With words selected inside the box being edited, the new state comes
        from those words (bold unless they're all bold already), not from the
        button's own checked state - that one may still show whatever was
        applied last, which used to turn a click meant to bolden a word into
        un-bolding it. Without a selection it applies to the whole box(es)."""
        button = getattr(self.main, self._FORMAT_BUTTONS[attribute])
        item = self._editing_selection_item()
        if item is not None:
            state = not self._selection_has_format(item, attribute)
        elif from_button:
            state = button.isChecked()  # the click already toggled it
        else:
            current = self.main.curr_tblock_item
            state = not bool(getattr(current, attribute, False)) if current else not button.isChecked()
        with QtCore.QSignalBlocker(button):
            button.setChecked(state)
        if not self._selected_text_items():
            return
        setter = {"bold": "set_bold", "italic": "set_italic", "underline": "set_underline"}[attribute]
        self._apply_format_to_selected(
            f"change_text_{attribute}",
            lambda it: getattr(it, setter)(state),
        )

    def bold(self, *_):
        self.toggle_format("bold", from_button=True)

    def italic(self, *_):
        self.toggle_format("italic", from_button=True)

    def underline(self, *_):
        self.toggle_format("underline", from_button=True)

    def on_outline_color_change(self):
        outline_color = self.main.get_color()
        if outline_color and outline_color.isValid():
            self.main.outline_font_color_button.setStyleSheet(
                f"background-color: {outline_color.name()}; border: none; border-radius: 5px;"
            )
            self.main.outline_font_color_button.setProperty('selected_color', outline_color.name())
            outline_width = self._parse_number(self.main.outline_width_dropdown.currentText(), 1.0)

            if self._selected_text_items() and self.main.outline_checkbox.isChecked():
                self._apply_format_to_selected(
                    "change_text_outline_color",
                    lambda item: item.set_outline(outline_color, outline_width),
                )

    def on_outline_width_change(self, outline_width):
        if self._selected_text_items() and self.main.outline_checkbox.isChecked():
            outline_width = self._parse_number(self.main.outline_width_dropdown.currentText(), 1.0)
            color_str = self.main.outline_font_color_button.property('selected_color')
            color = QColor(color_str)
            self._apply_format_to_selected(
                "change_text_outline_width",
                lambda item: item.set_outline(color, outline_width),
            )

    def toggle_outline_settings(self, state):
        enabled = True if state == 2 else False
        if self._selected_text_items():
            if not enabled:
                self._apply_format_to_selected(
                    "toggle_text_outline",
                    lambda item: item.set_outline(None, None),
                )
            else:
                outline_width = self._parse_number(self.main.outline_width_dropdown.currentText(), 1.0)
                color_str = self.main.outline_font_color_button.property('selected_color')
                color = QColor(color_str)
                self._apply_format_to_selected(
                    "toggle_text_outline",
                    lambda item: item.set_outline(color, outline_width),
                )

    # Widget helpers
    def block_text_item_widgets(self, widgets):
        # Block signals
        for widget in widgets:
            widget.blockSignals(True)

        # Block Signals is buggy for these, so use disconnect/connect
        self.main.bold_button.clicked.disconnect(self.bold)
        self.main.italic_button.clicked.disconnect(self.italic)
        self.main.underline_button.clicked.disconnect(self.underline)

        self.main.alignment_tool_group.get_button_group().buttons()[0].clicked.disconnect(self.left_align)
        self.main.alignment_tool_group.get_button_group().buttons()[1].clicked.disconnect(self.center_align)
        self.main.alignment_tool_group.get_button_group().buttons()[2].clicked.disconnect(self.right_align)
        self.main.alignment_tool_group.get_button_group().buttons()[3].clicked.disconnect(self.justify_align)

    def unblock_text_item_widgets(self, widgets):
        # Unblock signals
        for widget in widgets:
            widget.blockSignals(False)

        self.main.bold_button.clicked.connect(self.bold)
        self.main.italic_button.clicked.connect(self.italic)
        self.main.underline_button.clicked.connect(self.underline)

        self.main.alignment_tool_group.get_button_group().buttons()[0].clicked.connect(self.left_align)
        self.main.alignment_tool_group.get_button_group().buttons()[1].clicked.connect(self.center_align)
        self.main.alignment_tool_group.get_button_group().buttons()[2].clicked.connect(self.right_align)
        self.main.alignment_tool_group.get_button_group().buttons()[3].clicked.connect(self.justify_align)

    def set_values_for_blk_item(self, text_item: TextBlockItem):

        self.block_text_item_widgets(self.widgets_to_block)

        try:
            # Set values
            self.main.set_font(text_item.font_family)
            self.main.font_size_dropdown.setCurrentText(str(int(text_item.font_size)))

            self.main.line_spacing_dropdown.setCurrentText(str(text_item.line_spacing))

            self.main.block_font_color_button.setStyleSheet(
                f"background-color: {text_item.text_color.name()}; border: none; border-radius: 5px;"
            )
            self.main.block_font_color_button.setProperty('selected_color', text_item.text_color.name())

            if text_item.outline_color is not None:
                self.main.outline_font_color_button.setStyleSheet(
                    f"background-color: {text_item.outline_color.name()}; border: none; border-radius: 5px;"
                )
                self.main.outline_font_color_button.setProperty('selected_color', text_item.outline_color.name())
            else:
                self.main.outline_font_color_button.setStyleSheet(
                    "background-color: white; border: none; border-radius: 5px;"
                )
                self.main.outline_font_color_button.setProperty('selected_color', '#ffffff')

            self.main.outline_width_dropdown.setCurrentText(str(text_item.outline_width))
            self.main.outline_checkbox.setChecked(text_item.outline)

            self.main.bold_button.setChecked(text_item.bold)
            self.main.italic_button.setChecked(text_item.italic)
            self.main.underline_button.setChecked(text_item.underline)

            blk = self._find_text_block_for_item(text_item)
            kind = block_kind(blk) if blk is not None else ""
            combo = self.main.text_style_combo
            combo.setCurrentIndex(max(0, combo.findData(kind)))
            self.main.shape_checkbox.setChecked(bool(getattr(text_item, "shaped", False)))

            alignment_to_button = {
                QtCore.Qt.AlignmentFlag.AlignLeft: 0,
                QtCore.Qt.AlignmentFlag.AlignCenter: 1,
                QtCore.Qt.AlignmentFlag.AlignRight: 2,
                QtCore.Qt.AlignmentFlag.AlignJustify: 3,
            }

            alignment = text_item.alignment
            button_group = self.main.alignment_tool_group.get_button_group()

            if alignment in alignment_to_button:
                button_index = alignment_to_button[alignment]
                button_group.buttons()[button_index].setChecked(True)

        finally:
            self.unblock_text_item_widgets(self.widgets_to_block)

    def set_values_from_highlight(self, item_highlighted = None):

        self.block_text_item_widgets(self.widgets_to_block)

        # Attributes
        font_family = item_highlighted['font_family']
        font_size = item_highlighted['font_size']
        text_color =  item_highlighted['text_color']

        outline_color = item_highlighted['outline_color']
        outline_width =  item_highlighted['outline_width']
        outline = item_highlighted['outline']

        bold = item_highlighted['bold']
        italic =  item_highlighted['italic']
        underline = item_highlighted['underline']

        alignment = item_highlighted['alignment']

        try:
            # Set values
            self.main.set_font(font_family) if font_family else None
            self.main.font_size_dropdown.setCurrentText(str(int(font_size))) if font_size else None

            if text_color is not None:
                self.main.block_font_color_button.setStyleSheet(
                    f"background-color: {text_color}; border: none; border-radius: 5px;"
                )
                self.main.block_font_color_button.setProperty('selected_color', text_color)

            if outline_color is not None:
                self.main.outline_font_color_button.setStyleSheet(
                    f"background-color: {outline_color}; border: none; border-radius: 5px;"
                )
                self.main.outline_font_color_button.setProperty('selected_color', outline_color)
            else:
                self.main.outline_font_color_button.setStyleSheet(
                    "background-color: white; border: none; border-radius: 5px;"
                )
                self.main.outline_font_color_button.setProperty('selected_color', '#ffffff')

            self.main.outline_width_dropdown.setCurrentText(str(outline_width)) if outline_width else None
            self.main.outline_checkbox.setChecked(outline)

            self.main.bold_button.setChecked(bold)
            self.main.italic_button.setChecked(italic)
            self.main.underline_button.setChecked(underline)

            alignment_to_button = {
                QtCore.Qt.AlignmentFlag.AlignLeft: 0,
                QtCore.Qt.AlignmentFlag.AlignCenter: 1,
                QtCore.Qt.AlignmentFlag.AlignRight: 2,
                QtCore.Qt.AlignmentFlag.AlignJustify: 3,
            }

            button_group = self.main.alignment_tool_group.get_button_group()

            if alignment in alignment_to_button:
                button_index = alignment_to_button[alignment]
                button_group.buttons()[button_index].setChecked(True)

        finally:
            self.unblock_text_item_widgets(self.widgets_to_block)

    # Rendering
    def _begin_render_macro(self):
        if self._render_macro_stack is not None:
            return

        stack = self.main.undo_group.activeStack()
        if stack is None:
            return

        stack.beginMacro("render_text")
        self._render_macro_stack = stack

    def _end_render_macro(self):
        stack = self._render_macro_stack
        self._render_macro_stack = None
        if stack is None:
            return

        try:
            stack.endMacro()
        except RuntimeError:
            pass

    def _handle_render_error(self, error_tuple: tuple):
        self._end_render_macro()
        self.main.default_error_handler(error_tuple)

    def render_text(self):
        selected_paths = self.main.get_selected_page_paths()
        if self.main.image_viewer.hasPhoto() and len(selected_paths) > 1:
            self.main.set_tool(None)
            if not font_selected(self.main):
                return
            self.clear_text_edits()
            self.main.loading.setVisible(True)
            self.main.disable_hbutton_group()

            context = self.main.manual_workflow_ctrl._prepare_multi_page_context(selected_paths)
            render_settings = self.render_settings()
            upper = render_settings.upper_case
            line_spacing = self._parse_number(self.main.line_spacing_dropdown.currentText(), 1.0)
            font_family = self.main.font_dropdown.currentText()
            outline_width = self._parse_number(self.main.outline_width_dropdown.currentText(), 1.0)
            bold = self.main.bold_button.isChecked()
            italic = self.main.italic_button.isChecked()
            underline = self.main.underline_button.isChecked()
            align_id = self.main.alignment_tool_group.get_dayu_checked()
            alignment = self.main.button_to_alignment[align_id]
            direction = render_settings.direction
            max_font_size = self.main.settings_page.get_max_font_size()
            min_font_size = self.main.settings_page.get_min_font_size()
            setting_font_color = QColor(render_settings.color)
            outline_color = (
                QColor(render_settings.outline_color)
                if render_settings.outline
                else None
            )

            styles = dict(getattr(self.main, "text_styles", {}) or {})
            # {page: [(index in text_items_state, block)]}: horizontal boxes
            # whose shape, centering and emphasis are applied once the worker
            # is done (they need real text items, which live on the UI thread).
            pending_fit: dict[str, list] = {}

            def render_selected_pages() -> set[str]:
                updated_paths: set[str] = set()
                target_lang_fallback = self.main.t_combo.currentText()
                for file_path in selected_paths:
                    state = self.main.image_states.get(file_path, {})
                    blk_list = state.get("blk_list", [])
                    if not blk_list:
                        continue

                    target_lang = state.get("target_lang", target_lang_fallback)
                    target_lang_en = self.main.lang_mapping.get(target_lang, None)
                    trg_lng_cd = get_language_code(target_lang_en)
                    format_translations(blk_list, trg_lng_cd, upper_case=upper)

                    viewer_state = state.setdefault("viewer_state", {})
                    existing_text_items = list(viewer_state.get("text_items_state", []))
                    existing_keys = {
                        (
                            int(item.get("position", (0, 0))[0]),
                            int(item.get("position", (0, 0))[1]),
                            float(item.get("rotation", 0)),
                        )
                        for item in existing_text_items
                    }

                    new_text_items_state = []
                    for blk in blk_list:
                        blk_key = (int(blk.xyxy[0]), int(blk.xyxy[1]), float(blk.angle))
                        if blk_key in existing_keys:
                            continue

                        x1, y1, block_width, block_height = blk.xywh
                        translation = blk.translation
                        if not is_renderable_translation(translation):
                            continue

                        vertical = is_vertical_block(blk, trg_lng_cd)
                        no_space = is_no_space_lang(trg_lng_cd)
                        live_wrap = not (vertical or no_space)
                        if live_wrap:
                            translation = hyphenate_text(translation, trg_lng_cd)
                        style = style_for_block(styles, blk) or {}
                        s_font = style.get("font_family") or font_family
                        s_line_spacing = float(style.get("line_spacing") or line_spacing)
                        s_outline_width = float(style.get("outline_width") or outline_width)
                        s_bold = bool(style.get("bold", bold))
                        s_italic = bool(style.get("italic", italic))
                        s_underline = bool(style.get("underline", underline))
                        s_alignment = style_alignment(style) if style else alignment
                        s_outline_color = style_outline_color(style) if style else outline_color
                        s_color = QColor(style["text_color"]) if style.get("text_color") else setting_font_color
                        wrapped, font_size, rendered_width, rendered_height = pyside_word_wrap(
                            translation,
                            s_font,
                            block_width,
                            block_height,
                            s_line_spacing,
                            s_outline_width,
                            s_bold,
                            s_italic,
                            s_underline,
                            s_alignment,
                            direction,
                            max_font_size,
                            min_font_size,
                            vertical,
                            no_space,
                            return_metrics=True,
                        )
                        if live_wrap:
                            # Keep the fitted font size but not the baked line
                            # breaks; the box live-wraps at the bubble width.
                            wrapped = translation
                            rendered_width = block_width

                        font_color = get_smart_text_color(blk.font_color, s_color)
                        text_props = TextItemProperties(
                            text=wrapped,
                            font_family=s_font,
                            font_size=font_size,
                            text_color=font_color,
                            alignment=s_alignment,
                            line_spacing=s_line_spacing,
                            outline_color=s_outline_color,
                            outline_width=s_outline_width,
                            bold=s_bold,
                            italic=s_italic,
                            underline=s_underline,
                            direction=direction,
                            position=(x1, y1),
                            rotation=blk.angle,
                            scale=1.0,
                            transform_origin=blk.tr_origin_point if blk.tr_origin_point else (0, 0),
                            width=rendered_width,
                            height=rendered_height,
                            vertical=vertical,
                        )
                        new_text_items_state.append(text_props.to_dict())
                        if live_wrap:
                            pending_fit.setdefault(file_path, []).append(
                                (len(existing_text_items) + len(new_text_items_state) - 1, blk))

                    if new_text_items_state:
                        viewer_state["text_items_state"] = existing_text_items + new_text_items_state
                        viewer_state["push_to_stack"] = True
                        state["blk_list"] = blk_list
                        updated_paths.add(file_path)

                return updated_paths

            def on_selected_render_ready(updated_paths: set[str]) -> None:
                if not updated_paths:
                    return

                if not self.main.webtoon_mode:
                    self._finish_rendered_pages(pending_fit, styles)

                current_file = context["current_file"]
                if current_file in updated_paths:
                    if self.main.webtoon_mode:
                        self.main.manual_workflow_ctrl._set_current_blocks_from_page_state(
                            self.main.image_states.get(current_file, {}).get("blk_list", []),
                            current_page_unloaded=context["current_page_unloaded"],
                        )
                    else:
                        self.main.blk_list = self.main.image_states.get(current_file, {}).get("blk_list", []).copy()
                        self.main.image_ctrl.on_render_state_ready(current_file)

                self.main.mark_project_dirty()

            self.main.run_threaded(
                render_selected_pages,
                on_selected_render_ready,
                self.main.default_error_handler,
                self.main.on_manual_finished,
            )
            return

        if self.main.image_viewer.hasPhoto() and self.main.blk_list:
            self.main.set_tool(None)
            if not font_selected(self.main):
                return
            self._shape_image_cache = None
            self.clear_text_edits()
            self.main.loading.setVisible(True)
            self.main.disable_hbutton_group()

            # Add items to the scene if they're not already present
            for item in self.main.image_viewer.text_items:
                if item not in self.main.image_viewer._scene.items():
                    self.main.image_viewer._scene.addItem(item)

            # Create a dictionary to map text items to their positions and rotations
            existing_text_items = {item: (int(item.pos().x()), int(item.pos().y()), item.rotation()) for item in self.main.image_viewer.text_items}

            # Identify new blocks based on position and rotation
            new_blocks = [
                blk for blk in self.main.blk_list
                if (int(blk.xyxy[0]), int(blk.xyxy[1]), blk.angle) not in existing_text_items.values()
            ]

            logger.info(
                "Render: %d blocks, %d text items, %d new: %s",
                len(self.main.blk_list), len(existing_text_items), len(new_blocks),
                [(list(b.xyxy), b.angle, (b.text or "")[:20], (b.translation or "")[:20]) for b in new_blocks],
            )

            self.main.image_viewer.clear_rectangles()
            self.main.curr_tblock = None
            self.main.curr_tblock_item = None

            render_settings = self.render_settings()
            upper = render_settings.upper_case

            line_spacing = self._parse_number(self.main.line_spacing_dropdown.currentText(), 1.0)
            font_family = self.main.font_dropdown.currentText()
            outline_width = self._parse_number(self.main.outline_width_dropdown.currentText(), 1.0)

            bold = self.main.bold_button.isChecked()
            italic = self.main.italic_button.isChecked()
            underline = self.main.underline_button.isChecked()

            target_lang = self.main.t_combo.currentText()
            target_lang_en = self.main.lang_mapping.get(target_lang, None)
            trg_lng_cd = get_language_code(target_lang_en)

            self.main.run_threaded(
            lambda: format_translations(self.main.blk_list, trg_lng_cd, upper_case=upper)
            )

            min_font_size = self.main.settings_page.get_min_font_size()
            max_font_size = self.main.settings_page.get_max_font_size()

            align_id = self.main.alignment_tool_group.get_dayu_checked()
            alignment = self.main.button_to_alignment[align_id]
            direction = render_settings.direction

            # Retrieve current image path to fix blk_rendered error
            image_path = ""
            if 0 <= self.main.curr_img_idx < len(self.main.image_files):
                image_path = self.main.image_files[self.main.curr_img_idx]

            if new_blocks:
                self._begin_render_macro()

            self.main.run_threaded(
                manual_wrap, 
                self.on_render_complete, 
                self._handle_render_error,
                None, 
                self.main, 
                new_blocks, 
                image_path,
                font_family, 
                line_spacing, 
                outline_width,
                bold, 
                italic, 
                underline, 
                alignment, 
                direction, 
                max_font_size,
                min_font_size,
                styles=dict(getattr(self.main, "text_styles", {}) or {}),
            )

    def on_render_complete(self, rendered_image: np.ndarray):
        # self.main.set_image(rendered_image) 
        self.main.loading.setVisible(False)
        self.main.enable_hbutton_group()
        self._end_render_macro()

    def render_settings(self) -> TextRenderingSettings:
        target_lang = self.main.lang_mapping.get(self.main.t_combo.currentText(), None)
        direction = get_layout_direction(target_lang)

        return TextRenderingSettings(
            alignment_id = self.main.alignment_tool_group.get_dayu_checked(),
            font_family = self.main.font_dropdown.currentText(),
            min_font_size = int(self.main.settings_page.ui.min_font_spinbox.value()),
            max_font_size = int(self.main.settings_page.ui.max_font_spinbox.value()),
            color = self.main.block_font_color_button.property('selected_color'),
            upper_case = self.main.settings_page.ui.uppercase_checkbox.isChecked(),
            outline = self.main.outline_checkbox.isChecked(),
            outline_color = self.main.outline_font_color_button.property('selected_color'),
            outline_width = self.main.outline_width_dropdown.currentText(),
            bold = self.main.bold_button.isChecked(),
            italic = self.main.italic_button.isChecked(),
            underline = self.main.underline_button.isChecked(),
            line_spacing = self.main.line_spacing_dropdown.currentText(),
            direction = direction
        )
