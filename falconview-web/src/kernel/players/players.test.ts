import Hls from "hls.js";
import { describe, expect, it } from "vitest";
import { detectBrowser } from "./browser";
import { buildHlsConfig, hlsRecoveryAction } from "./hlsConfig";
import { MSE_CODECS } from "./mseCodecs";

describe("browser detection", () => {
  it("detects desktop Safari but not Chrome", () => {
    const safari =
      "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15";
    const chrome =
      "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36";
    expect(detectBrowser(safari, 0)).toEqual({ isIOS: false, isSafari: true });
    expect(detectBrowser(chrome, 0)).toEqual({ isIOS: false, isSafari: false });
  });

  it("treats iPadOS desktop user agents with touch as iOS", () => {
    const ipad =
      "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15";
    expect(detectBrowser(ipad, 5).isIOS).toBe(true);
    const iphoneChrome =
      "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/130.0 Mobile/15E148 Safari/604.1";
    expect(detectBrowser(iphoneChrome, 5)).toEqual({
      isIOS: true,
      isSafari: false,
    });
  });
});

describe("hls.js policy", () => {
  it("keeps the upstream buffer limits", () => {
    expect(buildHlsConfig({ playlist: "x.m3u8", startPosition: 12 })).toEqual({
      maxBufferLength: 10,
      maxBufferSize: 20 * 1000 * 1000,
      startPosition: 12,
    });
  });

  it("retries each fatal class once before failing", () => {
    const fresh = { network: 0, media: 0 };
    const used = { network: 1, media: 1 };
    const net = { fatal: true, type: Hls.ErrorTypes.NETWORK_ERROR };
    const media = { fatal: true, type: Hls.ErrorTypes.MEDIA_ERROR };
    const other = { fatal: true, type: Hls.ErrorTypes.OTHER_ERROR };
    expect(hlsRecoveryAction({ ...net, fatal: false }, fresh)).toBeNull();
    expect(hlsRecoveryAction(net, fresh)).toBe("startLoad");
    expect(hlsRecoveryAction(net, used)).toBe("fail");
    expect(hlsRecoveryAction(media, fresh)).toBe("recoverMediaError");
    expect(hlsRecoveryAction(media, used)).toBe("fail");
    expect(hlsRecoveryAction(other, fresh)).toBe("fail");
  });
});

describe("MSE codecs", () => {
  it("offers the upstream codec list in order", () => {
    expect(MSE_CODECS[0]).toBe("avc1.640029");
    expect(MSE_CODECS).toContain("hvc1.1.6.L153.B0");
    expect(MSE_CODECS.at(-1)).toBe("opus");
  });
});
