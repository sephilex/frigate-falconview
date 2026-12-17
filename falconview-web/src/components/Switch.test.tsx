import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, click, render } from "@/test/render";
import { Switch } from "./Switch";

afterEach(async () => {
  await cleanup();
});

describe("Switch", () => {
  it("renders role=switch with accessible name via aria-labelledby and toggles on click", async () => {
    const onChange = vi.fn();
    const { container } = await render(
      <Switch checked={false} onChange={onChange} label="Motion alerts" />,
    );

    const btn = container.querySelector<HTMLButtonElement>('[role="switch"]')!;
    expect(btn).not.toBeNull();
    expect(btn.getAttribute("aria-checked")).toBe("false");

    const labelId = btn.getAttribute("aria-labelledby");
    expect(labelId).toBeTruthy();
    const labelEl = document.getElementById(labelId!);
    expect(labelEl?.textContent).toBe("Motion alerts");
    expect(btn.contains(labelEl)).toBe(false);

    await click(btn);
    expect(onChange).toHaveBeenCalledTimes(1);
  });

  it("supports aria-label when no visible label is provided", async () => {
    const onChange = vi.fn();
    const { container } = await render(
      <Switch checked={true} onChange={onChange} ariaLabel="Enable audio" />,
    );

    const btn = container.querySelector<HTMLButtonElement>('[role="switch"]')!;
    expect(btn.getAttribute("aria-checked")).toBe("true");
    expect(btn.getAttribute("aria-labelledby")).toBeNull();
    expect(btn.getAttribute("aria-label")).toBe("Enable audio");
  });

  it("sets aria-disabled=true and blocks onChange when disabled", async () => {
    const onChange = vi.fn();
    const { container } = await render(
      <Switch
        checked={false}
        onChange={onChange}
        label="Disabled switch"
        disabled
      />,
    );

    const btn = container.querySelector<HTMLButtonElement>('[role="switch"]')!;
    expect(btn.getAttribute("aria-disabled")).toBe("true");
    expect(btn.disabled).toBe(false);

    await click(btn);
    expect(onChange).not.toHaveBeenCalled();
  });
});
