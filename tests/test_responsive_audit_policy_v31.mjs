import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { classifyMeasurement, surfaceDisposition, rowVerdicts, aggregateVerdict, VIEWPORTS, CORE_VIEWPORTS, RESPONSIVE_FAILURE_CODES } from "../scripts/responsive_audit_policy_v31.mjs";
import { normalizeReport } from "../scripts/normalize_responsive_estate_v31.mjs";

function baseline(overrides = {}) {
  return {
    bodyRendered: true, viewportMeta: true, httpStatus: 200, horizontalOverflow: 0,
    undersizedPrimaryTargets: [], undersizedLinkTargets: [], advisorySmallLinks: [],
    actionableOffscreen: [], actionableFixedOversize: [], unclassifiedOffscreen: [],
    unclassifiedFixedOversize: [], decorativeOffscreen: [], decorativeFixedOversize: [],
    assistiveClipping: [], clippedText: [], pageErrorCount: 0,
    ...overrides,
  };
}

function rawReport(kind = "space") {
  return {
    schema: "szl.responsive-browser-audit/v3",
    observedAt: "2026-10-04T06:04:37Z",
    viewportContract: VIEWPORTS,
    coreViewportContract: CORE_VIEWPORTS,
    surfaceCount: 1,
    surfaces: [{
      id: kind === "core" ? "proof-origin" : "SZLHOLDINGS/fixture",
      kind, pass: true, pageErrors: [], errors: [], consoleErrors: [],
      viewports: (kind === "core" ? CORE_VIEWPORTS : VIEWPORTS).map((viewport) => ({
        ...viewport, viewportWidth: viewport.width, httpStatus: 200, bodyRendered: true, viewportMeta: true,
        horizontalOverflow: 0, undersizedTargets: [], fixedOversize: [],
        clippedText: [], offscreen: [], pass: true,
      })),
    }],
  };
}

function element(overrides = {}) {
  return {
    tag: "div", text: "", className: "szl-proof-spectral-layer", role: null,
    ariaHidden: true, tabIndex: -1, interactive: false, focusable: false,
    hasInteractiveDescendant: false, contentEditable: false, primaryControl: false,
    intentionallyClipped: false, width: 600, height: 600,
    ...overrides,
  };
}

function normalizedElement(item, field = "offscreen") {
  const raw = rawReport();
  raw.surfaces[0].viewports[0][field] = [item];
  return normalizeReport(raw).surfaces[0];
}

const codes = (row) => row.failures.map((issue) => issue.code);

test("a complete, measured report preserves its observation time", () => {
  const raw = rawReport();
  const report = normalizeReport(raw);
  assert.equal(report.observedAt, raw.observedAt);
  assert.equal(report.passCount, 1);
  assert.equal(report.failCount, 0);
  assert.equal(report.failureCount, 0);
});

test("observed empty, hidden, noninteractive decoration remains evidence-only", () => {
  for (const field of ["offscreen", "fixedOversize"]) {
    const row = normalizedElement(element(), field);
    assert.equal(row.pass, true);
    assert.equal(row.failureCount, 0);
    assert.equal(row.warningCount, 1);
  }
});

test("observed intentionally clipped noninteractive assistive labels remain warnings", () => {
  const row = normalizedElement(element({
    tag: "span", className: "sr-only", text: "Proof", ariaHidden: false,
    intentionallyClipped: true, width: 1, height: 1,
  }));
  assert.equal(row.pass, true);
  assert.equal(row.viewports[0].warnings[0].code, "ASSISTIVE_TEXT_INTENTIONALLY_CLIPPED");
});

