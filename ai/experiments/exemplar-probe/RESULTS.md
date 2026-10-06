# Exemplar search, Phase 0: FAILED (6 Oct 2026)

Script: `probe.py`. Full table: `run1/summary.md`. Raw: `run1/results.json`.
Pass rule (docs/FEATURE_SCOPE_EXEMPLAR_SEARCH.md): on a class where gv5 is weak, 3
exemplars find more objects in the first 100 matches than gv5 pre-labels, with at
most half wrong. **No encoder passes on any pool.**

## Headline: 3 exemplars, first 100 matches, mean of 5 repeats

Centre hits (the match lands on a real object) / wrong, best encoder per pool:

| Pool | gv5 pre-labels | Best exemplar search | Encoder |
|---|---|---|---|
| KLSG ships (never in training) | **93** / 7 | 38 / 62 | DINOv2 + 5 rejects |
| debris (test) | **100** / 0 | 46 / 54 | gv5 P4 features |
| ghost_pot (test) | **77** / 23 | 58 / 42 | gv5 P4 features |
| wreck (test) | **73** / 27 | 29 / 71 | DINOv2 + 5 rejects |
| plane (test, 6 boxes) | 2.8 of 6 / 3 wrong | 5.6 of 6 / 24 wrong | DINOv2 |

Box hits (IoU ≥ 0.5, accept in one click) are worse still for search: at most 23
of 100, against gv5's 50-96.

## What it means

- **gv5 pre-labels win everywhere, including on data it never saw.** KLSG was the
  case exemplar search was meant for: gv5 finds 59% of those ships, so the gap
  looked like room to win. Ranked by confidence, though, its first 100 boxes are
  93% right, and a similarity search manages 38%. The ships gv5 misses are not the
  ones a general-purpose encoder finds instead.
- **Plane is the only pool where search finds more**, but with 6 objects in the
  pool and 24 of 30 matches wrong, it is not evidence of anything.
- **Encoders, ranked:** DINOv2 and gv5's own P4 features are about level; SAM2's
  encoder is worst (it is built for outlines, not likeness) and 8x slower than
  gv5 (184 vs 23 ms/frame). gv5 P3 collapses on pots and wrecks.
- **Simulated rejections help unevenly:** wreck 12 → 29 hits with DINOv2, but
  pots 58 → 13 with gv5 P4, because rejecting seabed near pots also pushes away
  the pots. One fixed weight (0.5) for rejections is not safe.

## Caveats, and why they don't change the verdict

- No multi-scale search, a mean-pooled prototype, one rejection weight. Tuning
  those could add points, but the gap is 2-3x on KLSG, wreck and debris.
- Test pools are gv5's own distribution (except KLSG), which favours gv5. KLSG
  removes that advantage, and gv5 still wins 93 to 38.
- Each pool is half empty seabed from the same sources, so a method could not win
  by recognising a source's look.

## Decision

Stop exemplar search here, as the scope's pass rule says. To make pre-labels more
accurate, **retrain in rounds** on the labeller's accepted and corrected boxes
(active learning, in the reviewed-learning design). One more probe could change
this: a plane pool with real numbers (dozens of planes), if one is ever labelled.
