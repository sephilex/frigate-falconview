"""Output sizes of viewing transcodes."""


def _even(value: float) -> int:
    """Return the even number closest to value, at least 2."""
    return max(2, int(value / 2 + 0.5) * 2)


def scaled_size(aspect_width: int, aspect_height: int, height: int) -> tuple[int, int]:
    """Return an even size with the given height and aspect ratio."""
    height = _even(height)
    return _even(aspect_width * height / aspect_height), height


def output_size(
    source_width: int, source_height: int, quality_height: int
) -> tuple[int, int]:
    """Return the width and height to transcode a source to.

    The source is never scaled up: a source that is not taller than the quality
    keeps its size and only its bitrate changes. H.264 needs even dimensions.
    """
    if source_height <= quality_height:
        return _even(source_width), _even(source_height)

    return scaled_size(source_width, source_height, quality_height)