test("canonical holographic ambient layers stay evidence-only", () => {
  const source = fs.readFileSync(
    fileURLToPath(new URL("../design/holographic-v2/szl-space-hologram.js", import.meta.url)),
    "utf8",
  );
  const ambient = source.slice(source.indexOf("function ambient"), source.indexOf("function skipLink"));
  const created = ambient.match(/\[[^\]]+\]\.forEach/)?.[0].match(/"([a-z]+)"/g)?.map((token) => token.slice(1, -1));
  assert.deepEqual(created, ["field", "orbit", "beam", "scan", "nodes"]);
  assert.match(ambient, /setAttribute\("aria-hidden", "true"\)/);
  for (const part of created) {
    for (const field of ["offscreen", "fixedOversize"]) {
      const row = normalizedElement(element({
        tag: "span", id: null, className: `szl-space-${part}`, text: "",
      }), field);
      assert.equal(row.pass, true, `${part} ${field}`);
      assert.equal(row.failureCount, 0);
      assert.equal(row.viewports[0].warnings[0].code, field === "offscreen"
        ? "DECORATIVE_LAYER_OFFSCREEN" : "DECORATIVE_FIXED_LAYER_OVERSIZE");
    }
  }
});

test("aria-hidden presentational svg geometry without a decorative class stays evidence-only", () => {
  for (const tag of ["circle", "ellipse", "line", "path", "polygon", "polyline", "rect"]) {
    for (const field of ["offscreen", "fixedOversize"]) {
      const row = normalizedElement(element({
        tag, id: null, className: null, text: "", role: null,
      }), field);
      assert.equal(row.pass, true, `${tag} ${field}`);
      assert.equal(row.failureCount, 0, `${tag} ${field}`);
      assert.equal(row.viewports[0].warnings[0].code, field === "offscreen"
        ? "DECORATIVE_LAYER_OFFSCREEN" : "DECORATIVE_FIXED_LAYER_OVERSIZE");
    }
  }
});

test("presentational svg geometry stays blocking without hidden noninteractive evidence", () => {
  const candidates = [
    { tag: "path", text: "Operating lenses" },
    { tag: "ellipse", role: "img" },
    { tag: "rect", ariaHidden: false },
    { tag: "path", tabIndex: 0 },
    { tag: "path", interactive: true },
    { tag: "div", id: null, className: null, text: "" },
    { tag: "img", id: null, className: null, text: "" },
    { tag: "svg", id: null, className: null, text: "" },
  ];
  for (const candidate of candidates) {
    const row = normalizedElement(element(candidate));
    assert.equal(row.pass, false, JSON.stringify(candidate));
    assert.equal(row.viewports[0].warnings.length, 0, JSON.stringify(candidate));
  }
});

test("ambient-layer lookalikes and labeled layers stay blocking", () => {
  for (const className of ["field", "scan", "szl-space-scanner", "szl-space-field-label", "not-szl-space-field", "szl-space-skip-link"]) {
    const row = normalizedElement(element({ tag: "span", id: null, className, text: "" }));
    assert.equal(row.pass, false, className);
    assert.ok(codes(row.viewports[0]).includes("UNCLASSIFIED_CONTENT_OFFSCREEN"), className);
  }
  for (const candidate of [
    { className: "szl-space-field", text: "Operating lenses" },
    { className: "szl-space-nodes", tag: "button", text: "" },
    { className: "szl-space-orbit", role: "img" },
    { className: "szl-space-scan", tabIndex: 0 },
  ]) {
    const row = normalizedElement(element({ tag: "span", id: null, text: "", ...candidate }));
    assert.equal(row.pass, false, JSON.stringify(candidate));
    assert.ok(codes(row.viewports[0]).includes("ACTIONABLE_CONTENT_OFFSCREEN"));
  }
});

