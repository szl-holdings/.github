/** Deterministic, fail-closed policy for measured responsive browser evidence. */

export const POLICY_SCHEMA = "szl.responsive-audit-policy/v3.1";
export const MAX_HORIZONTAL_OVERFLOW_PX = 2;
export const MIN_PRIMARY_TARGET_PX = 43.5;
export const MIN_LINK_TARGET_PX = 23.5;

// The probe and normalizer use the same assigned viewport contract. A report
// cannot shrink its own contract to make incomplete measurements pass.
export const VIEWPORTS = Object.freeze([
  { name: "compact-phone", width: 320, height: 568 },
  { name: "modern-phone", width: 375, height: 812 },
  { name: "phone-landscape", width: 812, height: 375 },
  { name: "desktop", width: 1440, height: 900 },
  { name: "theatre", width: 2560, height: 1440 },
].map(Object.freeze));
export const CORE_VIEWPORTS = Object.freeze([
  ...VIEWPORTS,
  { name: "large-phone", width: 430, height: 932 },
  { name: "tablet", width: 768, height: 1024 },
  { name: "full-hd", width: 1920, height: 1080 },
  { name: "ultrawide", width: 3440, height: 1440 },
].map(Object.freeze));

function issue(code, detail = {}) {
  return { code, ...detail };
}

export function isNonHtmlDocument(measurement) {
  // Dual evidence, both legs required: the probe's positive documentKind
  // classification AND a JSON content type. A forged or partial row cannot
  // claim the non-HTML scope; every other shape keeps the full fail-closed
  // geometry contract.
  return measurement?.documentKind === "non-html"
    && String(measurement?.contentType ?? "").toLowerCase().includes("json");
}

export function classifyMeasurement(measurement) {
  const failures = [...(measurement.measurementErrors ?? [])];
  const warnings = [];
  const nonHtml = isNonHtmlDocument(measurement);

  if (measurement.bodyRendered !== true) failures.push(issue("BODY_NOT_RENDERED"));
  // A non-HTML root (a JSON API, for example) is out of scope for the
  // browser geometry contract: geometry measured on the browser's built-in
  // document viewer would be fabricated evidence. Availability stays fully
  // measured, and the row can still never pass: NON_HTML_DOCUMENT keeps the
  // responsive verdict NOT_MEASURED, which never counts as PASS anywhere.
  if (!nonHtml && measurement.viewportMeta !== true) failures.push(issue("VIEWPORT_META_MISSING"));
  if (!Number.isInteger(measurement.httpStatus) || measurement.httpStatus < 200 || measurement.httpStatus > 599) {
    failures.push(issue("HTTP_STATUS_UNAVAILABLE"));
  } else if (measurement.httpStatus >= 400) {
    failures.push(issue("HTTP_ERROR", { status: measurement.httpStatus }));
  }
  if (nonHtml) {
    failures.push(issue("NON_HTML_DOCUMENT", {
      documentKind: measurement.documentKind,
      contentType: String(measurement.contentType ?? "unknown").toLowerCase(),
    }));
  } else if (!Number.isFinite(measurement.horizontalOverflow) || measurement.horizontalOverflow < 0) {
    failures.push(issue("HORIZONTAL_OVERFLOW_UNAVAILABLE"));
  } else if (measurement.horizontalOverflow > MAX_HORIZONTAL_OVERFLOW_PX) {
    failures.push(issue("DOCUMENT_HORIZONTAL_OVERFLOW", {
      pixels: measurement.horizontalOverflow,
      maximum: MAX_HORIZONTAL_OVERFLOW_PX,
    }));
  }
  if (measurement.error) failures.push(issue("BROWSER_PROBE_ERROR", { error: measurement.error }));

  const observations = nonHtml ? [] : [
    ["undersizedPrimaryTargets", "PRIMARY_TARGET_UNDERSIZED", failures, "target"],
    ["undersizedLinkTargets", "LINK_TARGET_UNDERSIZED", failures, "target"],
    ["advisorySmallLinks", "LINK_BELOW_SZL_TOUCH_IDEAL", warnings, "target"],
    ["actionableOffscreen", "ACTIONABLE_CONTENT_OFFSCREEN", failures, "element"],
    ["actionableFixedOversize", "ACTIONABLE_FIXED_CONTENT_OVERSIZE", failures, "element"],
    ["unclassifiedOffscreen", "UNCLASSIFIED_CONTENT_OFFSCREEN", failures, "element"],
    ["unclassifiedFixedOversize", "UNCLASSIFIED_FIXED_CONTENT_OVERSIZE", failures, "element"],
    ["decorativeOffscreen", "DECORATIVE_LAYER_OFFSCREEN", warnings, "element"],
    ["decorativeFixedOversize", "DECORATIVE_FIXED_LAYER_OVERSIZE", warnings, "element"],
    ["assistiveClipping", "ASSISTIVE_TEXT_INTENTIONALLY_CLIPPED", warnings, "element"],
    ["clippedText", "CLIPPED_TEXT_REVIEW", warnings, "element"],
  ];
  for (const [field, code, output, detail] of observations) {
    if (!Array.isArray(measurement[field])) {
      failures.push(issue("MEASUREMENT_ARRAY_UNAVAILABLE", { field }));
      continue;
    }
    for (const value of measurement[field]) output.push(issue(code, { [detail]: value }));
  }

  if (!Number.isInteger(measurement.pageErrorCount) || measurement.pageErrorCount < 0) {
    failures.push(issue("PAGE_ERROR_COUNT_UNAVAILABLE"));
  } else if (measurement.pageErrorCount > 0) {
    failures.push(issue("PAGE_RUNTIME_ERROR", { count: measurement.pageErrorCount }));
  }

  return { schema: POLICY_SCHEMA, pass: failures.length === 0, failures, warnings };
}

