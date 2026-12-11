"""Coordinate frame shared by image intake and the OCR backend."""

from PIL import ExifTags, Image, ImageOps


def display_frame(image: Image.Image) -> tuple[tuple[int, int], int]:
    orientation = image.getexif().get(ExifTags.Base.Orientation, 1)
    if orientation not in range(2, 9):
        orientation = 1
    width, height = image.size
    size = (height, width) if orientation in (5, 6, 7, 8) else (width, height)
    return size, orientation


def paddle_input(path):
    with Image.open(path) as image:
        size, orientation = display_frame(image)
        if orientation == 1:
            return str(path), size
        from numpy import asarray

        # The path-based reader normally returns BGR; use that same layout here.
        upright = ImageOps.exif_transpose(image).convert("RGB")
        return asarray(upright)[:, :, ::-1].copy(), size