test("decorative names cannot demote meaningful content or controls", () => {
  const candidates = [
    { text: "Account balance" },
    { tag: "button", className: "glow" },
    { role: "button" },
    { role: "tab" },
    { role: "img" },
    { tabIndex: 0 },
    { focusable: true },
    { interactive: true },
    { hasInteractiveDescendant: true },
    { contentEditable: true },
  ];
  for (const candidate of candidates) {
    for (const field of ["offscreen", "fixedOversize"]) {
      const row = normalizedElement(element(candidate), field);
      assert.equal(row.pass, false, JSON.stringify({ candidate, field }));
      assert.ok(codes(row.viewports[0]).includes(field === "offscreen"
        ? "ACTIONABLE_CONTENT_OFFSCREEN" : "ACTIONABLE_FIXED_CONTENT_OVERSIZE"));
    }
  }
});

test("sr-only controls, including custom roles and descendants, remain blockers", () => {
  for (const candidate of [{ tag: "button" }, { role: "button" }, { hasInteractiveDescendant: true }, { tabIndex: 0 }]) {
    const row = normalizedElement(element({
      className: "sr-only", text: "Approve", intentionallyClipped: true,
      width: 1, height: 1, ...candidate,
    }));
    assert.equal(row.pass, false);
    assert.ok(codes(row.viewports[0]).includes("ACTIONABLE_CONTENT_OFFSCREEN"));
  }
});

test("a screen-reader class without observed clipping does not excuse offscreen text", () => {
  const row = normalizedElement(element({ tag: "span", className: "sr-only", text: "Visible warning" }));
  assert.equal(row.pass, false);
});

test("missing semantic evidence does not establish harmless decoration", () => {
  for (const field of ["interactive", "focusable", "hasInteractiveDescendant", "contentEditable", "tabIndex", "ariaHidden", "width", "height"]) {
    const item = element();
    delete item[field];
    const row = normalizedElement(item);
    assert.equal(row.pass, false, field);
    assert.ok(codes(row.viewports[0]).includes("UNCLASSIFIED_CONTENT_OFFSCREEN"));
  }
});

test("primary controls retain the 44px floor, including anchors acting as buttons", () => {
  for (const item of [
    { tag: "button", width: 40, height: 40 },
    { tag: "div", role: "tab", width: 40, height: 40 },
    { tag: "a", role: "button", width: 40, height: 40 },
    { tag: "a", primaryControl: true, width: 40, height: 40 },
  ]) {
    const row = normalizedElement(element(item), "undersizedTargets");
    assert.equal(row.pass, false);
    assert.ok(codes(row.viewports[0]).includes("PRIMARY_TARGET_UNDERSIZED"));
  }
});

test("measured ordinary links use the 24px floor and keep 44px as advisory", () => {
  const link = element({ tag: "a", role: "link", primaryControl: false, width: 80, height: 30 });
  const advisory = normalizedElement(link, "undersizedTargets");
  assert.equal(advisory.pass, true);
  assert.equal(advisory.viewports[0].warnings[0].code, "LINK_BELOW_SZL_TOUCH_IDEAL");
  const blocking = normalizedElement({ ...link, height: 20 }, "undersizedTargets");
  assert.equal(blocking.pass, false);
  assert.ok(codes(blocking.viewports[0]).includes("LINK_TARGET_UNDERSIZED"));
});

test("invalid target geometry cannot become a link warning", () => {
  for (const width of [undefined, null, "40", NaN, -1]) {
    const row = normalizedElement(element({ tag: "a", width, height: 30 }), "undersizedTargets");
    assert.equal(row.pass, false);
  }
});

test("document overflow, unavailable bodies, and runtime errors remain blocking", () => {
  for (const [measurement, code] of [
    [{ horizontalOverflow: 5 }, "DOCUMENT_HORIZONTAL_OVERFLOW"],
    [{ bodyRendered: false }, "BODY_NOT_RENDERED"],
    [{ bodyRendered: "true" }, "BODY_NOT_RENDERED"],
    [{ viewportMeta: false }, "VIEWPORT_META_MISSING"],
    [{ httpStatus: 503 }, "HTTP_ERROR"],
    [{ pageErrorCount: 1 }, "PAGE_RUNTIME_ERROR"],
    [{ error: "navigation timed out" }, "BROWSER_PROBE_ERROR"],
  ]) {
    const result = classifyMeasurement(baseline(measurement));
    assert.equal(result.pass, false);
    assert.ok(codes(result).includes(code));
  }
});

