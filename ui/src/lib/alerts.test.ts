import { describe as group, expect, it } from "vitest";
import { describe, emptyRule, joinList, notificationText, splitList } from "./alerts";

group("alerts helpers", () => {
  it("splits and joins comma lists", () => {
    expect(splitList(" NHS, , housing ,Thames Water")).toEqual(["NHS", "housing", "Thames Water"]);
    expect(joinList(["a", "b"])).toBe("a, b");
    expect(joinList(undefined)).toBe("");
  });

  it("describes a rule in one line", () => {
    const r = { ...emptyRule(), triggers: ["dodge", "false_claim"] as const, people: ["Rachel Reeves"], keywords: ["water bills"], topics: ["Water"] };
    expect(describe({ ...r, triggers: [...r.triggers] })).toBe(
      "a question goes unanswered, a claim is found false or misleading · Rachel Reeves · on water bills");
    expect(describe({ ...emptyRule(), topics: ["Housing"] })).toBe("words are mentioned · on Housing");
  });

  it("keeps one notification per sitting", () => {
    const n = notificationText("PMQs", "3 alerts · 1 dodge", "Burnham did not answer");
    expect(n.title).toBe("Marx · PMQs");
    expect(n.body).toBe("3 alerts · 1 dodge\nBurnham did not answer");
  });
});
