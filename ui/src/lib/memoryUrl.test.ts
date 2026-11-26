import { describe, expect, it } from "vitest";
import { momentHref, pct, profileHref, searchQuery } from "./memoryUrl";

describe("memory links", () => {
  it("opens a sitting at a whole second, never before the start", () => {
    expect(momentHref("2026-11-18-pmqs", 444.9)).toBe("/?session=2026-11-18-pmqs&t=444");
    expect(momentHref("2026-11-18-pmqs", -3)).toBe("/?session=2026-11-18-pmqs&t=0");
    expect(momentHref("a b&c", null)).toBe("/?session=a%20b%26c");
  });
  it("links a profile back to the sitting it came from", () => {
    expect(profileHref("andyburnham", "2026-11-18-pmqs")).toBe("/?profile=andyburnham&from=2026-11-18-pmqs");
    expect(profileHref("andyburnham")).toBe("/?profile=andyburnham");
  });
  it("sends only the filters that are set", () => {
    expect(searchQuery({ q: "welfare bill", speaker: "", evasion: true, commitment: false, verdict: "contradicted,misleading", offset: 0 }))
      .toBe("q=welfare+bill&evasion=1&verdict=contradicted%2Cmisleading&offset=0");
    expect(searchQuery({ q: "x" }, false)).toBe("q=x&semantic=0");
  });
  it("rounds rates and shows a dash for none", () => {
    expect(pct(0.6667)).toBe("67%");
    expect(pct(null)).toBe("–");
  });
});

describe("moment times", async () => {
  const { at } = await import("./memoryUrl");
  it("shows minutes, and hours only when needed", () => {
    expect(at(65.9)).toBe("1:05");
    expect(at(3725)).toBe("1:02:05");
  });
});