export function surfaceDisposition(viewports, lifecycle = {}, expectedViewports = VIEWPORTS) {
  const failures = [...(lifecycle.failures ?? [])];
  const rows = Array.isArray(viewports) ? viewports : [];
  if (!Array.isArray(viewports)) failures.push(issue("VIEWPORT_MEASUREMENTS_UNAVAILABLE"));
  if (!Array.isArray(expectedViewports) || expectedViewports.length === 0) {
    failures.push(issue("VIEWPORT_CONTRACT_UNAVAILABLE"));
    expectedViewports = VIEWPORTS;
  }
  const expected = new Map(expectedViewports.map((row) => [row.name, row]));
  const observed = new Set();
  for (const row of rows) {
    const name = row?.name;
    if (!expected.has(name)) {
      failures.push(issue("UNEXPECTED_VIEWPORT", { viewport: name ?? null }));
    } else if (observed.has(name)) {
      failures.push(issue("DUPLICATE_VIEWPORT", { viewport: name }));
    } else {
      const dimensions = expected.get(name);
      if (row.width !== dimensions.width || row.height !== dimensions.height) {
        failures.push(issue("VIEWPORT_DIMENSIONS_MISMATCH", { viewport: name }));
      }
    }
    observed.add(name);
    if (row?.pass !== true && !row?.failures?.length) {
      failures.push(issue("VIEWPORT_NOT_PASSED", { viewport: name ?? null }));
    }
  }
  for (const name of expected.keys()) {
    if (!observed.has(name)) failures.push(issue("VIEWPORT_MEASUREMENT_MISSING", { viewport: name }));
  }
  const failed = rows.filter((row) => row?.pass !== true);
  return {
    pass: failures.length === 0 && failed.length === 0,
    failures,
    failedViewportCount: failed.length,
    failureCount: failures.length + rows.reduce((total, row) => total + (row?.failures?.length ?? 0), 0),
    warningCount: rows.reduce((total, row) => total + (row?.warnings?.length ?? 0), 0),
    runtimeStage: String(lifecycle.runtimeStage ?? "UNKNOWN").toUpperCase(),
    availability: lifecycle.availability ?? "OBSERVED",
  };
}


