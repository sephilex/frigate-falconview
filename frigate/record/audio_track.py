"""Detection of recordings that lost their audio track.

When a camera reconnects with another audio codec, go2rtc keeps the connection
of the recording ffmpeg open but no longer sends it any audio. The video goes
on, so nothing else notices that the recordings are silent.
"""

import itertools
import os
import re
import struct

# segments in a row without audio before it counts as lost
MISSING_SEGMENTS = 3
# A restart leaves a short gap in the recordings, so a camera with unreliable
# audio must not cause one all the time.
RESTART_INTERVAL = 600.0
# far more than the index of the longest segment takes
MAX_INDEX_SIZE = 32 * 1024 * 1024

_AUDIO_HANDLER = re.compile(rb"hdlr.{8}soun", re.DOTALL)
_AUDIO_CODEC_FLAG = re.compile(r"-(acodec|(c|codec)(:a(:.+)?)?)")
# may mean the audio or another stream, such as the index in "-c:1"
_UNCLEAR_CODEC_FLAG = re.compile(r"-(c|codec):(?![avVsdt]).+")


def has_audio_track(path: str) -> bool | None:
    """Return whether an MP4 file has an audio track, None if it cannot be told.

    Only reads the index of the file, which is far cheaper than ffprobe.
    """
    try:
        with open(path, "rb") as file:
            file_size = os.fstat(file.fileno()).st_size
            position = 0

            while len(header := file.read(8)) == 8:
                size, kind = struct.unpack(">I4s", header)
                header_size = 8

                if size == 1:
                    size = struct.unpack(">Q", file.read(8))[0]
                    header_size = 16

                # truncated or corrupt
                if size < header_size or position + size > file_size:
                    return None

                if kind == b"moov":
                    if size > MAX_INDEX_SIZE:
                        return None

                    index = file.read(size - header_size)
                    return _AUDIO_HANDLER.search(index) is not None

                position += size
                file.seek(position)
    except (OSError, struct.error):
        pass

    return None


def copies_audio(output_args: list[str]) -> bool:
    """Return whether ffmpeg output args may store the audio without encoding it.

    Unclear args count as a copy, because taking a copy for an encode can end the
    recording.
    """
    if "-an" in output_args:
        return False

    codec = None

    # the last matching option wins, like in ffmpeg
    for flag, value in itertools.pairwise(output_args):
        if _AUDIO_CODEC_FLAG.fullmatch(flag) or (
            value == "copy" and _UNCLEAR_CODEC_FLAG.fullmatch(flag)
        ):
            codec = value

    return codec == "copy"


class AudioTrackMonitor:
    """Tells when the recordings of a camera lost the audio they had."""

    def __init__(self) -> None:
        # start of the newest segment that is known, or the last reset
        self._newest = 0.0
        self._had_audio = False
        self._missing = 0

    @property
    def lost(self) -> bool:
        return self._had_audio and self._missing >= MISSING_SEGMENTS

    def update(self, segment_time: float, has_audio: bool) -> None:
        """Take note of a finished segment."""
        # Written by an ffmpeg that has been replaced since, or older than one
        # that is already known: segments are checked concurrently.
        if segment_time <= self._newest:
            return

        self._newest = segment_time

        if has_audio:
            self._had_audio = True
            self._missing = 0
        else:
            self._missing += 1

    def reset(self, now: float) -> None:
        """Forget everything before now.

        Audio is not reported as lost again until a segment had some, so a
        camera whose audio was turned off is only restarted once.
        """
        self._newest = now
        self._had_audio = False
        self._missing = 0
