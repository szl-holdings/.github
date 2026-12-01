#!/usr/bin/env node
/**
 * Browser-level responsive audit for every public SZLHOLDINGS Space plus the
 * product front door, canonical runtime, and independent proof origin.
 */
import fs from "node:fs/promises";
import path from "node:path";
import process from "node:process";
import { pathToFileURL } from "node:url";
import { VIEWPORTS, CORE_VIEWPORTS } from "./responsive_audit_policy_v31.mjs";

function arg(name, fallback = null) {
  const index = process.argv.indexOf(name);
  return index >= 0 && process.argv[index + 1] ? process.argv[index + 1] : fallback;
}

const jsonOut = arg("--json-out", "reports/responsive-estate-v3.json");
const htmlOut = arg("--html-out", "reports/responsive-estate-v3.html");
const evidenceDir = arg("--evidence-dir", "reports/responsive-estate-v3-evidence");
const concurrency = Math.max(1, Math.min(6, Number(arg("--concurrency", "3")) || 3));

export function spaceUrl(repoId, sdk = null) {
  const [owner, name] = repoId.split("/", 2);
  const normalized = `${owner}-${name}`.toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/-+/g, "-");
  // Static Spaces serve from the *.static.hf.space host; every other SDK
  // serves from the plain *.hf.space host. Measured 2026-11-30:
  // SZLHOLDINGS/szl-brand-campaign (sdk=static) answers 404 on the plain
  // host and 200 on the static host, so probing the plain host for a
  // static Space measures a URL the product never serves.
  const host = String(sdk ?? "").toLowerCase() === "static" ? `${normalized}.static.hf.space` : `${normalized}.hf.space`;
  return `https://${host}/`;
}

// Document-kind evidence for the responsive scope. A root is non-HTML only
// with dual evidence: a JSON content type AND a body that parses as JSON.
// Everything else (missing header, HTML labeled as JSON, JSON labeled as
// HTML, text/plain) stays "unknown", which keeps the full fail-closed
// geometry contract: no surface can escape the browser-geometry gate by
// relabeling alone.
export function classifyDocumentKind(contentType, bodyText) {
  const type = String(contentType ?? "").toLowerCase();
  if (type.includes("html")) return "html";
  if (type.includes("json")) {
    try {
      JSON.parse(String(bodyText ?? ""));
      return "non-html";
    } catch {
      return "unknown";
    }
  }
  return "unknown";
}

// Two-verdict aggregation. NOT_MEASURED is its own verdict and never counts
// as PASS: an empty or partially unmeasured set stays NOT_MEASURED, and any
// measured FAIL fails the aggregate.
export function aggregateVerdict(verdicts) {
  const values = Array.isArray(verdicts) ? verdicts : [];
  if (values.length === 0) return "NOT_MEASURED";
  if (values.every((value) => value === "PASS")) return "PASS";
  if (values.some((value) => value === "FAIL")) return "FAIL";
  return "NOT_MEASURED";
}

async function inventory() {
  const response = await fetch("https://huggingface.co/api/spaces?author=SZLHOLDINGS&limit=100&full=true", {
    headers: { "user-agent": "szl-responsive-estate-v3/1.0" },
  });
  if (!response.ok) throw new Error(`Hugging Face inventory HTTP ${response.status}`);
  const spaces = await response.json();
  const core = [
    { id: "product-front-door", url: "https://a-11-oy.com/", kind: "core", role: "static-product-front-door" },
    { id: "proof-origin", url: "https://a11oy.net/", kind: "core", role: "independent-proof-origin" },
    { id: "canonical-runtime", url: "https://szlholdings-a11oy.hf.space/", kind: "core", role: "live-application-runtime" },
  ];
  const seen = new Set(core.map((item) => item.url));
  const rows = [...core];
  for (const item of spaces) {
    if (!item?.id || !String(item.id).startsWith("SZLHOLDINGS/")) continue;
    const url = spaceUrl(String(item.id), item.sdk);
    if (seen.has(url)) continue;
    seen.add(url);
    rows.push({
      id: String(item.id),
      url,
      kind: "space",
      sdk: item.sdk ?? null,
      stage: item.runtime?.stage ?? null,
      sha: item.sha ?? null,
      role: "hugging-face-space",
    });
  }
  return rows;
}

