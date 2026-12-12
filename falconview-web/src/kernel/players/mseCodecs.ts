/**
 * Kernel copy, taken over from the classic web UI.
 * @upstream web/src/components/player/MsePlayer.tsx@6d19ca21fae234e3e564707b24dd5158e3c99716
 *
 * Codecs offered to go2rtc during MSE negotiation, in upstream order.
 */
export const MSE_CODECS: readonly string[] = [
  "avc1.640029", // H.264 high 4.1 (Chromecast 1st and 2nd Gen)
  "avc1.64002A", // H.264 high 4.2 (Chromecast 3rd Gen)
  "avc1.640033", // H.264 high 5.1 (Chromecast with Google TV)
  "hvc1.1.6.L153.B0", // H.265 main 5.1 (Chromecast Ultra)
  "mp4a.40.2", // AAC LC
  "mp4a.40.5", // AAC HE
  "flac", // FLAC (PCM compatible)
  "opus", // OPUS Chrome, Firefox
];