// Two-verdict reporting contract. Availability answers whether a user can
// reach the surface at all; responsive answers whether the reached surface
// meets the measured geometry contract. NOT_MEASURED is its own verdict and
// never counts as PASS anywhere. A non-HTML document root (dual probe
// evidence: JSON content type plus a JSON-parsable body) is responsive
// NOT_MEASURED; its availability stays fully measured. Runtime errors stay
// blocking through the
// existing pass/failCount verdicts and the runtime_reachability criterion;
// they do not flip these domain verdicts. Any failure code not explicitly
// classified below is fail-closed: both verdicts read NOT_MEASURED.
export const AVAILABILITY_FAILURE_CODES = Object.freeze(new Set([
  "HTTP_ERROR",
  "BODY_NOT_RENDERED",
]));
export const AVAILABILITY_NOT_MEASURED_CODES = Object.freeze(new Set([
  "HTTP_STATUS_UNAVAILABLE",
  "BROWSER_PROBE_ERROR",
]));
export const RESPONSIVE_FAILURE_CODES = Object.freeze(new Set([
  "VIEWPORT_META_MISSING",
  "DOCUMENT_HORIZONTAL_OVERFLOW",
  "PRIMARY_TARGET_UNDERSIZED",
  "LINK_TARGET_UNDERSIZED",
  "ACTIONABLE_CONTENT_OFFSCREEN",
  "ACTIONABLE_FIXED_CONTENT_OVERSIZE",
  "UNCLASSIFIED_CONTENT_OFFSCREEN",
  "UNCLASSIFIED_FIXED_CONTENT_OVERSIZE",
]));
export const RESPONSIVE_NOT_MEASURED_CODES = Object.freeze(new Set([
  "NON_HTML_DOCUMENT",
  "HORIZONTAL_OVERFLOW_UNAVAILABLE",
  "MEASUREMENT_ARRAY_UNAVAILABLE",
  "RAW_MEASUREMENT_ARRAY_UNAVAILABLE",
  "OBSERVED_VIEWPORT_WIDTH_MISMATCH",
  "BROWSER_PROBE_ERROR",
]));
export const RUNTIME_FAILURE_CODES = Object.freeze(new Set([
  "PAGE_ERROR_COUNT_UNAVAILABLE",
  "PAGE_RUNTIME_ERROR",
]));

export function rowVerdicts(failures) {
  const codes = (Array.isArray(failures) ? failures : [])
    .map((item) => item?.code)
    .filter((code) => typeof code === "string");
  const inAny = (code) => AVAILABILITY_FAILURE_CODES.has(code)
    || AVAILABILITY_NOT_MEASURED_CODES.has(code)
    || RESPONSIVE_FAILURE_CODES.has(code)
    || RESPONSIVE_NOT_MEASURED_CODES.has(code)
    || RUNTIME_FAILURE_CODES.has(code);
  const unclassified = codes.some((code) => !inAny(code));
  return {
    availability: unclassified || codes.some((code) => AVAILABILITY_NOT_MEASURED_CODES.has(code))
      ? "NOT_MEASURED"
      : codes.some((code) => AVAILABILITY_FAILURE_CODES.has(code)) ? "FAIL" : "PASS",
    responsive: unclassified || codes.some((code) => RESPONSIVE_NOT_MEASURED_CODES.has(code))
      ? "NOT_MEASURED"
      : codes.some((code) => RESPONSIVE_FAILURE_CODES.has(code)) ? "FAIL" : "PASS",
  };
}

export function aggregateVerdict(verdicts) {
  const values = Array.isArray(verdicts) ? verdicts : [];
  if (values.length === 0) return "NOT_MEASURED";
  if (values.every((value) => value === "PASS")) return "PASS";
  if (values.some((value) => value === "FAIL")) return "FAIL";
  return "NOT_MEASURED";
}
