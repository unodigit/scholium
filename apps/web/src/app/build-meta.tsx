import { Fragment, createElement } from "react";

/**
 * The build's identity, in every page's `<head>`.
 *
 * Two tags name the build a page was served from, so an operator can tell
 * which commit (and which build) prod, dev or a container is running from
 * View Source or `curl`, without server access:
 *
 *   <meta name="build-hash" content="<commit SHA>">
 *   <meta name="build-datetime" content="<ISO 8601, Australia/Sydney>">
 *
 * The values are fixed once per build by `next.config.js`: it resolves the
 * commit, stamps the build time, and passes both through `nextConfig.env`, so
 * Next inlines the same pair into every page of one build (D4). This component
 * only reads them; a value missing from the environment — a build whose config
 * did not run, a test — renders as "unknown" rather than leaving a page
 * without the tag (D2).
 *
 * The layout renders this directly and React hoists the `<meta>` elements into
 * `<head>`, which also keeps the tags independent of the Metadata API: Next
 * replaces a parent's `metadata.other` with a child's (paper pages set their
 * citation tags there), but tags rendered by the tree itself are neither
 * replaced nor duplicated by any page's metadata.
 *
 * `createElement` rather than JSX: `src/app` files are rendered by vitest as
 * well as Next, and the same approach as `not-found.tsx` avoids depending on
 * the JSX transform there.
 */
export default function BuildMeta() {
  return createElement(
    Fragment,
    null,
    createElement("meta", {
      name: "build-hash",
      content: process.env.SCHOLIUM_BUILD_HASH || "unknown",
    }),
    createElement("meta", {
      name: "build-datetime",
      content: process.env.SCHOLIUM_BUILD_DATETIME || "unknown",
    }),
  );
}
