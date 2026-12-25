---
id: view_transcode
title: View Transcoding (FalconView)
---

View transcoding lets a viewer on a slow connection watch recordings and live view at a lower bitrate. Video is transcoded to H.264 while it is watched, so it needs no extra storage for a substream, works for recordings that already exist, and uses no resources while nobody watches. It is a FalconView extension and is disabled by default.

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
  # 1 to 16, live streams watched at the same time
  max_live_streams: 3
  # at least 256, disk space for transcoded segments
  cache_size_mb: 2048
```

A quality is identified by its height, for example `480p`. For recordings, the width follows the aspect ratio of the recording, and a recording that is not taller than a quality keeps its size so only its bitrate changes. For live view, see [the size of live streams](#size-and-quality-of-live-streams).

## Rolling back to an older image

Images that do not know `view_transcode` reject the configuration. **Remove the whole `view_transcode` section from the config before rolling back to such an image.**

## API

Any signed in user may ask which qualities are offered:

```
GET /api/falconview/transcode
{"enabled": true, "live": true, "qualities": [{"id": "480p", "height": 480, "bitrate": 400}]}
```

A user with access to a camera can play its recordings with an HLS playlist:

```
GET /api/falconview/transcode/<camera>/<quality>/start/<start>/end/<end>/index.m3u8
```

The playlist has the same timeline as `/api/vod/<camera>/start/<start>/end/<end>/index.m3u8`, so a player can switch between the original and any quality and stay at the same moment. A playlist covers at most 25 hours. Segments are MPEG-TS with H.264 video. AAC audio is copied and other audio is converted to AAC.

A segment request answers `503` with `Retry-After` when no transcode slot becomes free within about 15 seconds.

## Live view

A user with access to a camera asks for the stream that shows it at a quality:

```
POST /api/falconview/transcode/<camera>/live
{"quality": "480p"}

{"stream": "fv_transcode_480p_<camera>"}
```

The stream is played like any other go2rtc stream, through `/live/mse/api/ws?src=`, `/live/webrtc/api/ws?src=` or `/api/go2rtc/webrtc?src=`. A player calls the endpoint before every connection and reconnection: the call is cheap when the stream already exists, and it registers the stream again after a restart of go2rtc.

The source is the first stream of the camera's `live.streams` that exists in go2rtc, so a camera without a go2rtc stream cannot be transcoded. Names of cameras and source streams that contain whitespace, quotes or the characters ``# $ ` ? & / \ : % { }`` are refused.

All viewers of a camera at the same quality share one ffmpeg process. It runs only while somebody watches. A stream that nobody watches is removed from go2rtc after about a minute. When the settings of a quality change, a stream that is being watched keeps the old settings until its viewers leave.

| Status | Meaning |
| ------ | ------- |
| `404`  | View transcoding is disabled, the camera or quality does not exist, or the camera has no stream that can be transcoded |
| `409`  | A stream with the same name is defined in the `go2rtc` section of the config, which is left untouched |
| `502`  | go2rtc cannot be reached or refused the change |
| `503`  | `max_live_streams` different streams are being watched, or were just asked for. Try again after `Retry-After` seconds |

Stream names that start with `fv_transcode_` are reserved: do not use them for other streams, as unwatched ones are removed. They are listed by `/api/go2rtc/streams` while they exist, and only for users with access to their camera.

### Size and quality of live streams

The height is the one of the quality and the width follows the aspect ratio of the camera's `detect` size. Set `detect.width` and `detect.height` to the aspect ratio of the live stream, otherwise the picture is stretched. The size of the source stream is not known in advance, so a source that is smaller than a quality is scaled up. Video is encoded with the `ffmpeg:` source templates of go2rtc, at no more than 30 frames per second. Audio is converted to AAC and Opus at 32 kbps, on top of the bitrate of the quality.

The hardware used is the one in the table below. It is chosen by the camera's `ffmpeg.hwaccel_args`, not by the input arguments.

## Hardware acceleration

The camera's `ffmpeg.hwaccel_args` preset decides how its video is transcoded:

| Preset                                        | Decode, scale and encode |
| --------------------------------------------- | ------------------------ |
| `preset-rkmpp`, `preset-rk-h264`, `-h265`     | Rockchip hardware        |
| `preset-vaapi`                                | VAAPI (not tested)       |
| `preset-nvidia`, `preset-nvidia-h264`, `-h265`| NVIDIA (not tested)      |
| Anything else, including custom arguments     | CPU                      |

Intel QSV, AMD AMF, Vulkan, Jetson and Raspberry Pi presets are transcoded on the CPU, which can be too slow for high resolution cameras. When the hardware of a preset fails, the request fails. Frigate does not fall back to encoding on the CPU. On Rockchip, a damaged recording that the hardware cannot decode is decoded on the CPU and still encoded by the hardware.

For recordings, with hardware encoders a keyframe is placed every 50 frames, so the spacing depends on the frame rate of the camera. Each segment always starts with a keyframe.

## Cache

Transcoded segments are cached in `/media/frigate/clips/transcode_cache` and the least recently used ones are removed when the cache is larger than `cache_size_mb`. The directory is never served directly, and a segment is only served while its recording still exists. It can be deleted at any time.

If the disk with the clips cannot be written, only view transcoding fails.
