import { describe, expect, it, vi } from "vitest";
import { exportCsv } from "../export";
import { fmtCompact, fmtDuration, fmtUsd, pctChange, pluralize } from "../format";

describe("format helpers", () => {
  it("formats USD with sub-cent precision when needed", () => {
    expect(fmtUsd(0)).toBe("$0.00");
    expect(fmtUsd(12.345)).toBe("$12.35");
    expect(fmtUsd(0.0042)).toBe("$0.0042");
  });

  it("formats compact numbers and durations", () => {
    expect(fmtCompact(1_250_000)).toMatch(/1\.3M|1\.2M/);
    expect(fmtDuration(45_000)).toBe("45s");
    expect(fmtDuration(125_000)).toBe("2m 5s");
    expect(fmtDuration(3_720_000)).toBe("1h 2m");
    expect(fmtDuration(-1)).toBe("—");
  });

  it("computes percentage changes and pluralizes", () => {
    expect(pctChange(120, 100)).toBeCloseTo(0.2);
    expect(pctChange(10, 0)).toBeNull();
    expect(pluralize(1, "task")).toBe("1 task");
    expect(pluralize(3, "task")).toBe("3 tasks");
  });
});

describe("exportCsv", () => {
  it("neutralizes spreadsheet formula triggers and quotes commas", async () => {
    let capturedBlob: Blob | null = null;
    const createUrl = vi.fn((b: Blob) => {
      capturedBlob = b;
      return "blob:test";
    });
    const revokeUrl = vi.fn();
    vi.stubGlobal("URL", { createObjectURL: createUrl, revokeObjectURL: revokeUrl });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    exportCsv(
      "test",
      [{ name: "=SUM(A1:A2)", note: "hello, world" }],
      [
        { header: "name", value: (r) => r.name },
        { header: "note", value: (r) => r.note },
      ]
    );

    expect(capturedBlob).not.toBeNull();
    const text = await capturedBlob!.text();
    expect(text).toBe('name,note\r\n\'=SUM(A1:A2),"hello, world"');
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });
});
