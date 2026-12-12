/**
 * Kernel copy, taken over from the classic web UI.
 * @upstream web/src/components/player/PreviewPlayer.tsx@6d19ca21fae234e3e564707b24dd5158e3c99716
 *
 * Only the abstract controller contract is taken over; the preview players
 * themselves arrive with the F2 playback view.
 */
export abstract class PreviewController {
  public camera = "";

  constructor(camera: string) {
    this.camera = camera;
  }

  abstract scrubToTimestamp(time: number): boolean;

  abstract finishedSeeking(): void;

  abstract setNewPreviewStartTime(time: number): void;
}