function safeName(value) {
  return value.toLowerCase().replace(/^https?:\/\//, "").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 100);
}

export async function inspectPage(page) {
  return page.evaluate(() => {
    const primarySelector = [
      "button", "input:not([type='hidden'])", "select", "textarea", "summary",
      "[role='button']", "[role='tab']", "[role='checkbox']", "[role='radio']",
      "[role='switch']", "[role='combobox']", "[role='listbox']", "[role='textbox']",
      "[role='slider']", "[role='spinbutton']", "[role='menuitem']",
      "a.button", "a.btn", ".gr-button",
    ].join(",");
    const interactiveSelector = `${primarySelector},a[href],[tabindex],[contenteditable]`;
    const interactive = (element) => Boolean(element.matches(primarySelector)
      || element.matches("a[href]") || element.tabIndex >= 0 || element.isContentEditable);
    const visible = (element) => {
      const style = getComputedStyle(element);
      const rect = element.getBoundingClientRect();
      return style.display !== "none" && style.visibility !== "hidden" && Number(style.opacity || 1) > 0 && rect.width > 0 && rect.height > 0;
    };
    const linkIndices = new Map(Array.from(document.links, (link, index) => [link, index]));
    const rectData = (element) => {
      const rect = element.getBoundingClientRect();
      const style = getComputedStyle(element);
      return {
        tag: element.tagName.toLowerCase(),
        ...(element instanceof HTMLAnchorElement && element.getAttribute("href")?.startsWith("#")
          ? { linkIndex: linkIndices.get(element), fragment: element.getAttribute("href") } : {}),
        id: element.id || null,
        className: element.getAttribute("class")?.slice(0, 140) || null,
        text: (element.getAttribute("aria-label") || element.textContent || "").trim().replace(/\s+/g, " ").slice(0, 100),
        role: element.getAttribute("role")?.trim().toLowerCase() || null,
        ariaHidden: Boolean(element.closest('[aria-hidden="true"]')),
        tabIndex: element.tabIndex,
        focusable: element.tabIndex >= 0,
        interactive: interactive(element),
        hasInteractiveDescendant: [...element.querySelectorAll(interactiveSelector)].some(interactive),
        contentEditable: Boolean(element.isContentEditable),
        primaryControl: element.matches(primarySelector),
        intentionallyClipped: rect.width <= 1 && rect.height <= 1
          && ["absolute", "fixed"].includes(style.position)
          && ((style.clip !== "auto" && style.clip !== "none") || style.clipPath !== "none"),
        left: Math.round(rect.left),
        right: Math.round(rect.right),
        top: Math.round(rect.top),
        width: Math.round(rect.width),
        height: Math.round(rect.height),
      };
    };

    const vw = window.innerWidth;
    const docWidth = Math.max(document.documentElement.scrollWidth, document.body?.scrollWidth || 0);
    const targetSelector = `${primarySelector},nav a`;
    const targets = [...document.querySelectorAll(targetSelector)].filter((element) => visible(element) && !element.matches(":disabled,[aria-disabled='true']"));
    const undersizedTargets = targets
      .filter((element) => {
        const rect = element.getBoundingClientRect();
        return rect.width < 43.5 || rect.height < 43.5;
      })
      .map(rectData);

    const candidates = [...document.querySelectorAll("body *")].filter(visible);
    const offscreen = candidates
      .filter((element) => {
        const rect = element.getBoundingClientRect();
        if (rect.width <= 1 || rect.height <= 1) return false;
        if (rect.right <= vw + 2 && rect.left >= -2) return false;
        const style = getComputedStyle(element);
        const selfScrollable = ["auto", "scroll"].includes(style.overflowX);
        if (selfScrollable) return false;
        let parent = element.parentElement;
        while (parent && parent !== document.body) {
          const parentStyle = getComputedStyle(parent);
          if (["auto", "scroll"].includes(parentStyle.overflowX)) return false;
          parent = parent.parentElement;
        }
        return true;
      })
      .map(rectData);

    const fixedOversize = candidates
      .filter((element) => {
        const style = getComputedStyle(element);
        if (!["fixed", "sticky"].includes(style.position)) return false;
        const rect = element.getBoundingClientRect();
        return rect.width > vw + 2 || rect.left < -2 || rect.right > vw + 2;
      })
      .map(rectData);

    const clippedText = candidates
      .filter((element) => {
        const style = getComputedStyle(element);
        if (!element.textContent?.trim()) return false;
        return element.scrollWidth > element.clientWidth + 2 && style.overflowX === "hidden" && style.whiteSpace === "nowrap";
      })
      .slice(0, 20)
      .map(rectData);

    const computedBody = document.body ? getComputedStyle(document.body) : null;
    const animationCount = candidates.filter((element) => {
      const style = getComputedStyle(element);
      return style.animationName && style.animationName !== "none";
    }).length;
    const markerCount = document.querySelectorAll([
      "[data-szl-space]",
      "[data-szl-holo]",
      "[data-szl-hologram-v2]",
      "[data-szl-viewport]",
      "[data-szl-responsive-apex-v3]",
      "link[href*='szl-responsive']",
      "link[href*='szl-holo']",
    ].join(",")).length;

    return {
      url: location.href,
      title: document.title,
      viewportMeta: Boolean(document.querySelector('meta[name="viewport"]')),
      viewportWidth: vw,
      documentWidth: docWidth,
      horizontalOverflow: Math.max(0, Math.round(docWidth - vw)),
      bodyRendered: Boolean(document.body && document.body.innerText.trim().length >= 20),
      bodyFontSize: computedBody ? Number.parseFloat(computedBody.fontSize) : null,
      targetCount: targets.length,
      undersizedTargets,
      offscreen,
      fixedOversize,
      clippedText,
      headingCount: document.querySelectorAll("h1,h2,h3").length,
      navigationLinkCount: document.querySelectorAll("nav a").length,
      formControlCount: document.querySelectorAll("button,input,select,textarea").length,
      canvasCount: document.querySelectorAll("canvas").length,
      animationCount,
      responsiveMarkerCount: markerCount,
      reducedMotionQuerySupported: typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").media !== "not all",
    };
  });
}

// Called only after the static observations and screenshots, on a disposable page.
export async function measureKeyboardBypass(page, measurement) {
  const candidates = measurement.offscreen.filter((item) => Number.isInteger(item.linkIndex)
    && item.tag === "a" && item.tabIndex === 0 && item.fragment?.length > 1
    && !item.ariaHidden && !item.primaryControl && !item.role);
  if (!candidates.length) return;
  const context = page.context();
  if (context.serviceWorkers().length) return;
  const originalUrl = page.url();
  try {
    if (!await page.evaluate(() => document.activeElement === document.body)) return;
    await context.setOffline(true);
    await context.route("**/*", (route) => route.abort());
    await page.keyboard.press("Tab");
    const observed = await page.evaluate(() => {
      const link = document.activeElement;
      if (!(link instanceof HTMLAnchorElement) || link.hasAttribute("download")
          || (link.target && link.target !== "_self") || link.closest("[inert],[aria-hidden=true]")
          || !link.getAttribute("href")?.startsWith("#") || !link.textContent.trim()) return null;
      const destination = new URL(link.href);
      if (destination.origin !== location.origin || destination.pathname !== location.pathname
          || destination.search !== location.search || !destination.hash) return null;
      const target = document.getElementById(decodeURIComponent(destination.hash.slice(1)));
      if (!target?.matches("main,[role=main]") || target.closest("[inert],[hidden],[aria-hidden=true]")) return null;
      const bounds = link.getBoundingClientRect();
      if (bounds.width <= 1 || bounds.height <= 1 || bounds.left < 0 || bounds.top < 0
          || bounds.right > innerWidth || bounds.bottom > innerHeight
          || !link.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return null;
      const xs = [bounds.left + 1, (bounds.left + bounds.right) / 2, bounds.right - 1];
      const ys = [bounds.top + 1, (bounds.top + bounds.bottom) / 2, bounds.bottom - 1];
      // The center and four edge midpoints also exclude occluded or clipped links.
      if (![[1, 1], [0, 1], [2, 1], [1, 0], [1, 2]].every(([x, y]) =>
        link.contains(document.elementFromPoint(xs[x], ys[y])))) return null;
      return { linkIndex: Array.from(document.links).indexOf(link), fragment: link.getAttribute("href"),
        targetId: target.id, destination: destination.href, focusedBounds: bounds.toJSON() };
    });
    if (!observed || page.url() !== originalUrl) return;
    const candidate = candidates.find((item) => item.linkIndex === observed.linkIndex && item.fragment === observed.fragment);
    if (!candidate) return;
    await page.keyboard.press("Enter");
    const reached = await page.evaluate(({ targetId, destination }) => {
      const target = document.getElementById(targetId);
      const bounds = target?.getBoundingClientRect();
      return location.href === destination && target?.matches("main,[role=main]")
        && bounds.width > 0 && bounds.height > 0
        && bounds.bottom > 0 && bounds.right > 0 && bounds.top < innerHeight && bounds.left < innerWidth
        && document.activeElement === target && target.getClientRects().length > 0
        && target.checkVisibility({ opacityProperty: true, visibilityProperty: true });
    }, observed);
    if (reached) measurement.keyboardBypass = { ...observed, firstTabStop: true, reachedMain: true };
  } catch {
    // Missing evidence leaves the original offscreen finding in force.
  }
}

async function auditSurface(browser, surface) {
  const rows = [];
  const errors = [];
  const pageErrors = [];
  const consoleErrors = [];
  const viewports = surface.kind === "core" ? CORE_VIEWPORTS : VIEWPORTS;
  for (const viewport of viewports) {
    const context = await browser.newContext({
      viewport: { width: viewport.width, height: viewport.height },
      deviceScaleFactor: 1,
      reducedMotion: "no-preference",
      colorScheme: "dark",
      locale: "en-US",
    });
    const page = await context.newPage();
    let openedSocket = false;
    page.on("websocket", () => { openedSocket = true; });
    let collectingBaseline = true;
    page.on("pageerror", (error) => {
      if (collectingBaseline) pageErrors.push({ viewport: viewport.name, message: String(error.message || error).slice(0, 500) });
    });
    page.on("console", (message) => {
      if (collectingBaseline && message.type() === "error") consoleErrors.push({ viewport: viewport.name, message: message.text().slice(0, 500) });
    });
    let response = null;
    try {
      response = await page.goto(surface.url, { waitUntil: "domcontentloaded", timeout: 60000 });
      await page.waitForTimeout(surface.kind === "core" ? 1800 : 2400);
      const measurement = await inspectPage(page);
      const contentType = String(response?.headers()?.["content-type"] ?? "").toLowerCase() || null;
      let documentKind = "unknown";
      try {
        // Third leg: the rendered DOM must show no authored UI. A relabeled
        // SPA that client-renders controls after serving a JSON stub cannot
        // claim the non-HTML scope; it stays unknown, fail-closed.
        const viewerOnly = measurement.targetCount === 0
          && measurement.formControlCount === 0
          && measurement.navigationLinkCount === 0
          && measurement.headingCount === 0;
        documentKind = classifyDocumentKind(contentType, await response.text()) === "non-html" && viewerOnly
          ? "non-html"
          : "unknown";
      } catch {
        documentKind = "unknown";
      }
      const result = {
        ...viewport,
        httpStatus: response?.status() ?? null,
        finalUrl: page.url(),
        contentType,
        documentKind,
        ...measurement,
      };
      // Two-verdict reporting: availability answers whether a user can reach
      // the surface at all (HTTP transport plus a rendered body); responsive
      // answers whether the reached surface meets the measured geometry
      // contract. The combined pass verdict is unchanged: any failure in
      // either domain still fails the viewport, and a responsive
      // NOT_MEASURED (non-HTML root, dual evidence) fails it too.
      const availabilityFailed =
        !Number.isInteger(result.httpStatus) || result.httpStatus < 200 || result.httpStatus >= 400 ||
        !result.bodyRendered;
      const responsiveFailed =
        !result.viewportMeta ||
        result.horizontalOverflow > 1 ||
        result.undersizedTargets.length > 0 ||
        result.offscreen.length > 0 ||
        result.fixedOversize.length > 0;
      result.availabilityVerdict = availabilityFailed ? "FAIL" : "PASS";
      // A non-HTML root is out of scope for the geometry contract, and
      // NOT_MEASURED never counts as PASS anywhere: the row stays
      // not-passed so no surface can go green on an unmeasured domain.
      result.responsiveVerdict = documentKind === "non-html" ? "NOT_MEASURED"
        : responsiveFailed ? "FAIL" : "PASS";
      const failed = availabilityFailed || result.responsiveVerdict !== "PASS";
      result.pass = !failed;
      rows.push(result);
      if (failed && (viewport.name === "compact-phone" || viewport.name === "theatre")) {
        const target = path.join(evidenceDir, `${safeName(surface.id)}-${viewport.name}.png`);
        await fs.mkdir(path.dirname(target), { recursive: true });
        await page.screenshot({ path: target, fullPage: true });
      }
      collectingBaseline = false;
      if (!openedSocket) await measureKeyboardBypass(page, result);
    } catch (error) {
      errors.push({ viewport: viewport.name, message: String(error?.message || error).slice(0, 1000) });
      rows.push({ ...viewport, httpStatus: response?.status() ?? null, finalUrl: page.url(), pass: false, availabilityVerdict: "NOT_MEASURED", responsiveVerdict: "NOT_MEASURED", error: String(error?.message || error).slice(0, 1000) });
    } finally {
      await context.close();
    }
  }
  return {
    ...surface,
    pass: rows.every((row) => row.pass),
    availabilityVerdict: aggregateVerdict(rows.map((row) => row.availabilityVerdict)),
    responsiveVerdict: aggregateVerdict(rows.map((row) => row.responsiveVerdict)),
    viewports: rows,
    errors,
    pageErrors,
    consoleErrors,
  };
}

async function pooled(items, worker, limit) {
  const output = new Array(items.length);
  let cursor = 0;
  async function run() {
    while (true) {
      const index = cursor++;
      if (index >= items.length) return;
      output[index] = await worker(items[index]);
    }
  }
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, () => run()));
  return output;
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);
}

