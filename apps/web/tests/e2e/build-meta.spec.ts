/**
 * Build-identity journeys (`npm run test:e2e`).
 *
 * Every HTML page names the build it came from with two meta tags inside
 * `head` (docs/deploy.md section 4.8):
 *
 *   <meta name="build-hash" content="<commit SHA | unknown>">
 *   <meta name="build-datetime" content="<ISO 8601, Australia/Sydney>">
 *
 * These journeys read the server HTML itself — the `request` fixture fetches
 * the response without running JavaScript — because the tags have to be there
 * for a crawler and for a reader's View Source, not only after hydration. The
 * pages are the app's shapes of page: the prerendered homepage, the feed, an
 * entry screen, the 404 the root layout also wraps, and a paper page, whose
 * own `metadata.other` citation tags Next could otherwise displace a parent's.
 * Hydration is then checked on the paper page: React must reconcile the two
 * tags it hoists into `head` with the ones already in the server HTML, not add
 * a second pair.
 */

import { expect, test } from "@playwright/test";

import { META_AGENT, listedPaper, visit } from "./roles-fixtures";

/** D2: a commit SHA, or "unknown" when no source named one. */
const BUILD_HASH = /^([0-9a-f]{7,40}|unknown)$/;

/** D3: ISO 8601 with seconds and the UT offset in effect in Sydney (+10/+11). */
const BUILD_DATETIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+1[01]:00$/;

/** The document's `<head>` contents, as served. */
function headOf(html: string): string {
  const match = /<head\b[^>]*>([\s\S]*?)<\/head>/i.exec(html);
  if (match === null) throw new Error("the response has no <head>…</head>");
  return match[1];
}

/** The value of one attribute on a serialized tag, or null when it is absent. */
function attribute(tag: string, name: string): string | null {
  const match = new RegExp(`(?:^|\\s)${name}\\s*=\\s*["']([^"']*)["']`, "i").exec(tag);
  return match === null ? null : (match[1] ?? null);
}

/** Every `<meta>` in `head` whose `name` is exactly `name`. */
function metasInHead(head: string, name: string): string[] {
  return (head.match(/<meta\b[^>]*>/gi) ?? []).filter(
    (tag) => attribute(tag, "name") === name,
  );
}

/** The single `content` of the one `name` meta, asserted to be present once. */
function singleContent(head: string, name: string, where: string): string {
  const tags = metasInHead(head, name);
  expect(tags, `${where}: meta[name="${name}"] count`).toHaveLength(1);
  return attribute(tags[0] ?? "", "content") ?? "";
}

test.describe("the build identity in the server HTML", () => {
  test("every kind of page carries exactly one build pair in its head, all the same", async ({
    request,
  }) => {
    const paper = await listedPaper(request, META_AGENT.title);

    const pages = [
      { label: "the homepage", path: "/", status: 200 },
      { label: "the feed", path: "/papers", status: 200 },
      { label: "the sign-in page", path: "/signin", status: 200 },
      { label: "an unknown path", path: "/this-page-does-not-exist", status: 404 },
      { label: "a listed paper", path: `/p/${paper.shortId}`, status: 200 },
    ];

    const pairs: { hash: string; datetime: string }[] = [];
    const heads = new Map<string, string>();

    for (const page of pages) {
      const response = await request.get(page.path, {
        headers: { Accept: "text/html" },
      });
      expect(response.status(), `${page.path} status`).toBe(page.status);

      const head = headOf(await response.text());
      heads.set(page.path, head);

      const hash = singleContent(head, "build-hash", page.path);
      const datetime = singleContent(head, "build-datetime", page.path);
      expect(hash, `${page.path} build-hash content`).toMatch(BUILD_HASH);
      expect(datetime, `${page.path} build-datetime content`).toMatch(BUILD_DATETIME);

      pairs.push({ hash, datetime });
    }

    // D4: both values are fixed once per build, so every page reports one pair.
    expect(new Set(pairs.map((pair) => JSON.stringify(pair))).size).toBe(1);
  });

  test("a paper page keeps its own citation tags beside the build pair", async ({ request }) => {
    const paper = await listedPaper(request, META_AGENT.title);

    const response = await request.get(`/p/${paper.shortId}`, {
      headers: { Accept: "text/html" },
    });
    expect(response.status()).toBe(200);
    const head = headOf(await response.text());

    // The build pair is still there — this is the page whose metadata.other
    // would replace a parent's.
    expect(singleContent(head, "build-hash", "a listed paper")).toMatch(BUILD_HASH);
    expect(singleContent(head, "build-datetime", "a listed paper")).toMatch(BUILD_DATETIME);

    // …and the page's citation metadata is untouched.
    expect(singleContent(head, "citation_title", "a listed paper")).toBe(paper.title);
  });
});

test.describe("the build identity after hydration", () => {
  test("the hydrated paper page keeps exactly one of each tag in document.head", async ({
    page,
    request,
  }) => {
    const paper = await listedPaper(request, META_AGENT.title);

    await visit(page, `/p/${paper.shortId}`);

    // `visit` returns once the page is loaded and the network is quiet, by
    // which point the client bundle has hydrated. Give React's hoisted tags a
    // frame to reconcile with the server's before counting.
    await page.evaluate(() => new Promise(requestAnimationFrame));

    const head = await page.evaluate(() => ({
      hash: document.head.querySelectorAll('meta[name="build-hash"]').length,
      datetime: document.head.querySelectorAll('meta[name="build-datetime"]').length,
      hashContent:
        document.head.querySelector('meta[name="build-hash"]')?.getAttribute("content") ??
        null,
      datetimeContent:
        document.head.querySelector('meta[name="build-datetime"]')?.getAttribute("content") ??
        null,
    }));

    expect(head.hash).toBe(1);
    expect(head.datetime).toBe(1);
    expect(head.hashContent).toMatch(BUILD_HASH);
    expect(head.datetimeContent).toMatch(BUILD_DATETIME);
  });
});
