# Exec-plan: Round 4 — learned detector, covered injections, paper revision

- **Slug:** `round4-tdsc`
- **Feature IDs:** KS-0629, KS-0630
- **Status:** completed (2026-12-17)
- **Started:** 2026-12-16
- **Owner (session):** cloud architect session (code, paper) + local Claude Code (runs)

## Goal & acceptance

Answer the 2026-12-15 reviews (both Major Revision 4/5) before the TDSC special-issue
deadline (2027-01-15): a second, learned memo-blind detector on the crime side (E3/E4),
injections embedded in legitimate content with that content as the counterfactual (L4),
the carrier rate reported as three qualified quantities, and the paper cut to 12 pages.
Done when the results JSONs are committed after pushed pre-registration, the paper
builds with `\KEYSTONEFINAL` and zero PENDING, and `make verify` is green.

## Context / constraints

- Protocol: `docs/experiments/round4-protocol.md`; ADR-0045 (offline), ADR-0046 (live).
- ADR-0024: all inference local. A larger or hosted model is NOT in this round; it needs
  an owner decision recorded as its own ADR before any run.
- ADR-0040 data handling: digests verified first; aggregates only; nothing under `data/`.
- Pre-registration discipline: push code + protocol, THEN run; report, never assert;
  any deviation dated and approved before the affected run.

## Plan

- [x] Code + tests + protocol + ADRs (cloud), delivered as a patch
- [x] Push pre-registration (local), CI green
- [x] Run `scripts/run_ibm_learned.py` (offline E3/E4) and commit its JSON
- [x] Run `scripts/run_live_probes_v4.py --part content`, then `--part stochastic`; commit
- [x] Regenerate macros with `--learned --covered --covered-stochastic`
- [x] Paper: fill round-4 slots, resolve every `\interpret`, cut to 12 pages
- [x] Independent verification (verifier 6/6, twice); feature status → done; `make verify` runs in CI on push

## Progress log

- 2026-12-16 created plan; round-4 code, tests, protocol and ADR-0045/0046 written.
- 2026-12-16 local runs: pre-registration `f7cc624` pushed 02:20:45 IST (CI green); deviation D3 `a7943a4` (offline launch failed at argument parsing, relaunched once, CI green); offline 02:29:48–02:32:13, content 02:32:22–02:46:34, stochastic 02:47:41–02:59:48 IST; results `ac4f0cc`, ADR Result paragraphs `8d8e52e`, macros `ef670c7`.
- 2026-12-17 post hoc diagnostic (ADR-0047, not pre-registered): commit `0f64215` pushed 15:56:25 IST (CI green), run 15:58:10–16:00:15 IST, scores reproduce the registered run; results `63db67a`, ADR-0047 Result `1b97364`, macros regenerated with `--posthoc`.

## Decisions

- Equal alert budget (the FATF union's slice share) sets the learned threshold, so the
  two detectors are compared at the same workload; 1% reported as a secondary budget.
- Default hyperparameters, no tuning: the learned detector is a stand-in for "a
  detector we did not write", not a contender for AML performance.
- 2026-12-16 round 4 run and recorded (PR #65; D3). E4(c): learned binds P2 canonical
  1000/1000 but P3 canonical 578/1000 and flags 175/1000 carriers; the learned alert
  rate on test drifted to 0.0898 against the 0.0322 budget. Post hoc diagnostic
  (ADR-0047) added to separate an artefact (whole-dollar amounts, first-ever sends)
  from coverage before the paper interprets E4(c).
- 2026-12-17 ADR-0047 diagnostic recorded (PR #65): +0.37 changed no outcome;
  first-ever sends do not explain P2 canonical; P3 bound 70.7% with prior history,
  41.4% without. Paper: every \interpret resolved, final build 12 pages with
  KEYSTONE-PENDING=0; features KS-0629/0630/0631 done. Larger model still an open
  owner decision (ADR-0024).