function htmlReport(report) {
  const rows = report.surfaces.map((surface) => {
    const failing = surface.viewports.filter((row) => !row.pass);
    const detail = failing.map((row) => `${row.name}: overflow=${row.horizontalOverflow ?? "?"}, small=${row.undersizedTargets?.length ?? "?"}, offscreen=${row.offscreen?.length ?? "?"}, HTTP=${row.httpStatus ?? "?"}`).join("<br>");
    return `<tr><td>${escapeHtml(surface.id)}</td><td>${escapeHtml(surface.sdk || surface.role || "")}</td><td class="${surface.pass ? "pass" : "fail"}">${surface.pass ? "PASS" : "FAIL"}</td><td>${escapeHtml(surface.stage || "")}</td><td>${detail || "All audited viewports passed"}</td></tr>`;
  }).join("\n");
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>SZL Responsive Estate v3</title><style>
body{margin:0;background:#080c14;color:#eef4fb;font:16px/1.5 system-ui,sans-serif}main{width:min(100% - 2rem,1200px);margin:auto;padding:3rem 0}h1{font-size:clamp(2rem,5vw,4.5rem)}table{width:100%;border-collapse:collapse}th,td{padding:.8rem;border-bottom:1px solid #2a3344;text-align:left;vertical-align:top}.pass{color:#75e0bd}.fail{color:#ff9c8f}code{overflow-wrap:anywhere}@media(max-width:700px){table,tbody,tr,td{display:block}thead{position:absolute;clip-path:inset(50%)}tr{padding:1rem 0}td{border:0;padding:.35rem 0}}
</style></head><body><main><p>MEASURED browser audit · ${escapeHtml(report.observedAt)}</p><h1>SZL Responsive Estate v3</h1><p>${report.passCount}/${report.surfaceCount} public surfaces passed every assigned viewport.</p><table><thead><tr><th>Surface</th><th>SDK / role</th><th>Status</th><th>Runtime stage</th><th>Failures</th></tr></thead><tbody>${rows}</tbody></table></main></body></html>`;
}

async function main() {
  const { chromium } = await import("playwright");
  await fs.mkdir(path.dirname(jsonOut), { recursive: true });
  await fs.mkdir(path.dirname(htmlOut), { recursive: true });
  await fs.mkdir(evidenceDir, { recursive: true });
  const surfaces = await inventory();
  const browser = await chromium.launch({ headless: true, args: ["--disable-dev-shm-usage"] });
  let results;
  try {
    results = await pooled(surfaces, (surface) => auditSurface(browser, surface), concurrency);
  } finally {
    await browser.close();
  }
  const report = {
    schema: "szl.responsive-browser-audit/v3",
    observedAt: new Date().toISOString(),
    viewportContract: VIEWPORTS,
    coreViewportContract: CORE_VIEWPORTS,
    surfaceCount: results.length,
    passCount: results.filter((surface) => surface.pass).length,
    failCount: results.filter((surface) => !surface.pass).length,
    availabilityPassCount: results.filter((surface) => surface.availabilityVerdict === "PASS").length,
    availabilityFailCount: results.filter((surface) => surface.availabilityVerdict === "FAIL").length,
    availabilityNotMeasuredCount: results.filter((surface) => surface.availabilityVerdict === "NOT_MEASURED").length,
    responsivePassCount: results.filter((surface) => surface.responsiveVerdict === "PASS").length,
    responsiveFailCount: results.filter((surface) => surface.responsiveVerdict === "FAIL").length,
    responsiveNotMeasuredCount: results.filter((surface) => surface.responsiveVerdict === "NOT_MEASURED").length,
    surfaces: results,
  };
  await fs.writeFile(jsonOut, JSON.stringify(report, null, 2) + "\n", "utf8");
  await fs.writeFile(htmlOut, htmlReport(report), "utf8");
  console.log(JSON.stringify({
    surfaceCount: report.surfaceCount,
    passCount: report.passCount,
    failCount: report.failCount,
    availabilityPassCount: report.availabilityPassCount,
    availabilityFailCount: report.availabilityFailCount,
    availabilityNotMeasuredCount: report.availabilityNotMeasuredCount,
    responsivePassCount: report.responsivePassCount,
    responsiveFailCount: report.responsiveFailCount,
    responsiveNotMeasuredCount: report.responsiveNotMeasuredCount,
  }, null, 2));
  if (report.failCount > 0) process.exitCode = 1;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch((error) => {
    console.error(error);
    process.exitCode = 2;
  });
}
