# Public source-map registry

`public_repos.csv` is a curated subset, not the current organization census.
Its metadata and roles retain the original snapshot values. Hugging Face
counts have their own observation date in `hf_public_counts.json`.

`public_membership.json` records GitHub repository IDs, names and explicit
public visibility from a dated API observation. The generator requires every
CSV row to have a unique public member. Private, unknown, missing, duplicated
or malformed membership fails before the output is written. Diagnostics do
not print rejected names or provider data.

This is a committed observation, not a signature or a live visibility check.
It cannot prevent a repository changing visibility after collection. Review
new membership records against current GitHub metadata before publication;
never derive public membership from an unfiltered private estate export.
Do not put rejected rows or private metadata in this directory or public CI.

To refresh:

1. Read repository metadata from the GitHub API and retain only records with
   `visibility: public` and `private: false`.
2. Update the membership observation and review changes to the curated CSV.
3. Run `python3 scripts/test_gen_source_map.py`.
4. Run `python3 scripts/gen_source_map.py`, then repeat with `--check`.
5. Review the generated diff and use the normal protected pull-request path.

CI runs the negative tests and deterministic output check. It does not query
GitHub or Hugging Face, use provider credentials, or claim live availability.
The retained 2026-11-17 commentary is historical prose. Its same-organization
GitHub links must also have public membership; a previously linked private
control-plane entry has been removed. This link check cannot classify every
free-text statement or verify visibility on other providers.
