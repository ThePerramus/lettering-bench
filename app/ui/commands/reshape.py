"""Undo for rotating a balloon-shaped text box: the rotation and the
re-fitted shape (width, outline profile, position) go back and forth as one
step. BoxesChangeCommand only knows position and angle."""

from PySide6.QtCore import QPointF
from PySide6.QtGui import QUndoCommand

from modules.utils.common_utils import is_close


class ReshapeTextCommand(QUndoCommand):
    def __init__(self, main, item, before: dict, after: dict):
        super().__init__("Rotate text box")
        self.main = main
        self.item = item
        self.before = before
        self.after = after
        self._first = True

    def _find_item(self, state: dict):
        viewer = self.main.image_viewer
        item = self.item
        try:
            if item is not None and item.scene() is viewer._scene:
                return item
        except RuntimeError:
            pass  # deleted with its page; look it up again
        x, y = state["pos"]
        for candidate in viewer.text_items:
            pos = candidate.pos()
            if (is_close(pos.x(), x, 2) and is_close(pos.y(), y, 2)
                    and is_close(candidate.rotation(), state["rotation"], 0.5)):
                self.item = candidate
                return candidate
        return None

    def _find_block(self, state: dict):
        x1, y1 = state["blk_xyxy"][:2]
        for blk in self.main.blk_list:
            if (is_close(float(blk.xyxy[0]), x1, 2) and is_close(float(blk.xyxy[1]), y1, 2)
                    and is_close(float(blk.angle or 0), state["blk_angle"], 0.5)):
                return blk
        return None

    def _apply(self, source: dict, target: dict):
        item = self._find_item(source)
        if item is not None:
            item.shape_profile = target["profile"]
            item.sync_shape()
            item.setTextWidth(target["width"])
            item.setTransformOriginPoint(QPointF(*target["origin"]))
            item.setPos(QPointF(*target["pos"]))
            item.setRotation(target["rotation"])
            item.update()
        blk = self._find_block(source)
        if blk is not None:
            blk.xyxy[:] = target["blk_xyxy"]
            blk.angle = target["blk_angle"]
            blk.tr_origin_point = target["origin"]

    def redo(self):
        if self._first:
            # Already applied when the rotation ended.
            self._first = False
            return
        self._apply(self.before, self.after)

    def undo(self):
        self._apply(self.after, self.before)
