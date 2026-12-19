// Bombadil specification for the hosted demo's static export (#129).
//
// Bombadil drives a real browser around `out/` at random (clicks, typing, scrolling, back/reload and viewport
// resizes) and checks every property below in each state it reaches. CI runs it on every PR through argus-ci's
// reusable bombadil.yml (.github/workflows/ci.yml, job `bombadil`); locally, from web/:
//
//   npx next build
//   npx bombadil browser test --headless --no-sandbox --time-limit 3m \
//     --output-path bombadil-output http://127.0.0.1:4173/ bombadil/spec.ts
//
// `npx next build`, not `npm run build`: Bombadil rewrites inline scripts to instrument them, so their hashes no
// longer match the export's hash CSP, the browser blocks them and React never hydrates. The CI job can use
// `npm run build` once argus-ci's bombadil.yml passes `instrument-javascript: files` through.
//
// A violation exits 2 and prints a `--reproduce` command; `npx bombadil browser inspect bombadil-output` steps
// through the trace. The demo is a recorded tape with no backend, so random clicks can't change anything but the view.
//
// Extractors run inside the page, so each one must be self-contained (no module-scope helpers) and return JSON.

import { always, eventually, now } from "@antithesishq/bombadil";
import { actions, extract, weighted } from "@antithesishq/bombadil/browser";
import { defaultActions } from "@antithesishq/bombadil/browser/defaults";

// Uncaught exceptions, unhandled rejections, console errors (which include CSP violation reports) and HTTP
// 4xx/5xx: a static export should produce none.
export {
  noConsoleErrors,
  noHttpErrorCodes,
  noUncaughtExceptions,
  noUnhandledPromiseRejections,
} from "@antithesishq/bombadil/browser/defaults/properties";

type Page = {
  path: string;
  search: string;
  onList: boolean;
  onRecord: boolean;
  filterGroups: number;
  groupsWithOneCurrent: number;
  shown: number;
  count: number | null;
  cardsMatchFilter: boolean;
  licence: string | null;
  quarantined: boolean;
  recordImages: number;
  noImageExplanation: boolean;
  position: { n: number; total: number } | null;
  navKeepsFilter: boolean;
};

const page = extract((state): Page => {
  const doc = state.document;
  const loc = state.window.location;
  const path = loc.pathname.endsWith("/") ? loc.pathname : `${loc.pathname}/`;
  const params = new URLSearchParams(loc.search);
  const status = params.get("status");
  const category = params.get("category");
  const subject = params.get("subject");

  const groups = Array.from(doc.querySelectorAll('[role="group"][aria-label^="Filter by "]'));
  const currentOf = (label: string) => {
    const group = groups.find((g) => g.getAttribute("aria-label") === label);
    if (!group) return [];
    return Array.from(group.querySelectorAll('[aria-current="page"]'));
  };
  const subjectOn = currentOf("Filter by subject");
  const verdictOn = currentOf("Filter by verdict");
  const categoryOn = currentOf("Filter by category");

  const cards = Array.from(doc.querySelectorAll("ul.grid > li"));
  const countText = Array.from(doc.querySelectorAll("p[aria-live='polite']"))
    .map((el) => (el.textContent ?? "").trim())
    .find((t) => /candidates/.test(t));
  let count: number | null = null;
  if (countText) {
    const all = /^All (\d+) candidates/.exec(countText);
    const some = /^(\d+) of \d+ candidates/.exec(countText);
    count = all ? Number(all[1]) : some ? Number(some[1]) : null;
  }

  const verdictLabel: Record<string, string> = {
    landed: "Landed",
    quarantined: "Quarantined",
    "not-jpeg-png": "Not JPEG/PNG",
    duplicate: "Duplicate",
    failed: "Failed",
    skipped: "Already recorded",
  };
  const subjectName = subjectOn[0] ? (subjectOn[0].textContent ?? "").replace(/\s+\d+\s*$/, "").trim() : "";
  const cardsMatchFilter = cards.every((card) => {
    const meta = (card.textContent ?? "").replace(/\s+/g, " ");
    if (status && verdictLabel[status] && !meta.includes(verdictLabel[status])) return false;
    if (category && !meta.includes(` · ${category}`)) return false;
    if (subject && subjectName && subjectName !== "Every subject" && !meta.includes(subjectName)) return false;
    return true;
  });

  const licenceDt = Array.from(doc.querySelectorAll("dt")).find((el) => (el.textContent ?? "").trim() === "Licence");
  const licence = licenceDt ? (licenceDt.nextElementSibling?.textContent ?? "").trim() : null;
  const verdict = (doc.querySelector("h1")?.parentElement?.textContent ?? "").replace(/\s+/g, " ");
  const quarantined = path.startsWith("/record/") && /\bQuarantined\b/.test(verdict);
  const recordImages = path.startsWith("/record/") ? doc.querySelectorAll("figure img").length : 0;
  const noImageExplanation = /did not download it and this site does not show it/.test(doc.body?.textContent ?? "");

  // The record nav: the <nav> holding "n of N" (Prev and Next), and the Back link beside it.
  const positionIn = (el: Element) => /^(\d+) of (\d+)$/.exec((el.textContent ?? "").trim());
  const posSpan = Array.from(doc.querySelectorAll("nav span")).find((el) => positionIn(el));
  const posMatch = posSpan ? positionIn(posSpan) : null;
  const position = posMatch ? { n: Number(posMatch[1]), total: Number(posMatch[2]) } : null;
  const stepNav = posSpan?.closest("nav") ?? null;

  const linkIn = (root: Element | null, label: RegExp) =>
    Array.from(root?.querySelectorAll("a") ?? []).find((a) => label.test((a.textContent ?? "").trim()));
  // A link that isn't there keeps nothing: only a cross-origin one is exempt.
  const keeps = (a: Element | undefined) => {
    const href = a?.getAttribute("href");
    if (!href) return false;
    try {
      const url = new URL(href, loc.href);
      if (url.origin !== loc.origin) return true;
      return url.search === loc.search;
    } catch {
      return false;
    }
  };
  // The header also has a "Candidates" link to `/records/` with no query; Back is the record nav's "← Candidates".
  const back = linkIn(stepNav?.parentElement ?? null, /^← Candidates( \(.*\))?$/);
  // A list of one record has no Prev or Next.
  const steps = position && position.total > 1 ? [linkIn(stepNav, /^← Prev$/), linkIn(stepNav, /^Next →$/)] : [];
  const navKeepsFilter = !path.startsWith("/record/") || (position !== null && [back, ...steps].every(keeps));

  return {
    path,
    search: loc.search,
    onList: path === "/records/",
    onRecord: path.startsWith("/record/"),
    filterGroups: groups.length,
    groupsWithOneCurrent: [subjectOn, verdictOn, categoryOn].filter((cur) => cur.length === 1).length,
    shown: cards.length,
    count,
    cardsMatchFilter,
    licence,
    quarantined,
    recordImages,
    noImageExplanation,
    position,
    navKeepsFilter,
  };
});