test("missing or malformed HTTP and overflow observations cannot pass", () => {
  for (const httpStatus of [undefined, null, "200", 0, 199, 600, 200.5]) {
    assert.equal(classifyMeasurement(baseline({ httpStatus })).pass, false);
  }
  for (const horizontalOverflow of [undefined, null, "0", NaN, -1]) {
    assert.equal(classifyMeasurement(baseline({ horizontalOverflow })).pass, false);
  }
});

test("empty measurements never become a green surface", () => {
  assert.equal(surfaceDisposition([]).pass, false);
  assert.equal(surfaceDisposition(null).pass, false);
  assert.equal(classifyMeasurement({}).pass, false);
  const raw = rawReport();
  raw.surfaces[0].viewports = [];
  const report = normalizeReport(raw);
  assert.equal(report.failCount, 1);
  assert.equal(report.failureCount, VIEWPORTS.length);
});

test("every assigned viewport and its dimensions must be measured exactly once", () => {
  for (const kind of ["core", "space"]) {
    for (const mutate of [
      (rows) => rows.pop(),
      (rows) => rows.push({ ...rows[0] }),
      (rows) => { rows[0].width = 999; },
      (rows) => { delete rows[0].height; },
      (rows) => { delete rows[0].viewportWidth; },
      (rows) => { rows[0].viewportWidth = 999; },
      (rows) => { rows[0].name = "unassigned"; },
    ]) {
      const raw = rawReport(kind);
      mutate(raw.surfaces[0].viewports);
      assert.equal(normalizeReport(raw).failCount, 1, kind);
    }
  }
});

test("missing measurement arrays are unavailable, never silently empty", () => {
  for (const field of ["offscreen", "fixedOversize", "undersizedTargets", "clippedText"]) {
    const raw = rawReport();
    delete raw.surfaces[0].viewports[0][field];
    assert.equal(normalizeReport(raw).failCount, 1, field);
  }
});

test("surface probe errors and unassigned page errors stay visible and blocking", () => {
  for (const mutate of [
    (surface) => surface.pageErrors.push({ viewport: "compact-phone", message: "TypeError" }),
    (surface) => surface.pageErrors.push({ message: "unassigned error" }),
    (surface) => surface.errors.push({ viewport: "desktop", message: "timeout" }),
    (surface) => { delete surface.pageErrors; },
    (surface) => { delete surface.errors; },
  ]) {
    const raw = rawReport();
    mutate(raw.surfaces[0]);
    assert.equal(normalizeReport(raw).failCount, 1);
  }
});

test("empty estates and altered or absent viewport contracts are rejected", () => {
  for (const mutate of [
    (raw) => { raw.surfaces = []; raw.surfaceCount = 0; },
    (raw) => { delete raw.viewportContract; },
    (raw) => { raw.viewportContract = []; },
    (raw) => { raw.coreViewportContract = VIEWPORTS; },
    (raw) => { raw.surfaces[0].kind = "unknown"; },
    (raw) => { delete raw.surfaces[0].id; },
    (raw) => { raw.surfaces.push(raw.surfaces[0]); raw.surfaceCount = 2; },
    (raw) => { raw.surfaceCount = 2; },
    (raw) => { raw.schema = "unknown"; },
  ]) {
    const raw = rawReport();
    mutate(raw);
    assert.throws(() => normalizeReport(raw), TypeError);
  }
});

test("missing, malformed, and impossible observation timestamps are rejected", () => {
  for (const stamp of [undefined, null, "", "today", "2026-02-30T00:00:00Z", "2026-10-04"]) {
    const raw = rawReport();
    raw.observedAt = stamp;
    assert.throws(() => normalizeReport(raw), /observedAt/);
  }
});

