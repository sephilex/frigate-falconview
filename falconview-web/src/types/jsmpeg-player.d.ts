/** Minimal typing for @cycjimmy/jsmpeg-player, which ships no types. */
declare module "@cycjimmy/jsmpeg-player" {
  export interface JSMpegPlayerInstance {
    destroy(): void;
    source?: { socket?: WebSocket };
  }

  export interface JSMpegVideoElementOptions {
    canvas?: HTMLCanvasElement | null;
  }

  export interface JSMpegPlayerOptions {
    protocols?: string[];
    audio?: boolean;
    disableGl?: boolean;
    disableWebAssembly?: boolean;
    videoBufferSize?: number;
    onVideoDecode?: () => void;
  }

  export class VideoElement {
    constructor(
      wrapper: HTMLElement,
      url: string,
      options?: JSMpegVideoElementOptions,
      overlayOptions?: JSMpegPlayerOptions,
    );
    player?: JSMpegPlayerInstance;
  }

  const JSMpeg: { VideoElement: typeof VideoElement };
  export default JSMpeg;
}
