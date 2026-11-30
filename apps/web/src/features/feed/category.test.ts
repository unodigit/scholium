import { describe, expect, it } from "vitest";

import { DEFAULT_CATEGORIES } from "../../components/nav/categories";
import { CATEGORIES as SUBMIT_CATEGORIES } from "../submit/details";
import { ONBOARDING_CATEGORY_CHOICES } from "../web-auth/onboarding";
import {
  CATEGORY_MAX_CHARS,
  categoryDescription,
  categoryEmptySentence,
  categoryFeedHref,
  categoryFeedPath,
  categoryFeedState,
  categoryLabel,
  categoryLede,
  categoryPageHref,
  normalizeCategory,
} from "./category";

describe("normalizeCategory", () => {
  it("trims a category and keeps the API's own spelling", () => {
    expect(normalizeCategory("  cs.AI  ")).toBe("cs.AI");
  });

  it("takes the first value of a repeated parameter", () => {
    expect(normalizeCategory(["cs.LG", "cs.AI"])).toBe("cs.LG");
  });

  it("accepts a category exactly at the API's limit", () => {
    const category = "x".repeat(CATEGORY_MAX_CHARS);
    expect(normalizeCategory(category)).toBe(category);
  });

  it("rejects a missing, blank or over-long category", () => {
    expect(normalizeCategory(undefined)).toBe("");
    expect(normalizeCategory(null)).toBe("");
    expect(normalizeCategory("   ")).toBe("");
    expect(normalizeCategory("x".repeat(CATEGORY_MAX_CHARS + 1))).toBe("");
  });
});

describe("category labels", () => {
  it("names a launch category and falls back to the id otherwise", () => {
    expect(categoryLabel("cs.AI")).toBe("Artificial Intelligence");
    expect(categoryLabel("astro-ph.HE")).toBeNull();
  });

  it("keeps the nav label for every launch category", () => {
    expect(categoryLabel("cs.AI")).toBe("Artificial Intelligence");
    expect(categoryLabel("cs.LG")).toBe("Machine Learning");
    expect(categoryLabel("cs.MA")).toBe("Multiagent Systems");
  });

  it("names a category the submit form offers with the submit form's name", () => {
    // These are offered in onboarding and on the submit form, so they must
    // resolve to a real category page even before a paper is filed there.
    expect(categoryLabel("cs.CL")).toBe("Computation and language");
    expect(categoryLabel("cs.CR")).toBe("Cryptography and security");
    expect(categoryLabel("stat.ML")).toBe("Machine learning");
  });

  it("returns null for a code neither taxonomy names", () => {
    expect(categoryLabel("astro-ph.HE")).toBeNull();
    expect(categoryLabel("xx.FAKE")).toBeNull();
  });

  it("names every category onboarding offers", () => {
    for (const id of ONBOARDING_CATEGORY_CHOICES) {
      expect(categoryLabel(id), id).not.toBeNull();
    }
  });

  it("names every category the submit form offers", () => {
    for (const entry of SUBMIT_CATEGORIES) {
      expect(categoryLabel(entry.id), entry.id).not.toBeNull();
    }
  });

  it("uses an explicit taxonomy exactly as given", () => {
    expect(categoryLabel("cs.CL", DEFAULT_CATEGORIES)).toBeNull();
    expect(
      categoryLabel("cs.CL", [{ id: "cs.CL", label: "Chosen label" }]),
    ).toBe("Chosen label");
  });

  it("writes the lede and the description from the taxonomy", () => {
    expect(categoryLede("cs.AI")).toContain("Artificial Intelligence");
    expect(categoryLede("cs.AI")).toContain("cs.AI");
    expect(categoryLede("astro-ph.HE")).toContain("astro-ph.HE");
    expect(categoryDescription("cs.LG")).toContain("Machine Learning");
    expect(categoryDescription("astro-ph.HE")).toContain("astro-ph.HE");
  });
});

describe("category URLs", () => {
  it("is the latest tab narrowed to the category, newest first", () => {
    expect(categoryFeedState("cs.AI")).toEqual({
      tab: "latest",
      category: "cs.AI",
      sort: "newest",
    });
  });

  it("points the page at /c/{category}", () => {
    expect(categoryPageHref("cs.AI")).toBe("/c/cs.AI");
  });

  it("points the Atom link at the API feed, percentage-encoded", () => {
    expect(categoryFeedPath("cs.AI")).toBe("/v1/feeds/cs.AI");
    expect(categoryFeedPath("a/b")).toBe("/v1/feeds/a%2Fb");
  });

  it("makes the Atom URL absolute against the API base", () => {
    expect(categoryFeedHref("cs.AI", "https://api.example.org/")).toBe(
      "https://api.example.org/v1/feeds/cs.AI",
    );
  });

  it("says one sentence when the category has no papers", () => {
    expect(categoryEmptySentence("cs.AI")).toBe("No papers are listed in cs.AI yet.");
  });
});
