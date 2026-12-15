"""The document engine: one builder and one frame stylesheet shared by every document
skin, with the report's pour setting the text one column a page.

A skin is a directory holding ``skin.css``, which names its faces and may restate any
measure of the frame, and ``fonts/`` with the faces it embeds.
"""

from .build import build
