"""What an edit changed in a picture.

An edited hero is a new picture from the image model, resized and encoded
again, so every pixel differs a little. A light blur and a threshold leave out
that noise and keep what the edit really did.
"""

from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter

BLUR_RADIUS = 2
# 8% of the range of a colour channel. Encoding the December 30 hero again at
# quality 50 reaches 5%; its real edit reaches 90%.
THRESHOLD = 20


@dataclass(frozen=True)
class Comparison:
    after: Image.Image
    mask: Image.Image  # 255 where the picture changed
    share: float  # of the picture that changed, 0 to 1

    def highlight(self) -> Image.Image:
        """The new picture with the untouched areas dimmed."""
        # Leave out stray dots of a pixel or two, unless they are all there is,
        # and widen what is left so that a change is not cut off at its edge.
        solid = self.mask.filter(ImageFilter.MinFilter(3))
        mask = solid if solid.getbbox() else self.mask
        mask = mask.filter(ImageFilter.MaxFilter(17)).filter(ImageFilter.GaussianBlur(3))
        dimmed = self.after.point(lambda value: int(value * 0.36))
        return Image.composite(self.after, dimmed, mask)


def compare(before: Path, after: Path) -> Comparison:
    with Image.open(before) as image:
        old = image.convert("RGB")
    with Image.open(after) as image:
        new = image.convert("RGB")
    if old.size != new.size:
        old = old.resize(new.size, Image.LANCZOS)
    blur = ImageFilter.GaussianBlur(BLUR_RADIUS)
    red, green, blue = ImageChops.difference(old.filter(blur), new.filter(blur)).split()
    largest = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    mask = largest.point(lambda value: 255 if value > THRESHOLD else 0)
    return Comparison(new, mask, mask.histogram()[255] / (new.width * new.height))