// Filter pills and the query string are applied in the browser after hydration. Give that a moment.
export const listFiltersHydrate = always(
  now(() => page.current.onList && page.current.filterGroups === 0).implies(
    eventually(() => !page.current.onList || page.current.filterGroups === 3).within(3, "seconds"),
  ),
);

// Each filter group has exactly one current pill.
export const eachFilterGroupHasOneCurrentPill = always(
  () => !page.current.onList || page.current.filterGroups === 0 || page.current.groupsWithOneCurrent === 3,
);

// The count text equals the number of record cards shown, and every card matches the active filter.
export const countMatchesTheCards = always(
  () => !page.current.onList || page.current.count === null || page.current.count === page.current.shown,
);
export const cardsMatchTheActiveFilter = always(() => !page.current.onList || page.current.cardsMatchFilter);

// A quarantined record page shows no image from the record and does show the explanation.
export const quarantinedRecordShowsNoImage = always(
  () => !page.current.quarantined || (page.current.recordImages === 0 && page.current.noImageExplanation),
);

// Every record page shows a non-empty licence.
export const recordPageShowsALicence = always(
  now(() => page.current.onRecord && page.current.licence === null).implies(
    eventually(() => !page.current.onRecord || (page.current.licence !== null && page.current.licence.length > 0)).within(
      3,
      "seconds",
    ),
  ),
);

// A record page has its Back, Prev and Next links and each keeps the current filter, and the position "i of n" has 1 ≤ i ≤ n.
// The static HTML prerenders those links unfiltered; the query is applied after hydration.
export const recordNavKeepsTheFilter = always(
  now(() => page.current.onRecord && !page.current.navKeepsFilter).implies(
    eventually(() => !page.current.onRecord || page.current.navKeepsFilter).within(3, "seconds"),
  ),
);
export const recordPositionIsInRange = always(() => {
  const pos = page.current.position;
  if (!page.current.onRecord || pos === null) return true;
  return pos.n >= 1 && pos.n <= pos.total && pos.total >= 1;
});

const resize = actions(() => [{ SetViewport: { width: [360, 1280], height: [640, 900] } }]);

export const quarryActions = weighted([
  [95, defaultActions],
  [5, resize],
]);
