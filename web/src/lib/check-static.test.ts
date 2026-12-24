// The post-build export check (scripts/check-static.mjs), run as `npm run build` runs it, against a tiny export.
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { crc32, deflateSync } from "node:zlib";
import { afterEach, describe, expect, it } from "vitest";

import { withCsp } from "../../scripts/csp.mjs";

const SCRIPT = fileURLToPath(new URL("../../scripts/check-static.mjs", import.meta.url));
/** `html` with the CSP <meta> the build gives it (scripts/csp.mjs), hashing the inline scripts it ships. */
const csp = (html: string) => withCsp(html);
const CANONICAL = (path: string) => `<link rel="canonical" href="https://quarry.dragonhound.dev${path}"/>`;
const dirs: string[] = [];

/** A passing export (one page, no records), plus `body` in the page's <body> and `head` in place of its canonical. */
function exportWith(body = "", head = CANONICAL("/")): string {
  const out = mkdtempSync(join(tmpdir(), "check-static-"));
  dirs.push(out);
  mkdirSync(join(out, "tape"));
  writeFileSync(join(out, "tape", "tape.json"), JSON.stringify({ records: [] }));
  writeFileSync(join(out, "_headers"), "/*\n  X-Frame-Options: DENY\n");
  writeFileSync(join(out, "index.html"), csp(`<!doctype html><html><head>${head}</head><body>${body}</body></html>`));
  return out;
}

function check(out: string, denylist = "") {
  const run = spawnSync(process.execPath, [SCRIPT, out], { encoding: "utf8", env: { ...process.env, OPSEC_DENYLIST: denylist } });
  return { ok: run.status === 0, stderr: run.stderr };
}

/** A PNG chunk: length, type, data, CRC. */
function pngChunk(type: string, data: Buffer): Buffer {
  const head = Buffer.alloc(8);
  head.writeUInt32BE(data.length, 0);
  head.write(type, 4, "latin1");
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(Buffer.concat([head.subarray(4), data])) >>> 0, 0);
  return Buffer.concat([head, data, crc]);
}
/** A 1x1 PNG, well formed from signature to IEND, with `extra` chunks before its pixels. */
function png(...extra: Buffer[]): Buffer {
  const ihdr = Buffer.from([0, 0, 0, 1, 0, 0, 0, 1, 8, 0, 0, 0, 0]);
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    pngChunk("IHDR", ihdr),
    ...extra,
    pngChunk("IDAT", deflateSync(Buffer.from([0, 0]))),
    pngChunk("IEND", Buffer.alloc(0)),
  ]);
}
/** A WebP whose RIFF chunks tile the file: a VP8L stub that reads like random pixels, then `extra` chunks. */
function webp(...extra: [string, Buffer][]): Buffer {
  const chunk = ([type, data]: [string, Buffer]) => {
    const head = Buffer.alloc(8);
    head.write(type, 0, "latin1");
    head.writeUInt32LE(data.length, 4);
    return Buffer.concat([head, data, Buffer.alloc(data.length % 2)]);
  };
  const body = Buffer.concat([Buffer.from("WEBP"), chunk(["VP8L", Buffer.from("~/x random-looking pixel bytes")]), ...extra.map(chunk)]);
  const riff = Buffer.alloc(8);
  riff.write("RIFF", 0, "latin1");
  riff.writeUInt32LE(body.length, 4);
  return Buffer.concat([riff, body]);
}

afterEach(() => {
  for (const dir of dirs.splice(0)) rmSync(dir, { recursive: true, force: true });
});