test("CLI exits nonzero for invalid evidence and preserves legitimate failures in artifacts", () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), "responsive-policy-"));
  const script = fileURLToPath(new URL("../scripts/normalize_responsive_estate_v31.mjs", import.meta.url));
  try {
    const input = path.join(directory, "raw.json");
    const output = path.join(directory, "report.json");
    const html = path.join(directory, "report.html");
    const execute = (raw) => {
      fs.writeFileSync(input, JSON.stringify(raw));
      return spawnSync(process.execPath, [script, "--input", input, "--json-out", output, "--html-out", html], { encoding: "utf8" });
    };
    const invalid = rawReport();
    delete invalid.observedAt;
    assert.equal(execute(invalid).status, 2);
    assert.equal(fs.existsSync(output), false);
    const failed = rawReport();
    failed.surfaces[0].viewports = [];
    assert.equal(execute(failed).status, 1);
    assert.equal(JSON.parse(fs.readFileSync(output, "utf8")).failCount, 1);
    assert.match(fs.readFileSync(html, "utf8"), /VIEWPORT_MEASUREMENT_MISSING/);
    assert.equal(execute(rawReport()).status, 0);
  } finally {
    fs.rmSync(directory, { recursive: true, force: true });
  }
});

test("two-verdict reporting keeps availability and responsive separate", () => {
  const httpFailure = classifyMeasurement(baseline({ httpStatus: 503 }));
  assert.equal(rowVerdicts(httpFailure.failures).availability, "FAIL");
  assert.equal(rowVerdicts(httpFailure.failures).responsive, "PASS");
  const geometryFailure = classifyMeasurement(baseline({
    actionableOffscreen: [element({ tag: "button" })],
  }));
  assert.equal(rowVerdicts(geometryFailure.failures).availability, "PASS");
  assert.equal(rowVerdicts(geometryFailure.failures).responsive, "FAIL");
  const clean = classifyMeasurement(baseline());
  assert.equal(rowVerdicts(clean.failures).availability, "PASS");
  assert.equal(rowVerdicts(clean.failures).responsive, "PASS");
});

test("unmeasured evidence is NOT_MEASURED and never PASS", () => {
  const probeError = classifyMeasurement(baseline({ error: "navigation timed out" }));
  assert.equal(rowVerdicts(probeError.failures).availability, "NOT_MEASURED");
  assert.equal(rowVerdicts(probeError.failures).responsive, "NOT_MEASURED");
  const noStatus = classifyMeasurement(baseline({ httpStatus: undefined }));
  assert.equal(rowVerdicts(noStatus.failures).availability, "NOT_MEASURED");
  const brokenGeometry = classifyMeasurement(baseline({ horizontalOverflow: NaN }));
  assert.equal(rowVerdicts(brokenGeometry.failures).responsive, "NOT_MEASURED");
  const future = rowVerdicts([{ code: "SOME_FUTURE_FAILURE_CODE" }]);
  assert.equal(future.availability, "NOT_MEASURED");
  assert.equal(future.responsive, "NOT_MEASURED");
  assert.equal(aggregateVerdict([]), "NOT_MEASURED");
  assert.equal(aggregateVerdict(["PASS", "NOT_MEASURED"]), "NOT_MEASURED");
  assert.equal(aggregateVerdict(["PASS", "FAIL"]), "FAIL");
  assert.equal(aggregateVerdict(["PASS", "PASS"]), "PASS");
});

