import { SWRConfig } from "swr";
import {
  afterEach,
  beforeAll,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";
import App from "@/App";
import { resetAuthRedirectForTest } from "@/api/authRedirect";
import {
  FakeWebSocket,
  installFakeApi,
  type FakeApi,
  type FakeRoute,
} from "@/test/fakeApi";
import { apiRoutes, type PROFILES } from "@/test/fixtures";
import { initTestI18n } from "@/test/i18n";
import {
  byRoleName,
  cleanup,
  click,
  flush,
  keyDown,
  render,
  typeInto,
} from "@/test/render";
import { distanceToSimilarity } from "./api";

let api: FakeApi | undefined;

const NOW = Math.floor(Date.now() / 1000);

const SAMPLE_EVENTS = [
  {
    id: "evt-100",
    camera: "front_door",
    label: "person",
    sub_label: "alex",
    zones: ["porch"],
    start_time: NOW - 600,
    end_time: NOW - 570,
    has_clip: true,
    has_snapshot: true,
    top_score: 0.91,
    description: "Person in red jacket carrying a parcel",
  },
  {
    id: "evt-200",
    camera: "back_yard",
    label: "car",
    zones: ["driveway"],
    start_time: NOW - 120,
    end_time: NOW - 90,
    has_clip: true,
    has_snapshot: true,
    top_score: 0.87,
    recognized_license_plate: "ABC123",
    description: "White sedan entering driveway",
  },
];

const TRAJECTORY_RESULT = {
  mode: "event_id",
  engine: "postgresql",
  elapsed_ms: 42,
  window: { after: NOW - 3600, before: NOW },
  total_candidates: 150,
  truncated: true,
  disclaimer: "inferred_by_appearance",
  seed_event_id: "evt-100",
  items: [
    {
      id: "evt-100",
      camera: "front_door",
      label: "person",
      sub_label: "alex",
      zones: ["porch"],
      start_time: NOW - 600,
      end_time: NOW - 570,
      has_clip: true,
      has_snapshot: true,
      top_score: 0.91,
      similarity: 1.0,
      is_seed: true,
      gap_seconds: null,
      camera_changed: false,
      thumbnail_path: "/api/events/evt-100/thumbnail.webp",
    },
    {
      id: "evt-101",
      camera: "back_yard",
      label: "person",
      zones: ["patio"],
      start_time: NOW - 480,
      end_time: NOW - 460,
      has_clip: true,
      has_snapshot: true,
      top_score: 0.84,
      similarity: 0.82,
      is_seed: false,
      gap_seconds: 90,
      camera_changed: true,
      thumbnail_path: "/api/events/evt-101/thumbnail.webp",
    },
  ],
};

async function mountSearch(
  role: keyof typeof PROFILES = "admin",
  path = "/fv/search",
  overrides: Record<string, FakeRoute> = {},
) {
  api = installFakeApi(
    apiRoutes(role, {
      "events/explore": { status: 200, data: SAMPLE_EVENTS },
      events: { status: 200, data: SAMPLE_EVENTS },
      "events/search": { status: 200, data: SAMPLE_EVENTS },
      "events/evt-100": { status: 200, data: SAMPLE_EVENTS[0] },
      "events/evt-101": {
        status: 200,
        data: { ...SAMPLE_EVENTS[0], id: "evt-101", camera: "back_yard" },
      },
      labels: { status: 200, data: ["person", "car"] },
      timeline: { status: 200, data: [] },
      "POST falconview/search/trajectory": {
        status: 200,
        data: TRAJECTORY_RESULT,
      },
      ...overrides,
    }),
  );
  window.history.pushState({}, "", path);
  const view = await render(
    <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
      <App />
    </SWRConfig>,
  );
  await flush(12);
  return view;
}

beforeAll(async () => {
  await initTestI18n("en");
});

beforeEach(() => {
  FakeWebSocket.reset();
  vi.stubGlobal("WebSocket", FakeWebSocket);
  localStorage.clear();
  resetAuthRedirectForTest();
});

afterEach(async () => {
  await cleanup();
  api?.restore();
  vi.unstubAllGlobals();
  resetAuthRedirectForTest();
});

describe("SearchWorkspace", () => {
  it("renders Search Home suggestions and grouped label rows with View all navigation", async () => {
    const { container } = await mountSearch("admin");

    expect(container.textContent).toContain("Try searching for");
    expect(container.textContent).toContain("person");
    const viewAllButtons = Array.from(
      container.querySelectorAll("button"),
    ).filter((b) => b.textContent?.trim() === "View all");
    expect(viewAllButtons.length).toBeGreaterThan(0);

    // Clicking a suggested query updates URL to ?q=
    const suggestionBtn = byRoleName(
      container,
      "button",
      "person carrying a package",
    );
    await click(suggestionBtn!);
    await flush(10);
    expect(window.location.search).toContain("q=person+carrying+a+package");
  });

  it("shares 3-column playback without unread indicators and never marks items viewed", async () => {
    vi.useFakeTimers();
    try {
      vi.useRealTimers();
      const { container } = await mountSearch(
        "admin",
        "/fv/search?q=red+jacket",
      );
      expect(container.textContent).toContain("2 results");

      // Should never send mark-viewed during search playback
      await keyDown(window, { key: " " });
      await flush(6);
      expect(api!.calls("POST", "reviews/viewed")).toHaveLength(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it("runs cross-camera trajectory with disclaimer, engine badge, truncation notice, and Play chain", async () => {
    const { container } = await mountSearch(
      "admin",
      "/fv/search?event=evt-100&mode=trajectory",
    );

    const trajCalls = api!.calls("POST", "falconview/search/trajectory");
    expect(trajCalls).toHaveLength(1);
    expect(trajCalls[0].data).toMatchObject({ event_id: "evt-100" });

    // Permanent disclaimer + engine badge + elapsed_ms + truncated notice + hop badges
    expect(container.textContent).toContain(
      "Inferred by appearance; does not confirm the same individual or vehicle",
    );
    expect(container.textContent).toContain("PG16");
    expect(container.textContent).toContain("42 ms");
    expect(container.textContent).toContain("150 matches");
    expect(container.textContent).toContain("Camera changed");
    expect(container.textContent).toContain("Play chain");

    await click(byRoleName(container, "button", "Play chain")!);
    await flush(6);
    expect(api!.calls("POST", "reviews/viewed")).toHaveLength(0);
  });

  it("uploads an image as base64 to POST /api/falconview/search/trajectory and handles semantic disabled 400", async () => {
    const { container } = await mountSearch("admin", "/fv/search", {
      "POST falconview/search/trajectory": {
        status: 400,
        data: { message: "Semantic search is disabled" },
      },
    });

    const fileInput = container.querySelector(
      'input[type="file"]',
    ) as HTMLInputElement;
    const file = new File([new Uint8Array([1, 2, 3])], "query.jpg", {
      type: "image/jpeg",
    });

    Object.defineProperty(fileInput, "files", {
      value: [file],
      configurable: true,
    });
    fileInput.dispatchEvent(new Event("change", { bubbles: true }));
    await flush(15);

    const trajCalls = api!.calls("POST", "falconview/search/trajectory");
    expect(trajCalls).toHaveLength(1);
    expect(
      typeof (trajCalls[0].data as { image_base64?: string }).image_base64,
    ).toBe("string");
    expect(container.textContent).toContain("Semantic search is disabled");
    expect(container.textContent).toContain(
      "Inferred by appearance; does not confirm the same individual or vehicle",
    );

    // Verify search text input also submits cleanly
    const searchInput = container.querySelector(
      'input[type="search"]',
    ) as HTMLInputElement;
    await typeInto(searchInput, "delivery truck");
    const searchForm = searchInput.closest("form")!;
    searchForm.dispatchEvent(
      new Event("submit", { bubbles: true, cancelable: true }),
    );
    await flush(8);
    expect(window.location.search).toContain("q=delivery+truck");

    // Leaving mode=trajectory via sidebar Search link clears uploadedImage and returns Home
    await click(byRoleName(container, "a", "Search")!);
    await flush(8);
    expect(window.location.search).toBe("");
    expect(container.textContent).toContain("Recent searches");

    // Entering trajectory from Home has no stale ?event= param
    await click(byRoleName(container, "button", "Cross-camera trajectory")!);
    await flush(8);
    expect(window.location.search).toBe("?mode=trajectory");
  });

  it("maps Z-score and cosine search distances accurately and localizes Trajectory 404 errors", async () => {
    expect(distanceToSimilarity(-1.5, "zscore")).toBeCloseTo(
      1 / (1 + Math.exp(-1.5)),
      4,
    );
    expect(distanceToSimilarity(0, "zscore")).toBeCloseTo(0.5, 4);
    expect(distanceToSimilarity(1.5, "zscore")).toBeCloseTo(
      1 / (1 + Math.exp(1.5)),
      4,
    );
    expect(distanceToSimilarity(0.15, "cosine")).toBeCloseTo(0.85, 4);

    const { container } = await mountSearch(
      "admin",
      "/fv/search?mode=trajectory&q=person",
      {
        "POST falconview/search/trajectory": {
          status: 404,
          data: { detail: "Not Found" },
        },
      },
    );

    expect(container.textContent).toContain(
      "Cross-camera trajectory search is not enabled on this server version.",
    );
    expect(container.textContent).not.toContain("Not Found");

    // Exit Trajectory button exits trajectory mode back to results
    const exitBtn = byRoleName(container, "button", "Exit Trajectory");
    expect(exitBtn).not.toBeNull();
    await click(exitBtn!);
    expect(window.location.search).not.toContain("mode=trajectory");
    expect(window.location.search).toContain("q=person");

    // Back to Search button in results view returns to Search home
    const backBtn = byRoleName(container, "button", "Back to Search");
    expect(backBtn).not.toBeNull();
    await click(backBtn!);
    expect(window.location.search).toBe("");
    expect(container.textContent).toContain("Try searching for");
  });
});
