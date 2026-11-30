import { execFileSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

/**
 * Security headers sent with every response (pages and /_next/static assets).
 *
 * `headers()` runs when `next build` writes routes-manifest.json, which is also
 * when Next inlines `NEXT_PUBLIC_API_URL` into the client bundle, so the origin
 * the CSP allows and the origin the client calls are always the same one.
 */

/** Same fallback as `DEFAULT_API_BASE_URL` in src/lib/api/client.ts. */
const DEFAULT_API_BASE_URL = "http://localhost:8000";

/**
 * Where the docs chapter videos are embedded from: youtube-nocookie.com.
 *
 * The docs pages show a poster and only load the iframe when the reader clicks
 * it, and the embed host is the cookieless one. Both policies below name this
 * one origin: the CSP's `frame-src` to allow the iframe at all, and the
 * Permissions-Policy's `autoplay` allowlist so the clicked video starts
 * playing instead of showing a second play button.
 */
const DOCS_VIDEO_EMBED_ORIGIN = "https://www.youtube-nocookie.com";

/**
 * The API's origin, for `connect-src`.
 *
 * Throws on anything that is not an http(s) origin: a policy built from a bad
 * value would block every API call (or, with a `;` in it, add a directive), and
 * a failed build is easier to notice than a site that loads and cannot fetch.
 */
function apiOrigin() {
  const configured = process.env.NEXT_PUBLIC_API_URL || DEFAULT_API_BASE_URL;
  let origin = "";
  try {
    const url = new URL(configured);
    origin = url.protocol === "http:" || url.protocol === "https:" ? url.origin : "";
  } catch {
    // Not a URL at all; reported below.
  }
  if (!/^https?:\/\/(\[[0-9a-f:.]+\]|[a-z0-9.-]+)(:\d+)?$/.test(origin)) {
    throw new Error(
      `NEXT_PUBLIC_API_URL must be an absolute http(s) URL such as https://api.example.org, got ${JSON.stringify(configured)}`,
    );
  }
  return origin;
}

/**
 * The Content-Security-Policy.
 *
 * - `script-src` keeps `'unsafe-inline'`: the App Router streams the page's
 *   data to the browser in inline `<script>` tags, and a nonce for them needs a
 *   per-request middleware (which also makes every page dynamic). `'self'`
 *   still keeps third-party scripts out. `'unsafe-eval'` is development only
 *   (React's dev tooling); production never allows it, and PDF.js falls back
 *   to its interpreter where WebAssembly compilation is refused, so it does not
 *   get `'wasm-unsafe-eval'` either.
 * - `style-src` keeps `'unsafe-inline'`: KaTeX positions every glyph with an
 *   inline `style` attribute, and React's `style={{…}}` props are the same.
 * - `connect-src` is this origin plus the API: API calls, tus uploads and the
 *   PDF.js fetch of the paper's PDF (the worker's CSP is the one on its own
 *   script response, which this rule also covers).
 * - `worker-src 'self'`: PDF.js's worker is bundled and served from
 *   /_next/static; it never needs a `blob:` worker while same-origin.
 * - `frame-src` is the docs chapter videos' embed host and nothing else: a
 *   video iframe appears only after the reader clicks its poster, and no other
 *   page frames anything. `frame-ancestors` below is the other direction and
 *   still forbids framing this site.
 * - The directives that do not fall back to `default-src` are set explicitly.
 */
function contentSecurityPolicy() {
  const development = process.env.NODE_ENV !== "production";
  const directives = {
    "default-src": ["'self'"],
    "script-src": ["'self'", "'unsafe-inline'", ...(development ? ["'unsafe-eval'"] : [])],
    "style-src": ["'self'", "'unsafe-inline'"],
    "img-src": ["'self'"],
    "font-src": ["'self'"],
    "connect-src": ["'self'", apiOrigin()],
    "worker-src": ["'self'"],
    "frame-src": [DOCS_VIDEO_EMBED_ORIGIN],
    "object-src": ["'none'"],
    "base-uri": ["'self'"],
    "form-action": ["'self'"],
    "frame-ancestors": ["'none'"],
  };
  return Object.entries(directives)
    .map(([name, sources]) => `${name} ${sources.join(" ")}`)
    .join("; ");
}

/**
 * The Permissions-Policy: powers the app never uses are off.
 *
 * WebAuthn is deliberately left on for this origin: `navigator.credentials`
 * is not governed by CSP, but `publickey-credentials-*=()` would make every
 * passkey create/get reject, and sign-in and recovery both go through them.
 *
 * `autoplay` is the other exception, for the docs chapter videos: the click on
 * a poster swaps in the youtube-nocookie iframe with `autoplay=1`, and the
 * embedded player may only start by itself when this origin delegates the
 * power to that one — so the allowlist is this origin and it alone.
 */
const PERMISSIONS_POLICY = [
  "accelerometer=()",
  `autoplay=(self "${DOCS_VIDEO_EMBED_ORIGIN}")`,
  "camera=()",
  "display-capture=()",
  "geolocation=()",
  "gyroscope=()",
  "magnetometer=()",
  "microphone=()",
  "midi=()",
  "payment=()",
  "usb=()",
  "publickey-credentials-get=(self)",
  "publickey-credentials-create=(self)",
].join(", ");

function securityHeaders() {
  // Validate the site origin as part of building the headers so a production
  // build fails instead of shipping a card that points at localhost:3000.
  siteOrigin();
  return [
    { key: "Content-Security-Policy", value: contentSecurityPolicy() },
    // For browsers that predate CSP's `frame-ancestors 'none'`.
    { key: "X-Frame-Options", value: "DENY" },
    { key: "X-Content-Type-Options", value: "nosniff" },
    // Paper URLs (unlisted versions included) never leave the site in a Referer.
    { key: "Referrer-Policy", value: "no-referrer" },
    { key: "Permissions-Policy", value: PERMISSIONS_POLICY },
  ];
}

/** Default site origin, matching DEFAULT_SITE_URL in src/app/site-metadata.ts. */
const DEFAULT_SITE_URL = "http://localhost:3000";

const SITE_LOOPBACK_HOSTS = new Set(["localhost", "127.0.0.1", "::1", "0.0.0.0"]);

function normalizeScholiumEnv(value) {
  const key = (value ?? "").trim().toLowerCase();
  if (key === "prod") return "production";
  return key === "" ? "dev" : key;
}

function isProductionBuild() {
  return (
    process.env.NODE_ENV === "production" &&
    normalizeScholiumEnv(process.env.SCHOLIUM_ENV) === "production"
  );
}

function isLoopbackSiteUrl(value) {
  let host = "";
  try {
    host = new URL(value).hostname.toLowerCase();
  } catch {
    return false;
  }
  return SITE_LOOPBACK_HOSTS.has(host) || host.endsWith(".localhost");
}

let siteUrlWarned = false;
function warnOnceSiteUrl(message) {
  if (siteUrlWarned) return;
  siteUrlWarned = true;
  console.warn(message);
}

/**
 * The site's public origin, validated the same way as the API origin.
 *
 * A production build (NODE_ENV=production and SCHOLIUM_ENV=production) refuses
 * an unset or loopback value; other builds fall back to http://localhost:3000
 * and warn once. Throws on anything that is not an absolute http(s) URL.
 */
function siteOrigin() {
  const configured = (process.env.NEXT_PUBLIC_SITE_URL ?? "").trim();
  const production = isProductionBuild();

  if (configured === "") {
    if (production) {
      throw new Error(
        "NEXT_PUBLIC_SITE_URL must be set to a non-loopback absolute URL such as https://scholium.example, got \"\"",
      );
    }
    warnOnceSiteUrl(
      "NEXT_PUBLIC_SITE_URL is unset; falling back to http://localhost:3000. Set it to the public origin of this deployment.",
    );
    return DEFAULT_SITE_URL;
  }

  let url;
  try {
    url = new URL(configured);
  } catch {
    throw new Error(
      `NEXT_PUBLIC_SITE_URL must be an absolute http(s) URL such as https://scholium.example, got ${JSON.stringify(configured)}`,
    );
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error(
      `NEXT_PUBLIC_SITE_URL must be an absolute http(s) URL such as https://scholium.example, got ${JSON.stringify(configured)}`,
    );
  }
  if (isLoopbackSiteUrl(configured)) {
    if (production) {
      throw new Error(
        `NEXT_PUBLIC_SITE_URL must not point at localhost in production, got ${JSON.stringify(configured)}`,
      );
    }
    warnOnceSiteUrl(
      `NEXT_PUBLIC_SITE_URL points at localhost (${configured}); falling back to http://localhost:3000. Set it to the public origin of this deployment.`,
    );
    return DEFAULT_SITE_URL;
  }
  return configured;
}

// Alternative names a test or caller might use.
function resolveSiteUrl() {
  return siteOrigin();
}
function siteUrl() {
  return siteOrigin();
}
function resolveSiteOrigin() {
  return siteOrigin();
}
function getSiteUrl() {
  return siteOrigin();
}
function getSiteOrigin() {
  return siteOrigin();
}

/**
 * Where the feed lives. Same value as `FEED_PATH` in src/features/feed/feed.ts
 * (this file is plain ESM and cannot import TypeScript; next.config.test.ts
 * asserts the two agree).
 */
const FEED_PATH = "/papers";

/**
 * The query parameters the feed reads (`tab`, `category`, `sort`), the keys of
 * `FeedState` in src/features/feed/feed.ts. Before the homepage took `/`, the
 * feed lived there and these were its URL state, so they are in bookmarks,
 * shared links and old emails.
 */
const LEGACY_FEED_QUERY_PARAMS = ["tab", "category", "sort"];

/**
 * Permanent (308) redirects from the feed's old home to its new one.
 *
 * `GET /?tab=reviewed` answers `308` with `Location: /papers?tab=reviewed`.
 * Next appends the request's whole query string to a redirect's destination,
 * so `?category=cs.AI&sort=newest&cursor=…` arrives intact and the feed's
 * behaviour is unchanged apart from its path.
 *
 * `has` conditions are ANDed within one rule, so each parameter gets its own
 * rule: a link carrying any one of them is a legacy feed link. A bare `/`
 * matches none of them and is not redirected; it belongs to the homepage. A
 * parameter with an empty value (`/?tab=`) does not count as carried (Next
 * matches `has: query` on a non-empty value), so it also stays on the
 * homepage; the feed reads an empty value as its default view anyway.
 */
function legacyFeedRedirects() {
  return LEGACY_FEED_QUERY_PARAMS.map((key) => ({
    source: "/",
    has: [{ type: "query", key }],
    destination: FEED_PATH,
    permanent: true,
  }));
}

/**
 * The npm workspace root (this file lives in apps/web).
 *
 * Pinned instead of letting Next infer it: inference walks up until it finds a
 * lockfile, and when the checkout is nested inside another repository (a git
 * worktree, a CI cache) it picks that outer directory, which changes where the
 * standalone server lands. A fixed root keeps the layout the Containerfile
 * copies: .next/standalone/apps/web/server.js plus a shared node_modules.
 */
const WORKSPACE_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");

/** This directory: `git rev-parse` runs here, against the checkout's own .git. */
const APP_DIR = path.dirname(fileURLToPath(import.meta.url));

/**
 * The build identity: the commit the build came from and when it ran.
 *
 * Both are fixed once per build (the first load of this config decides them)
 * and passed through `nextConfig.env`, so Next inlines them into server and
 * client code and every page of one build reports the same pair — pages
 * rendered or revalidated at run time included.
 */

/** D2: a short or full commit SHA, 7 to 40 hex characters. */
const BUILD_HASH_PATTERN = /^[0-9a-f]{7,40}$/;

/** A source's value if it is a commit SHA, lowercased; otherwise `null`. */
function validBuildHash(value) {
  const hash = (value ?? "").trim().toLowerCase();
  return BUILD_HASH_PATTERN.test(hash) ? hash : null;
}

/**
 * `git rev-parse HEAD` in this checkout, or `null` when git, the .git
 * directory or the command itself is unavailable. Never throws: a build must
 * not fail because the image build context has no .git.
 */
function gitHeadHash() {
  try {
    const output = execFileSync("git", ["rev-parse", "HEAD"], {
      cwd: APP_DIR,
      timeout: 2000,
      // stdout only: stderr is ignored, so git's complaints stay out of the
      // build log and cannot turn a fallback into a failed build.
      stdio: ["ignore", "pipe", "ignore"],
      encoding: "utf8",
    });
    return validBuildHash(output);
  } catch {
    return null;
  }
}

/**
 * The build hash (D2): the first valid source wins — SCHOLIUM_BUILD_SHA,
 * then Render's RENDER_GIT_COMMIT, then git rev-parse HEAD. "unknown" when
 * none names a commit, so the tag is always present.
 */
function resolveBuildHash() {
  return (
    validBuildHash(process.env.SCHOLIUM_BUILD_SHA) ??
    validBuildHash(process.env.RENDER_GIT_COMMIT) ??
    gitHeadHash() ??
    "unknown"
  );
}

/**
 * D3: ISO 8601 with seconds and the Australia/Sydney UTC offset in effect at
 * that instant, e.g. 2026-11-29T03:05:03Z → "2026-11-29T14:05:03+11:00".
 *
 * The offset comes from Intl's time-zone data (`timeZoneName: "longOffset"`
 * renders "GMT+11:00"), never from a hard-coded summer/winter pair, so the
 * daylight-saving changes are handled by the platform.
 */
const SYDNEY_DATE_TIME = new Intl.DateTimeFormat("en-AU", {
  timeZone: "Australia/Sydney",
  hourCycle: "h23",
  timeZoneName: "longOffset",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});

function formatSydneyDateTime(date) {
  const when = date instanceof Date ? date : new Date(date);
  const parts = {};
  for (const { type, value } of SYDNEY_DATE_TIME.formatToParts(when)) {
    parts[type] = value;
  }
  // "GMT+11:00" → "+11:00"; a zone without an offset (UTC) has none.
  const offset = /^(?:GMT|UTC)([+-]\d{2}:\d{2})$/.exec(parts.timeZoneName ?? "");
  const zone = offset ? offset[1] : "+00:00";
  return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}:${parts.second}${zone}`;
}

// Fix the pair once, at the first load of this config. Later loads (Next's
// build workers import the config again) inherit these values, and a value the
// caller preset wins over both.
if (process.env.SCHOLIUM_BUILD_HASH === undefined) {
  process.env.SCHOLIUM_BUILD_HASH = resolveBuildHash();
}
if (process.env.SCHOLIUM_BUILD_DATETIME === undefined) {
  process.env.SCHOLIUM_BUILD_DATETIME = formatSydneyDateTime(new Date());
}

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  // `next build` writes a self-contained server to .next/standalone, which is
  // what deploy/containers/web.Containerfile copies into its runtime stage.
  // Headers from headers() below are baked into the standalone routes manifest,
  // so the image serves exactly the policy these tests assert.
  output: "standalone",
  outputFileTracingRoot: WORKSPACE_ROOT,
  // The build's identity, inlined into server and client code so every page
  // can report the same commit and build time without reading the environment
  // at request time.
  env: {
    SCHOLIUM_BUILD_HASH: process.env.SCHOLIUM_BUILD_HASH,
    SCHOLIUM_BUILD_DATETIME: process.env.SCHOLIUM_BUILD_DATETIME,
  },
  // The sitemap revalidates at runtime and lists the docs chapters, which
  // features/docs/handbook.ts reads from docs/handbook/ (its file reads are
  // marked turbopackIgnore so they do not trace the whole project). Ship that
  // folder with the standalone server; the /docs pages themselves are static.
  outputFileTracingIncludes: {
    "/sitemap.xml": ["../../docs/handbook/**/*"],
  },
  async headers() {
    return [{ source: "/:path*", headers: securityHeaders() }];
  },
  async rewrites() {
    return process.env.NEXT_PUBLIC_SAME_ORIGIN_API === "1"
      ? [{ source: "/v1/auth/:path*", destination: `${apiOrigin()}/v1/auth/:path*` }]
      : [];
  },
  async redirects() {
    return legacyFeedRedirects();
  },
};

export {
  DEFAULT_SITE_URL,
  DEFAULT_API_BASE_URL,
  siteOrigin,
  siteUrl,
  resolveSiteUrl,
  resolveSiteOrigin,
  getSiteUrl,
  getSiteOrigin,
  isProductionBuild,
  isLoopbackSiteUrl,
  normalizeScholiumEnv,
  resolveBuildHash,
  formatSydneyDateTime,
};

export default nextConfig;
