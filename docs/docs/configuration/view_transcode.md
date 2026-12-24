---
id: view_transcode
title: View Transcoding (FalconView)
---

View transcoding lets a viewer on a slow connection play recordings at a lower bitrate. Recordings are transcoded to H.264 while they are watched, so it needs no extra storage for a substream, works for recordings that already exist, and uses no resources while nobody watches. It is a FalconView extension and is disabled by default. Live streams are not transcoded yet.

```yaml
view_transcode:
  enabled: true
  # offered to viewers, each height must be unique
  qualities:
    - height: 720 # 144 to 2160
      bitrate: 800 # kbps, at least 64
    - height: 480
      bitrate: 400
    - height: 360
      bitrate: 200
  # 1 to 8, segments transcoded at the same time
  max_recording_jobs: 2
  # at least 256, disk space for transcoded segments
  cache_size_mb: 2048
```

A quality is identified by its height, for example `480p`. The width follows the aspect ratio of the recording. A recording that is not taller than a quality keeps its size and only its bitrate changes.

## Rolling back to an older image

Images that do not know `view_transcode` reject the configuration. **Remove the whole `view_transcode` section from the config before rolling back to such an image.**

## API

Any signed in user may ask which qualities are offered:

```
GET /api/falconview/transcode
{"enabled": true, "qualities": [{"id": "480p", "height": 480, "bitrate": 400}]}
```

A user with access to a camera can play its recordings with an HLS playlist:

```
GET /api/falconview/transcode/<camera>/<quality>/start/<start>/end/<end>/index.m3u8
```

The playlist has the same timeline as `/api/vod/<camera>/start/<start>/end/<end>/index.m3u8`, so a player can switch between the original and any quality and stay at the same moment. A playlist covers at most 25 hours. Segments are MPEG-TS with H.264 video. AAC audio is copied and other audio is converted to AAC.

A segment request answers `503` with `Retry-After` when no transcode slot becomes free within about 15 seconds.

## Hardware acceleration

The camera's `ffmpeg.hwaccel_args` preset decides how its recordings are transcoded:

| Preset                                        | Decode, scale and encode |
| --------------------------------------------- | ------------------------ |
| `preset-rkmpp`, `preset-rk-h264`, `-h265`     | Rockchip hardware        |
| `preset-vaapi`                                | VAAPI (not tested)       |
| `preset-nvidia`, `preset-nvidia-h264`, `-h265`| NVIDIA (not tested)      |
| Anything else, including custom arguments     | CPU                      |

Intel QSV, AMD AMF, Vulkan, Jetson and Raspberry Pi presets are transcoded on the CPU, which can be too slow for high resolution cameras. When the hardware of a preset fails, the request fails. Frigate does not fall back to the CPU.

With hardware encoders a keyframe is placed every 50 frames, so the spacing depends on the frame rate of the camera. Each segment always starts with a keyframe.

## Cache

Transcoded segments are cached in `/media/frigate/clips/transcode_cache` and the least recently used ones are removed when the cache is larger than `cache_size_mb`. The directory is never served directly, and a segment is only served while its recording still exists. It can be deleted at any time.

If the disk with the clips cannot be written, only view transcoding fails.