describe("check-static", () => {
  it("passes a clean export with local images and plain links out", () => {
    const html = '<img src="tape/thumbs/a.webp" srcset="tape/thumbs/a.webp 1x, tape/thumbs/a-2x.webp 2x"><a href="https://github.com/x">repo</a>';
    const r = check(exportWith(html));
    expect(r).toEqual({ ok: true, stderr: "" });
  });

  it("passes inline scripts that only mention another origin, or load from their own", () => {
    const html =
      '<script>self.__next_f.push([1,"{\\"href\\":\\"https://github.com/x\\"}"])</script>' +
      "<script>fetch('/tape/tape.json'); import('./m.js'); new Image().src = 'thumbs/a.webp';</script>" +
      "<script>if (x) location.href = 'https://github.com/smk762/argus-quarry'; l.href = '/_next/static/a.css'</script>" +
      "<style>a{background:image-set('a.png' 1x, url(b.png) 2x)}</style>" +
      '<script>if(self.trustedTypes)trustedTypes.createPolicy("default",{createScriptURL(s){const u=new URL(s,location.href);return u}})</script>' +
      '<img src="tape/thumbs/a&#46;webp" alt="&amp; more">';
    const r = check(exportWith(html));
    expect(r).toEqual({ ok: true, stderr: "" });
  });

  it("reports a malformed canonical and still reports every other problem", () => {
    const head = '<link rel="canonical" href="https://exa mple.com/"/>';
    const body = '<img src="https://upload.wikimedia.org/b.jpg">';
    const r = check(exportWith(body, head));
    expect(r.ok).toBe(false);
    expect(r.stderr).toContain("canonical");
    expect(r.stderr).toContain("upload.wikimedia.org");
    expect(r.stderr).not.toContain("TypeError");
  });

  it("reports an html symlink instead of crashing on it", () => {
    const out = exportWith();
    rmSync(join(out, "index.html"));
    symlinkSync("missing.html", join(out, "index.html"));
    symlinkSync("missing.html", join(out, "page.html"));
    const { ok, stderr } = check(out);
    expect(ok).toBe(false);
    expect(stderr).toContain("index.html is a symlink");
    expect(stderr).toContain("page.html is a symlink");
    expect(stderr).not.toContain("TypeError");
    expect(stderr).not.toContain("ENOENT");
  });

  it("refuses a symlink under tape/, whatever it points at", () => {
    const out = exportWith();
    const secret = join(out, "..", `${out.split("/").pop()}-secret.webp`);
    writeFileSync(secret, "not cleared");
    dirs.push(secret);
    symlinkSync(secret, join(out, "tape", "leak.webp"));
    const { ok, stderr } = check(out);
    expect(ok).toBe(false);
    expect(stderr).toContain("leak.webp is a symlink");
  });

  it.each([
    ["a later srcset candidate", '<img src="a.webp" srcset="a.webp 1x, https://upload.wikimedia.org/b.jpg 2x">'],
    ["a single-quoted src", "<img src='https://upload.wikimedia.org/b.jpg'>"],
    ["an unquoted src", "<img src=//upload.wikimedia.org/b.jpg>"],
    ["a video poster", '<video poster="https://upload.wikimedia.org/b.jpg"></video>'],
    ["an object data", '<object data="https://example.org/x.svg"></object>'],
    ["an inline style url()", '<div style="background:url(https://upload.wikimedia.org/b.jpg)"></div>'],
    ["a <style> block url()", "<style>body{background:url('//upload.wikimedia.org/b.jpg')}</style>"],
    // What the browser decodes before it loads: character references, tab/newline inside the URL, CSS escapes.
    ["a src behind a numeric character reference", '<img src="&#104;ttps://upload.wikimedia.org/b.jpg">'],
    ["a src behind a hex reference and &colon;", '<img src="&#x68;ttps&colon;//upload.wikimedia.org/b.jpg">'],
    ["a src split by a tab", '<img src="ht\ttps://upload.wikimedia.org/b.jpg">'],
    ["a src split by a newline", '<img src="https:/\n/upload.wikimedia.org/b.jpg">'],
    ["a src after a leading control character", '<img src="\u0001//upload.wikimedia.org/b.jpg">'],
    ["a srcset candidate behind a reference", '<img srcset="a.webp 1x, &#104;ttps://upload.wikimedia.org/b.jpg 2x">'],
    ["a style url() behind a reference", '<div style="background:url(&quot;https://upload.wikimedia.org/b.jpg&quot;)"></div>'],
    ["a <style> url() behind a CSS escape", "<style>body{background:url(\\68 ttps://upload.wikimedia.org/b.jpg)}</style>"],
    // Inline scripts, by what loads: fetch, dynamic and static import, Image().src, XHR, beacons, document.write.
    ["an inline fetch()", '<script>fetch("https://api.example.org/x")</script>'],
    ["an inline dynamic import()", "<script>import('//cdn.example.org/m.js')</script>"],
    ["an inline static import", '<script type="module">import { a } from "https://cdn.example.org/m.js";</script>'],
    ["an inline Image().src", "<script>new Image().src = `https://t.example.org/p.gif`</script>"],
    ["an inline XMLHttpRequest", '<script>const x = new XMLHttpRequest(); x.open("GET", "https://api.example.org/x")</script>'],
    ["an inline sendBeacon", "<script>navigator.sendBeacon('https://t.example.org/b')</script>"],
    ["an inline setAttribute src", "<script>el.setAttribute('src', 'https://cdn.example.org/x.js')</script>"],
    ["an inline document.write of a remote tag", "<script>document.write('<script src=\"https://cdn.example.org/x.js\"></scr' + 'ipt>')</script>"],
    ["an inline <link> href", "<script>const l = document.createElement('link'); l.rel = 'stylesheet'; l.href = 'https://cdn.example.org/x.css'</script>"],
    ["an inline new Audio()", '<script>new Audio("https://cdn.example.org/a.mp3").play()</script>'],
    ["a style image-set() string", '<div style="background-image:image-set(&quot;https://cdn.example.org/a.png&quot; 1x)"></div>'],
    ["a <style> -webkit-image-set() string", "<style>a{background:-webkit-image-set('a.png' 1x, '//cdn.example.org/b.png' 2x)}</style>"],
    ["a <style> cross-fade() string", "<style>a{background:cross-fade('a.png', 'https://cdn.example.org/b.png', 50%)}</style>"],
    ["a <style> src() string", '<style>a{background:src("https://cdn.example.org/b.png")}</style>'],
    ["an inline fetch behind a JS escape", '<script>fetch("\\x68ttps://api.example.org/x")</script>'],
    // A template literal built at runtime still names its origin in its fixed head.
    ["an inline fetch() of an interpolated template", "<script>fetch(`https://api.example.org/x/${id}`)</script>"],
    ["an inline Image().src of an interpolated template", "<script>new Image().src = `//t.example.org/${id}.gif`</script>"],
    // Not a load, but a form sends what a visitor types to the URL it names.
    ["a form action", '<form action="https://collect.example.org/f"><input name="q"></form>'],
    ["a button formaction", '<form><button formaction="//collect.example.org/f">go</button></form>'],
  ])("refuses %s from another origin", (_, html) => {
    const { ok, stderr } = check(exportWith(html));
    expect(ok).toBe(false);
    expect(stderr).toContain("loads from another origin");
  });

  it.each([
    ["a stylesheet url()", "_next/static/css/app.css", "body{background:url(https://upload.wikimedia.org/b.jpg)}"],
    ["a stylesheet string @import", "_next/static/css/app.css", '@import "https://fonts.example.org/f.css";'],
    ["a <style> block string @import", null, "<style>@import '//fonts.example.org/f.css';</style>"],
  ])("refuses %s from another origin", (_, path, text) => {
    const out = path ? exportWith() : exportWith(text);
    if (path) {
      mkdirSync(join(out, path, ".."), { recursive: true });
      writeFileSync(join(out, path), text);
    }
    const { ok, stderr } = check(out);
    expect(ok).toBe(false);
    expect(stderr).toContain("loads from another origin");
  });

  it.each([
    ["a JS chunk", "_next/static/chunks/main.js", 'const root="/home/alice/quarry";'],
    ["a stylesheet", "_next/static/css/app.css", "/* built on 192.168.1.20 */"],
    ["an RSC payload", "__next._full.txt", '0:{"by":"someone@example.org"}'],
    ["a data file", "data/extra.json", '{"dir":"/srv/quarry"}'],
  ])("refuses a private path or address in %s, not only in pages and the tape", (_, path, text) => {
    const out = exportWith();
    mkdirSync(join(out, path, ".."), { recursive: true });
    writeFileSync(join(out, path), text);
    const { ok, stderr } = check(out);
    expect(ok).toBe(false);
    expect(stderr).toContain(path);
  });

  it("passes a page in a subfolder that names its own URL, and a not-found page that names none", () => {
    const out = exportWith();
    mkdirSync(join(out, "records"));
    writeFileSync(join(out, "records", "index.html"), csp(`<html><head>${CANONICAL("/records/")}</head></html>`));
    writeFileSync(join(out, "404.html"), csp(`<html><head><meta name="robots" content="noindex"></head></html>`));
    expect(check(out)).toEqual({ ok: true, stderr: "" });
  });

  it.each([
    ["no canonical", "", "has 0 canonical links"],
    ["two canonicals", CANONICAL("/") + CANONICAL("/"), "has 2 canonical links"],
    ["another page's URL", CANONICAL("/records/"), "not its own absolute URL (/)"],
    ["a relative URL", '<link rel="canonical" href="/">', "not its own absolute URL"],
    ["a plain-http URL", '<link rel="canonical" href="http://quarry.dragonhound.dev/">', "not its own absolute URL"],
  ])("refuses a page with %s as its canonical", (_, head, message) => {
    const { ok, stderr } = check(exportWith("", head));
    expect(ok).toBe(false);
    expect(stderr).toContain(message);
  });

  it("still refuses a <link> that loads, whatever naming rel it also carries", () => {
    const { ok, stderr } = check(exportWith('<link rel="alternate stylesheet" href="https://cdn.example.org/x.css">'));
    expect(ok).toBe(false);
    expect(stderr).toContain("loads from another origin");
  });

  it("passes the CSP the build gives a page, whatever inline scripts it hashes", () => {
    expect(check(exportWith("<script>self.__next_f=[]</script>")).ok).toBe(true);
  });

  /** An export whose home page is exactly `html` (with the home canonical). */
  function exportOf(html: string): string {
    const out = exportWith();
    writeFileSync(join(out, "index.html"), html);
    return out;
  }
  const home = CANONICAL("/");

  it("refuses a CSP <meta> with any policy but the hash-based one", () => {
    for (const content of ["default-src *", "default-src 'self'", "default-src 'self'; script-src 'self' 'unsafe-inline'"]) {
      const out = exportOf(`<html><head><meta http-equiv="Content-Security-Policy" content="${content}">${home}</head><body></body></html>`);
      const { ok, stderr } = check(out);
      expect(ok, content).toBe(false);
      expect(stderr).toContain("has a CSP that is not its hash-based policy");
    }
  });

  it("refuses a policy with a directive loosened or added", () => {
    const good = csp(`<html><head>${home}</head><body></body></html>`);
    for (const [from, to] of [
      ["object-src 'none'", "object-src *"],
      ["form-action 'none'", "form-action https://elsewhere.example"],
      ["trusted-types default", "trusted-types default; frame-src *"],
    ]) {
      const { ok, stderr } = check(exportOf(good.replace(from, to)));
      expect(ok, to).toBe(false);
      expect(stderr).toContain("has a CSP that is not its hash-based policy");
    }
  });

  it("refuses an inline script the CSP doesn't hash", () => {
    const page = csp(`<html><head>${home}</head><body></body></html>`).replace("</body>", "<script>added()</script></body>");
    const { ok, stderr } = check(exportOf(page));
    expect(ok).toBe(false);
    expect(stderr).toContain("(script-src differ)");
  });

  it("only counts a real <meta> in <head>, not CSP text in a comment, a script or the body", () => {
    const meta = csp(`<html><head></head></html>`).match(/<meta http-equiv="Content-Security-Policy"[^>]*>/)![0];
    for (const page of [
      `<html><head><!-- ${meta} -->${home}</head><body></body></html>`,
      `<html><head><script>const tag = '${meta}';</script>${home}</head><body></body></html>`,
      `<html><head>${home}</head><body>${meta}</body></html>`,
    ]) {
      const { ok, stderr } = check(exportOf(page));
      expect(ok).toBe(false);
      expect(stderr).toContain("index.html has no CSP <meta>");
    }
  });

  it("refuses two CSP <meta>s", () => {
    const page = csp(`<html><head>${home}</head><body></body></html>`);
    const meta = page.match(/<meta http-equiv="Content-Security-Policy"[^>]*>/)![0];
    const { ok, stderr } = check(exportOf(page.replace("</head>", `${meta}</head>`)));
    expect(ok).toBe(false);
    expect(stderr).toContain("has 2 CSP <meta>s, not one");
  });

  it("checks an uppercase .HTML or a .htm page like any other", () => {
    for (const name of ["PAGE.HTML", "old.htm"]) {
      const out = exportWith();
      writeFileSync(join(out, name), '<html><head></head><body><img src="https://cdn.example.org/x.png"></body></html>');
      const { ok, stderr } = check(out);
      expect(ok).toBe(false);
      expect(stderr).toContain(`${name} has no CSP <meta>`);
      expect(stderr).toContain(`${name} loads from another origin`);
    }
  });

  it.each([
    ["a markdown file", "notes.md"],
    ["a CSV", "data/export.csv"],
    ["a YAML file", "config.yml"],
    ["an extensionless file", "LICENSE"],
  ])("refuses a private path in %s, not only in known text formats", (_, path) => {
    const out = exportWith();
    mkdirSync(join(out, path, ".."), { recursive: true });
    writeFileSync(join(out, path), "built from /home/alice/quarry\n");
    const { ok, stderr } = check(out);
    expect(ok).toBe(false);
    expect(stderr).toContain(`${path}:1: home directory path`);
  });

  it("refuses a meta refresh to another origin, and passes one to this site", () => {
    const remote = check(exportWith("", CANONICAL("/") + '<meta http-equiv="refresh" content="0; url=https://example.org/">'));
    expect(remote.ok).toBe(false);
    expect(remote.stderr).toContain("<meta refresh url=https://example.org/>");
    expect(check(exportWith("", CANONICAL("/") + '<meta http-equiv="Refresh" content="5;URL=/records/">'))).toEqual({ ok: true, stderr: "" });
  });

  it("passes a template literal whose head is this site's, and one with no head at all", () => {
    const html = "<script>fetch(`/tape/${id}.json`); fetch(`${base}/x`); const s = `cost: $5`; fetch(`thumbs/${id}.webp`)</script>";
    expect(check(exportWith(html))).toEqual({ ok: true, stderr: "" });
  });

  it("refuses a link-preview image on another origin, and passes one on the site's own", () => {
    const own = '<meta property="og:image" content="https://quarry.dragonhound.dev/og.png"><meta name="twitter:image" content="/og.png">';
    expect(check(exportWith("", CANONICAL("/") + own))).toEqual({ ok: true, stderr: "" });
    for (const meta of [
      '<meta property="og:image" content="https://upload.wikimedia.org/b.jpg">',
      '<meta property="og:image:secure_url" content="//upload.wikimedia.org/b.jpg">',
      '<meta name="twitter:image" content="https://upload.wikimedia.org/b.jpg">',
    ]) {
      const r = check(exportWith("", CANONICAL("/") + meta));
      expect(r.ok, meta).toBe(false);
      expect(r.stderr).toContain("content=");
      expect(r.stderr).toContain("upload.wikimedia.org/b.jpg");
    }
  });

  it("refuses a tape record id that is not a plain name, and builds no path from it", () => {
    const out = exportWith(); // out/index.html exists: `..` would resolve the record page check to it
    const licence = { raw: "Public domain", normalised: "PD" };
    const records = ["..", "../x", "a/b", ".hidden"].map((id) => ({ id, verdict: "excluded", licence }));
    writeFileSync(join(out, "tape", "tape.json"), JSON.stringify({ records }));
    const { ok, stderr } = check(out);
    expect(ok).toBe(false);
    for (const id of ["..", "../x", "a/b", ".hidden"]) expect(stderr).toContain(`tape record id ${JSON.stringify(id)} is not a plain name`);
  });

  it("reports a malformed tape record as a problem instead of crashing", () => {
    const out = exportWith();
    writeFileSync(join(out, "tape", "tape.json"), JSON.stringify({ records: [{ id: "abc", verdict: "landed" }, null] }));
    const { ok, stderr } = check(out);
    expect(ok).toBe(false);
    expect(stderr).toContain('tape record "abc" has no licence');
    expect(stderr).toContain("tape record null has no id, verdict, licence");
    expect(stderr).not.toContain("TypeError");
  });

  it("reports a record with a malformed image instead of crashing", () => {
    const out = exportWith();
    const licence = { raw: "CC0", normalised: "CC0" };
    const records = [true, {}, { src: null }].map((image, i) => ({ id: `r${i}`, verdict: "landed", licence, image }));
    writeFileSync(join(out, "tape", "tape.json"), JSON.stringify({ records }));
    const { ok, stderr } = check(out);
    expect(ok).toBe(false);
    for (const id of ["r0", "r1", "r2"]) expect(stderr).toContain(`${id}: malformed image`);
    expect(stderr).not.toContain("ERR_INVALID_ARG_TYPE");
  });

  it("refuses an iframe srcdoc that loads from another origin", () => {
    const r = check(exportWith(`<iframe srcdoc="<img src=&quot;https://evil.example/a.png&quot;>"></iframe>`));
    expect(r.ok).toBe(false);
    expect(r.stderr).toContain("<iframe srcdoc> <img src=https://evil.example/a.png>");
  });

  it("scans a file with an image extension whose bytes are text", () => {
    const out = exportWith();
    writeFileSync(join(out, "notes.png"), "left by /home/alice/build\n");
    writeFileSync(join(out, "real.png"), Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0, 0, 13]));
    const { ok, stderr } = check(out);
    expect(ok).toBe(false);
    expect(stderr).toContain("notes.png:1: home directory path");
    expect(stderr).not.toContain("real.png");
  });

  it("scans text with NUL bytes under an image name, and checks the denylist even in a real image", () => {
    const out = exportWith();
    writeFileSync(join(out, "padded.png"), Buffer.concat([Buffer.from([0, 0, 0]), Buffer.from("\n/home/alice/build\n")]));
    // The term sits in a pixel chunk, which only the denylist reads.
    writeFileSync(join(out, "real.png"), png(pngChunk("IDAT", Buffer.from(" made on gpu-box-7 "))));
    const { ok, stderr } = check(out, "gpu-box-7");
    expect(ok).toBe(false);
    expect(stderr).toContain("padded.png:2: home directory path"); // a NUL no longer exempts a file
    expect(stderr).toMatch(/real\.png:\d+: denylisted term/); // the denylist reads every file's raw bytes
    expect(stderr).not.toContain("gpu-box-7");
  });

  it("checks the denylist in compressed PNG text, standalone or inside an ICO, and reports a plain chunk's term once", () => {
    const out = exportWith();
    const keyed = (keyword: string, text: string) => Buffer.concat([Buffer.from(`${keyword}\0\0`), deflateSync(text)]);
    writeFileSync(join(out, "ztxt.png"), png(pngChunk("zTXt", keyed("Comment", "made on gpu-box-7"))));
    writeFileSync(join(out, "iccp.png"), png(pngChunk("iCCP", keyed("ICC", "profile from gpu-box-7"))));
    const itxt = Buffer.concat([Buffer.from("Comment\0\x01\0\0\0"), deflateSync("made on gpu-box-7")]);
    writeFileSync(join(out, "itxt.png"), png(pngChunk("iTXt", itxt)));
    const inner = png(pngChunk("zTXt", keyed("Comment", "made on gpu-box-7")));
    const dir = Buffer.alloc(22);
    dir.writeUInt16LE(1, 2);
    dir.writeUInt16LE(1, 4);
    dir.writeUInt32LE(inner.length, 6 + 8);
    dir.writeUInt32LE(22, 6 + 12);
    writeFileSync(join(out, "icon.ico"), Buffer.concat([dir, inner]));
    writeFileSync(join(out, "plain.png"), png(pngChunk("tEXt", Buffer.from("Comment\0made on gpu-box-7"))));
    const { ok, stderr } = check(out, "gpu-box-7");
    expect(ok).toBe(false);
    expect(stderr).toContain("ztxt.png (metadata): denylisted term");
    expect(stderr).toContain("itxt.png (metadata): denylisted term");
    expect(stderr).toContain("iccp.png (metadata): denylisted term");
    expect(stderr).toContain("icon.ico (metadata): denylisted term");
    expect(stderr.match(/plain\.png[^\n]*denylisted term/g)).toHaveLength(1);
    expect(stderr).not.toContain("gpu-box-7");
  });

  it("passes well-formed images whose pixel bytes look like paths, and scans their metadata chunks", () => {
    const clean = exportWith();
    writeFileSync(join(clean, "a.png"), png(pngChunk("IDAT", Buffer.from("~/x"))));
    writeFileSync(join(clean, "b.webp"), webp());
    expect(check(clean)).toEqual({ ok: true, stderr: "" });

    const out = exportWith();
    writeFileSync(join(out, "text.png"), png(pngChunk("tEXt", Buffer.from("Author\0alice@example.org"))));
    writeFileSync(join(out, "ztxt.png"), png(pngChunk("zTXt", Buffer.concat([Buffer.from("Comment\0\0"), deflateSync("/home/alice/shots")]))));
    writeFileSync(join(out, "exif.webp"), webp(["EXIF", Buffer.from("Exif\0\0 owner 192.168.1.20 ")]));
    writeFileSync(join(out, "xmp.webp"), webp(["XMP ", Buffer.from("<x:xmpmeta>/Users/bob/Pictures</x:xmpmeta>")]));
    const comment = Buffer.from("by bob@example.org");
    const jpeg = Buffer.concat([Buffer.from([0xff, 0xd8, 0xff, 0xfe, 0, comment.length + 2]), comment, Buffer.from([0xff, 0xd9])]);
    writeFileSync(join(out, "c.jpg"), jpeg);
    const { ok, stderr } = check(out);
    expect(ok).toBe(false);
    expect(stderr).toContain("text.png (metadata): email address");
    expect(stderr).toContain("ztxt.png (metadata): home directory path");
    expect(stderr).toContain("exif.webp (metadata): private IPv4 address");
    expect(stderr).toContain("xmp.webp (metadata): home directory path");
    expect(stderr).toContain("c.jpg (metadata): email address");
  });

  it("scans an image whole when it doesn't parse to its end: text behind a valid header, or after IEND", () => {
    const out = exportWith();
    writeFileSync(join(out, "header.png"), Buffer.concat([png().subarray(0, 8), Buffer.from("\n/home/alice/build\n")]));
    writeFileSync(join(out, "trailer.png"), Buffer.concat([png(), Buffer.from("\n/home/alice/build\n")]));
    writeFileSync(join(out, "riff.webp"), Buffer.concat([webp(), Buffer.from("\n/home/alice/build\n")]));
    const { ok, stderr } = check(out);
    expect(ok).toBe(false);
    for (const name of ["header.png", "trailer.png", "riff.webp"]) expect(stderr).toMatch(new RegExp(`${name.replace(".", "\\.")}:\\d+: home directory path`));
  });

  it("refuses an SVG that loads from another origin", () => {
    const out = exportWith();
    writeFileSync(join(out, "logo.svg"), '<svg xmlns="http://www.w3.org/2000/svg"><image href="https://upload.wikimedia.org/b.jpg"/></svg>');
    writeFileSync(join(out, "ok.svg"), '<svg xmlns="http://www.w3.org/2000/svg"><a href="https://github.com/x"><use href="#a"/></a></svg>');
    const { ok, stderr } = check(out);
    expect(ok).toBe(false);
    expect(stderr).toContain("logo.svg loads from another origin: <image href=https://upload.wikimedia.org/b.jpg>");
    expect(stderr).not.toContain("ok.svg");
  });

  it("refuses a foreign origin even when home and every page name it", () => {
    const head = '<link rel="canonical" href="https://other.example/"/>';
    const body = '<meta property="og:image" content="https://other.example/og.png">';
    const r = check(exportWith(body, head));
    expect(r.ok).toBe(false);
    expect(r.stderr).toContain("https://other.example/");
    expect(r.stderr).toContain("https://other.example/og.png");
  });

  it("refuses a page whose canonical names another origin than the home page's", () => {
    const out = exportWith();
    mkdirSync(join(out, "records"));
    const page = (canonical: string) => csp(`<!doctype html><html><head><link rel="canonical" href="${canonical}"/></head><body></body></html>`);
    writeFileSync(join(out, "records", "index.html"), page("https://other.example/records/"));
    const { ok, stderr } = check(out);
    expect(ok).toBe(false);
    expect(stderr).toContain("names https://other.example/records/ as its canonical");
  });

  it("scans an inline script whose other attributes mention src=", () => {
    const r = check(exportWith(`<script data-src="x" title="src=y">fetch("https://evil.example/a")</script>`));
    expect(r.ok).toBe(false);
    expect(r.stderr).toContain("evil.example");
  });

  it("refuses an email address in _headers", () => {
    const out = exportWith();
    writeFileSync(join(out, "_headers"), "/*\n  X-Contact: someone@example.org\n");
    const { ok, stderr } = check(out);
    expect(ok).toBe(false);
    expect(stderr).toContain("_headers:2: email address");
  });

  it("refuses UTF-16LE and UTF-16BE private paths and denylist terms in image EXIF/metadata chunks", () => {
    const jpegWithApp1 = (payload: Buffer) =>
      Buffer.concat([Buffer.from([0xff, 0xd8, 0xff, 0xe1]), Buffer.from([(payload.length + 2) >> 8, (payload.length + 2) & 0xff]), payload, Buffer.from([0xff, 0xd9])]);
    const utf16be = (text: string) => Buffer.from(text, "utf16le").swap16();
    const out = exportWith();
    // EXIF XPComment-style UTF-16LE at even and odd byte alignment, plus UTF-16BE.
    writeFileSync(join(out, "xp-le-even.jpg"), jpegWithApp1(Buffer.concat([Buffer.from("Exif\0\0"), Buffer.from("/home/alice/build", "utf16le")])));
    writeFileSync(join(out, "xp-le-odd.jpg"), jpegWithApp1(Buffer.concat([Buffer.from("Exif\0"), Buffer.from("gpu-box-7", "utf16le")])));
    writeFileSync(join(out, "xp-be.jpg"), jpegWithApp1(Buffer.concat([Buffer.from("Exif\0\0"), utf16be("made on gpu-box-7 in /home/bob/pics")])));
    writeFileSync(join(out, "xp-webp.webp"), webp(["EXIF", Buffer.concat([Buffer.from("Exif\0\0"), Buffer.from("alice@example.org", "utf16le")])]));

    const { ok, stderr } = check(out, "gpu-box-7");
    expect(ok).toBe(false);
    expect(stderr).toContain("xp-le-even.jpg (metadata): home directory path");
    expect(stderr).toContain("xp-le-odd.jpg (metadata): denylisted term");
    expect(stderr).toContain("xp-be.jpg (metadata): home directory path");
    expect(stderr).toContain("xp-be.jpg (metadata): denylisted term");
    expect(stderr).toContain("xp-webp.webp (metadata): email address");
    expect(stderr).not.toContain("gpu-box-7");
  });
});
