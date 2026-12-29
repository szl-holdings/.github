# A3 — Release Policy (Nvidia enterprise style)

Machine-readable releases.json per repo/package. Consumers must be able to
mechanically resolve the support contract and verify integrity.

Required per release:
- version, branch class: feature | production | ltsb.
- support_eol: a future date; releases past EOL fail validation.
- api_stability: explicit stability promise for the branch.
- sbom: CycloneDX SBOM path.
- vex: CycloneDX VEX path (vulnerability exploitability, not just CVE presence).
- digest_sha256: 64-hex artifact digest.

Branch cadence doctrine (target, adopt gradually): feature ~monthly,
production ~6-monthly with 9-month lifecycle, LTSB multi-year. Monthly CVE
monitoring with SBOM/VEX updated per release. A dry-run release is rejected
unless digest, SBOM, and VEX verify.