test("normalized surfaces carry verdicts and report tallies, NOT_MEASURED never passing", () => {
  const raw = rawReport();
  raw.surfaces[0].viewports[0].httpStatus = 503;
  raw.surfaces[0].viewports[0].pass = false;
  const report = normalizeReport(raw);
  const surface = report.surfaces[0];
  assert.equal(surface.pass, false);
  assert.equal(surface.availabilityVerdict, "FAIL");
  assert.equal(surface.responsiveVerdict, "PASS");
  assert.equal(report.availabilityPassCount, 0);
  assert.equal(report.availabilityFailCount, 1);
  assert.equal(report.availabilityNotMeasuredCount, 0);
  assert.equal(report.responsivePassCount, 1);
  assert.equal(report.responsiveFailCount, 0);
  const unmeasured = rawReport();
  unmeasured.surfaces[0].viewports = [];
  const unmeasuredReport = normalizeReport(unmeasured);
  assert.equal(unmeasuredReport.surfaces[0].availabilityVerdict, "NOT_MEASURED");
  assert.equal(unmeasuredReport.surfaces[0].responsiveVerdict, "NOT_MEASURED");
  assert.equal(unmeasuredReport.availabilityPassCount, 0);
  assert.equal(unmeasuredReport.availabilityNotMeasuredCount, 1);
});

test("closed-drawer fixtures: a visible, non-inert fixed drawer stays blocking (LYTE NO WAIVER)", () => {
  const row = normalizedElement(element({
    tag: "aside", id: "primary-sidebar", ariaHidden: false,
    hasInteractiveDescendant: true, text: "",
  }), "fixedOversize");
  assert.equal(row.pass, false);
  assert.ok(codes(row.viewports[0]).includes("ACTIONABLE_FIXED_CONTENT_OVERSIZE"));
});

test("closed-drawer fixtures: inert plus aria-hidden alone is no blanket exemption", () => {
  const row = normalizedElement(element({
    tag: "aside", id: "primary-sidebar", className: null, ariaHidden: true, text: "",
  }), "fixedOversize");
  assert.equal(row.pass, false);
  assert.ok(codes(row.viewports[0]).includes("UNCLASSIFIED_FIXED_CONTENT_OVERSIZE"));
});

test("CLI entry guard matches on every platform, so the CLI never silently no-ops", () => {
  const script = fileURLToPath(new URL("../scripts/normalize_responsive_estate_v31.mjs", import.meta.url));
  const source = fs.readFileSync(script, "utf8");
  assert.match(source, /process\.argv\[1\] && import\.meta\.url === pathToFileURL\(process\.argv\[1\]\)\.href/);
  const legacy = "import.meta.url === " + String.fromCharCode(96)
    + "file://" + String.fromCharCode(36) + "{process.argv[1]}" + String.fromCharCode(96);
  assert.equal(source.includes(legacy), false);
});


test("non-HTML roots: dual evidence classifies responsive NOT_MEASURED, never PASS", () => {
  const api = classifyMeasurement(baseline({
    documentKind: "non-html", contentType: "application/json",
  }));
  assert.ok(codes(api).includes("NON_HTML_DOCUMENT"));
  assert.equal(api.pass, false);
  assert.deepEqual(codes(api).filter((code) => RESPONSIVE_FAILURE_CODES.has(code)), []);
  const verdicts = rowVerdicts(api.failures);
  assert.equal(verdicts.availability, "PASS");
  assert.equal(verdicts.responsive, "NOT_MEASURED");
});

test("non-HTML classification cannot be claimed without both evidence legs", () => {
  for (const forgery of [
    { documentKind: "non-html", viewportMeta: false },
    { documentKind: "non-html", contentType: "text/plain", viewportMeta: false },
    { documentKind: "non-html", contentType: "text/html", viewportMeta: false },
    { documentKind: "unknown", contentType: "application/json", viewportMeta: false },
    { documentKind: "html", contentType: "application/json", viewportMeta: false },
    { contentType: "application/json", viewportMeta: false },
  ]) {
    const result = classifyMeasurement(baseline(forgery));
    assert.equal(result.pass, false, JSON.stringify(forgery));
    assert.ok(codes(result).includes("VIEWPORT_META_MISSING"), JSON.stringify(forgery));
    assert.equal(rowVerdicts(result.failures).responsive, "FAIL", JSON.stringify(forgery));
  }
});

