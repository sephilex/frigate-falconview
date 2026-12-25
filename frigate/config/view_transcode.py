"""Configuration for transcoding recordings and streams while they are viewed."""

from pydantic import Field, field_validator

from .base import FrigateBaseModel

MAX_LIVE_STREAMS = 16

__all__ = ["MAX_LIVE_STREAMS", "ViewTranscodeConfig", "ViewTranscodeQualityConfig"]


class ViewTranscodeQualityConfig(FrigateBaseModel):
    height: int = Field(
        ge=144,
        le=2160,
        title="Height",
        description="Output height in pixels. The width follows the aspect ratio of the source and the source is never scaled up.",
    )
    bitrate: int = Field(
        ge=64,
        title="Video bitrate",
        description="Target video bitrate in kbps.",
    )

    @property
    def id(self) -> str:
        return f"{self.height}p"


def _default_qualities() -> list[ViewTranscodeQualityConfig]:
    return [
        ViewTranscodeQualityConfig(height=720, bitrate=800),
        ViewTranscodeQualityConfig(height=480, bitrate=400),
        ViewTranscodeQualityConfig(height=360, bitrate=200),
    ]


class ViewTranscodeConfig(FrigateBaseModel):
    enabled: bool = Field(
        default=False,
        title="Enable view transcoding",
        description="Allow viewers to choose a lower bitrate, transcoded while they watch.",
    )
    qualities: list[ViewTranscodeQualityConfig] = Field(
        default_factory=_default_qualities,
        title="Qualities",
        description="Qualities offered to viewers. Each height must be unique.",
    )
    max_recording_jobs: int = Field(
        default=2,
        ge=1,
        le=8,
        title="Maximum recording transcodes",
        description="Number of recording segments that may be transcoded at the same time.",
    )
    max_live_streams: int | None = Field(
        default=None,
        ge=1,
        le=MAX_LIVE_STREAMS,
        title="Maximum live transcodes",
        description="Number of transcoded live streams that may be watched at the same time. Leave empty to allow as many as the free memory permits, up to 16.",
    )
    cache_size_mb: int = Field(
        default=2048,
        ge=256,
        title="Cache size",
        description="Maximum size in MiB of the cache of transcoded recording segments.",
    )

    @field_validator("qualities")
    @classmethod
    def validate_unique_heights(
        cls, value: list[ViewTranscodeQualityConfig]
    ) -> list[ViewTranscodeQualityConfig]:
        heights = [quality.height for quality in value]

        if len(heights) != len(set(heights)):
            raise ValueError("view_transcode.qualities must have unique heights")

        return value

    def get_quality(self, quality_id: str) -> ViewTranscodeQualityConfig | None:
        return next((q for q in self.qualities if q.id == quality_id), None)
