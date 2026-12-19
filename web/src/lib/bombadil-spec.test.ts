// The record-nav part of the Bombadil spec's page extractor, run over the real RecordNav markup.
import { readFileSync } from "node:fs";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";
import { describe, expect, it, vi } from "vitest";

import { RecordNav } from "@/components/RecordNav";
import { navItems } from "@/lib/tape";

const query = vi.hoisted(() => ({ search: "" }));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: () => {} }),
  useSearchParams: () => new URLSearchParams(query.search),
}));

type Extractor = (state: unknown) => { navKeepsFilter: boolean };

// Bombadil's packages export types only (its runner supplies the code), so the spec is compiled here and run against
// stand-ins that do nothing but keep the page extractor.
function loadExtractor(): Extractor {
  const source = readFileSync(new URL("../../bombadil/spec.ts", import.meta.url), "utf8");
  const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } });
  let extractor: Extractor | undefined;
  const nothing = () => null;
  const bombadil = {
    always: nothing,
    eventually: () => ({ within: nothing }),
    now: () => ({ implies: nothing }),
    actions: nothing,
    weighted: nothing,
    extract: (fn: Extractor) => {
      extractor = fn;
      return { current: null };
    },
  };
  new Function("require", "exports", outputText)(() => bombadil, {});
  if (!extractor) throw new Error("the spec has not called extract()");
  return extractor;
}

/** Just the DOM the extractor's record-page lookups use, over React's well-formed static markup. Selectors are tag names. */
class El {
  children: (El | string)[] = [];
  constructor(
    readonly tag: string,
    readonly attrs: Record<string, string> = {},
    public parentElement: El | null = null,
  ) {}
  get textContent(): string {
    return this.children.map((c) => (typeof c === "string" ? c : c.textContent)).join("");
  }
  get nextElementSibling(): El | null {
    const siblings = this.parentElement?.children.filter((c) => c instanceof El) ?? [];
    return siblings[siblings.indexOf(this) + 1] ?? null;
  }
  getAttribute(name: string) {
    return this.attrs[name] ?? null;
  }
  setAttribute(name: string, value: string) {
    this.attrs[name] = value;
  }
  closest(tag: string): El | null {
    return this.tag === tag ? this : (this.parentElement?.closest(tag) ?? null);
  }
  querySelectorAll(selector: string): El[] {
    const [tag, ...ancestors] = selector.split(" ").reverse();
    return this.children.flatMap((c) => {
      if (!(c instanceof El)) return [];
      const hit = c.tag === tag && ancestors.every((a) => c.parentElement?.closest(a));
      return [...(hit ? [c] : []), ...c.querySelectorAll(selector)];
    });
  }
  querySelector(selector: string) {
    return this.querySelectorAll(selector)[0] ?? null;
  }
  remove() {
    this.parentElement!.children = this.parentElement!.children.filter((c) => c !== this);
  }
  append(html: string) {
    const open: El[] = [this];
    for (const [, close, tag, attrs, text] of html.matchAll(/<(\/?)([a-z0-9]+)([^>]*)>|([^<]+)/g)) {
      const at = open[open.length - 1];
      if (text) at.children.push(text.replaceAll("&amp;", "&"));
      else if (close) open.pop();
      else {
        const el: El = new El(tag, Object.fromEntries(Array.from(attrs.matchAll(/([\w-]+)="([^"]*)"/g), (m) => [m[1], m[2].replaceAll("&amp;", "&")])), at);
        at.children.push(el);
        if (!attrs.endsWith("/")) open.push(el);
      }
    }
  }
}

const extractor = loadExtractor();
const { id, category } = navItems()[0];
const search = `?category=${category}`;

/** navKeepsFilter for a filtered record page, after `change` has been applied to its DOM. */
function navKeepsFilter(change: (doc: El) => void = () => {}) {
  query.search = search;
  const nav = renderToStaticMarkup(createElement(RecordNav, { id }));
  const doc = new El("html");
  doc.append(`<header><nav><a href="/records/">Candidates</a></nav></header><main>${nav}</main>`);
  change(doc);
  const location = new URL(`http://127.0.0.1:4173/record/${id}/${search}`);
  return extractor({ document: doc, window: { location } }).navKeepsFilter;
}

const link = (doc: El, text: string) => doc.querySelectorAll("main a").find((a) => a.textContent.includes(text))!;

describe("Bombadil spec: record nav keeps the filter", () => {
  it("accepts the nav RecordNav renders", () => {
    expect(navKeepsFilter()).toBe(true);
  });

  it.each(["← Candidates", "← Prev", "Next →"])("rejects a page without its %s link", (text) => {
    expect(navKeepsFilter((doc) => link(doc, text).remove())).toBe(false);
  });

  it.each(["← Candidates", "← Prev", "Next →"])("rejects a %s link that drops the filter", (text) => {
    expect(navKeepsFilter((doc) => link(doc, text).setAttribute("href", "/records/"))).toBe(false);
  });

  it("ignores links outside the record nav whose text merely contains Prev or Next", () => {
    expect(navKeepsFilter((doc) => doc.querySelector("header nav")!.append('<a href="/">Previous</a><a href="/">Next steps</a>'))).toBe(true);
  });
});
