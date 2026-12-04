# Certified frontier components (2026-12)

Two propose-only rungs in [szl-verified-frontier](https://github.com/szl-holdings/szl-verified-frontier). The owner merges; each PR body carries the receipts for what is actually established.

## LIP slot-write, ideal form ([PR #55](https://github.com/szl-holdings/szl-verified-frontier/pull/55))

Lean 4 + Mathlib idealization of the AI-Mindmeld `interp_v1` write rule (axiom-clean: `propext, Classical.choice, Quot.sound`, no `sorryAx`), Rust reference/fused/f32 mirrors differentially tested 41/41 against the Python oracle, and an independent Salad container verification lane with published campaign receipts.

## Certified unique-solution puzzles ([PR #56](https://github.com/szl-holdings/szl-verified-frontier/pull/56))

A fail-closed acceptance harness for certified unique-solution puzzle generation, absorbing the "Fair but hard" protocol into the governed estate. Merged at f94b917 on the owner's word; post-merge tests 16/16, 73/73, selftest and smoke all green.

## Honesty notes

- The f32 mirror deviates from the f64 oracle by a measured ≤ 1.7e-07 (disclosed, not hidden).
- Upstream claims that fail under scrutiny are recorded, not repeated.
- This file is the detail page behind the compact front-door pointer; the 430-word front-door budget is preserved by trimming, not by raising the budget.
