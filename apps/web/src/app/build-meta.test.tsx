// @vitest-environment jsdom
import { cleanup, render } from "@testing-library/react";
import { createElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import BuildMeta from "./build-meta";

/**
 * The two build-identity tags every page carries (docs/deploy.md section 4.8).
 *
 * React 19 hoists `<meta>` elements rendered anywhere in the tree into
 * `document.head`, so the component is rendered and the head is inspected
 * there — the same place a reader's View Source or `document.head` finds them.
 * `next.config.js` is what resolves the values; this component only reads the
 * environment its `env` block inlines.
 */

const HASH = "3a0949751e7016788d409fd06509a2e47c03369d";
const DATETIME = "2026-11-29T14:05:03+11:00";

/** Every `<meta>` currently in the document's head. */
function headMetas(): Element[] {
  return Array.from(document.head.querySelectorAll("meta"));
}

beforeEach(() => {
  // A clean head per test: the assertions are about "exactly" these tags.
  for (const meta of headMetas()) meta.remove();
});

afterEach(() => {
  cleanup();
  vi.unstubAllEnvs();
});

describe("BuildMeta", () => {
  it("renders exactly the build-hash and build-datetime tags from the environment", () => {
    vi.stubEnv("SCHOLIUM_BUILD_HASH", HASH);
    vi.stubEnv("SCHOLIUM_BUILD_DATETIME", DATETIME);

    render(createElement(BuildMeta));

    const metas = headMetas();
    expect(metas).toHaveLength(2);
    expect(metas.map((meta) => meta.getAttribute("name"))).toEqual([
      "build-hash",
      "build-datetime",
    ]);
    expect(metas[0]?.getAttribute("content")).toBe(HASH);
    expect(metas[1]?.getAttribute("content")).toBe(DATETIME);
  });

  it("falls back to unknown when the values are unset", () => {
    vi.stubEnv("SCHOLIUM_BUILD_HASH", undefined);
    vi.stubEnv("SCHOLIUM_BUILD_DATETIME", undefined);

    render(createElement(BuildMeta));

    const metas = headMetas();
    expect(metas).toHaveLength(2);
    expect(metas.map((meta) => meta.getAttribute("content"))).toEqual([
      "unknown",
      "unknown",
    ]);
  });

  it("renders each tag once", () => {
    vi.stubEnv("SCHOLIUM_BUILD_HASH", HASH);
    vi.stubEnv("SCHOLIUM_BUILD_DATETIME", DATETIME);

    const { rerender } = render(createElement(BuildMeta));
    rerender(createElement(BuildMeta));

    expect(document.head.querySelectorAll('meta[name="build-hash"]')).toHaveLength(1);
    expect(document.head.querySelectorAll('meta[name="build-datetime"]')).toHaveLength(1);
  });
});