test("non-HTML roots keep availability and runtime errors fully measured", () => {
  const down = classifyMeasurement(baseline({
    documentKind: "non-html", contentType: "application/json", httpStatus: 503,
  }));
  assert.ok(codes(down).includes("HTTP_ERROR"));
  assert.equal(rowVerdicts(down.failures).availability, "FAIL");
  assert.equal(rowVerdicts(down.failures).responsive, "NOT_MEASURED");
  const unrendered = classifyMeasurement(baseline({
    documentKind: "non-html", contentType: "application/json", bodyRendered: false,
  }));
  assert.ok(codes(unrendered).includes("BODY_NOT_RENDERED"));
  assert.equal(rowVerdicts(unrendered.failures).availability, "FAIL");
  const runtime = classifyMeasurement(baseline({
    documentKind: "non-html", contentType: "application/json", pageErrorCount: 2,
  }));
  assert.ok(codes(runtime).includes("PAGE_RUNTIME_ERROR"));
  assert.equal(runtime.pass, false);
});

test("a JSON-API surface reports responsive NOT_MEASURED at estate level, never PASS", () => {
  const raw = rawReport();
  for (const row of raw.surfaces[0].viewports) {
    row.documentKind = "non-html";
    row.contentType = "application/json";
  }
  const report = normalizeReport(raw);
  const surface = report.surfaces[0];
  assert.equal(surface.pass, false);
  assert.equal(surface.availabilityVerdict, "PASS");
  assert.equal(surface.responsiveVerdict, "NOT_MEASURED");
  assert.equal(report.availabilityPassCount, 1);
  assert.equal(report.availabilityFailCount, 0);
  assert.equal(report.responsiveFailCount, 0);
  assert.equal(report.responsiveNotMeasuredCount, 1);
  assert.equal(report.failCount, 1);
});

test("keyboard observations apply only to the measured native link at this viewport and destination", () => {
  const proof = {firstTabStop:true, reachedMain:true, targetId:"content", fragment:"#content", linkIndex:0,
    destination:"https://example.test/#content", focusedBounds:{left:16, top:16, right:190, bottom:64}};
  const link = element({tag:"a", role:null, text:"Skip navigation", tabIndex:0, ariaHidden:false,
    interactive:true, focusable:true, primaryControl:false, linkIndex:0, fragment:"#content"});
  for (const [candidate, valid] of [
    [proof, true], [undefined, false], [{...proof, reachedMain:false}, false],
    [{...proof, firstTabStop:false}, false], [{...proof, linkIndex:1}, false],
    [{...proof, targetId:"other"}, false], [{...proof, destination:"https://other.test/#content"}, false],
    [{...proof, focusedBounds:{...proof.focusedBounds,right:700}}, false],
  ]) {
    const raw = rawReport();
    Object.assign(raw.surfaces[0].viewports[0], {finalUrl:"https://example.test/",
      offscreen:[link], fixedOversize:[link], keyboardBypass:candidate});
    const row = normalizeReport(raw).surfaces[0].viewports[0];
    assert.equal(row.focusRevealedNavigation.length, valid ? 1 : 0);
    assert.equal(row.actionableOffscreen.length, valid ? 0 : 1);
    assert.equal(row.actionableFixedOversize.length, valid ? 0 : 1);
    assert.equal(row.pass, valid);
  }
  const raw = rawReport();
  Object.assign(raw.surfaces[0].viewports[0], {finalUrl:"https://example.test/", keyboardBypass:proof,
    offscreen:[link, {...link, linkIndex:1}], horizontalOverflow:20});
  const row = normalizeReport(raw).surfaces[0].viewports[0];
  assert.equal(row.pass,false);
  assert.equal(row.actionableOffscreen.length,1);
  assert.ok(codes(row).includes("DOCUMENT_HORIZONTAL_OVERFLOW"));
});
