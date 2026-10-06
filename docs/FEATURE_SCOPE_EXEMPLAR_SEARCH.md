# Exemplar search ("find more like this"): scope

Status: **STOPPED at Phase 0 (6 Oct 2026): failed its pass rule.** gv5 pre-labels beat every encoder on every pool (KLSG 93 vs 38 hits in the first 100). See `ai/experiments/exemplar-probe/RESULTS.md`. Branch: `beta/reviewed-learning`.

## The problem it solves

Pre-labels come from gv5, so they can only box what gv5 already recognises.
On KLSG ships gv5 finds 59% and names only 50% as wreck. The objects it misses
are the ones most worth labelling, and pre-labels can't help with them.

Exemplar search goes around the detector. The labeller boxes one object, and the
tool finds regions across the dataset that look like it. That works for any
shape (an aircraft type, a debris kind, a ship seen from a new angle), and
nothing needs retraining.

## What the labeller sees

1. On the labelling screen, select a box you've already drawn and press
   **Find similar** (key `F`).
2. A **Matches** panel lists the best candidates across the survey, each a
   thumbnail with its similarity, ranked high to low.
3. For each match: **accept** (the box is added to that frame as `source=exemplar`),
   **reject**, or **adjust**, which opens the frame with the box ready to edit.
4. A rejection becomes a negative example, so the next search ranks things like
   it lower. Accepted matches can join the exemplar set (up to about 5).
5. Matches are suggestions and never auto-saved. A frame still counts as done
   only when its "frame complete" confirmation is ticked (the safeguard from the
   reviewed-learning design).

## How it works

```
import ─► encoder runs once per frame ─► feature map cached on disk
                                              │
exemplar box ─► pool features inside box ─► prototype vector
                (+ rotated / flipped copies)          │
                                              ▼
         cosine similarity at every location of every cached map
                                              │
             peaks above a threshold, non-max suppressed, ranked
                                              │
       box = exemplar size at the peak  (wreck: SAM click at the peak)
                                              ▼
                                       Matches panel
```

- **Rotation:** sonar ships lie at any heading, so the prototype set includes
  0/90/180/270° and flipped copies of the exemplar crop.
- **Scale:** search at 0.5x, 1x and 2x the exemplar size. Range changes how big
  the same object looks.
- **Negatives:** score = similarity to the positives minus similarity to the
  rejected matches.
- **Boxes:** pots and debris use the exemplar's size, centred on the peak.
  Wrecks reuse the SAM click already in `labelling_service.click()` to get a
  tight outline.

## The main unknown: which encoder

Nothing here is measured yet, and the encoder choice decides whether this works
at all. Phase 0 compares three:

| Encoder | Why it might work | Why it might not |
|---|---|---|
| gv5 neck features (already loaded) | Trained on sonar | Trained to tell our 5 classes apart; may lump together what it never learned, which is the case we need |
| SAM2.1-t image encoder (already in beta) | General-purpose; already loaded for clicks | Built for outlines, not for "same kind of object" |
| DINOv2 ViT-S/14 (new, ~85 MB, via timm) | Standard choice for similarity matching (used in Matcher and similar one-shot methods) | Trained on photos, not sonar; one more model to load |

## Phases and pass rules

**Phase 0: offline probe (half a day, no UI).** Script
`ai/experiments/exemplar-probe/`. For each encoder, on frames with ground truth:
- Frozen **test** split per class (wreck 836, debris 629, ghost_pot 567, plane 9),
  mixed with its empty-seabed frames so false matches have somewhere to appear.
- **KLSG** using your 181 hand labels, against frames from other sources as distractors.
- Exemplars: 1, 3 and 5 random labelled boxes, 5 repeats each.
- Measure **recall within the first 50 / 100 matches** (IoU ≥ 0.5 counts as found),
  and how many of the 50 are wrong.

**Pass rule:** for at least one class where gv5 is weak (debris, plane, or KLSG
wreck), a 3-exemplar search finds more of the remaining objects in its first 100
matches than gv5 pre-labels do, with at most half of those 100 wrong. If no encoder
passes, stop here. The answer is "retrain in rounds" (active learning) instead.

**Phase 1: backend (1–2 days).**
- Cache: `ai/ghostnet/exemplar.py` (encode, pool, search), with features stored
  per frame as fp16 `.npy` beside the frame image. Roughly 0.5–2 MB per frame,
  computed in the background at import.
- `POST /labelling/exemplar-search` with `{survey_id, exemplars:[{frame_id, box}],
  negatives:[...]}`, which returns ranked `{frame_id, box, similarity}`.
- `source=exemplar` added to the label sources. Export treats it like any other
  reviewed box.
- Tests: identical-crop recall, rotation invariance, a negative lowering a rank.

**Phase 2: UI (1–2 days).** Matches panel, `F` key, accept/reject/adjust,
exemplar set chips.

**Phase 3: measure on real use.** Run it on the first debris folder
(Marine-PULSE) and compare time per correct label with hand and pre-label
labelling, as in the 4 Oct trial (time per correct label, not per frame).

## Risks

- **Seabed texture matches seabed texture.** Ripples and rock look like
  "something" to a general encoder, and Klein's 37 rock alarms are the warning.
  Negatives and the threshold are the defence; Phase 0 measures how much they help.
- **Small objects at 1/14 or 1/16 feature resolution.** A pot is about 45 px in a
  640 frame, so 3 feature cells. Matching may need upsampled features for pots.
- **Accepting too readily.** Same risk as pre-labels, so it uses the same
  safeguards: nothing auto-saves, accept rate is tracked, and frames are spot-checked.
- **Not a detector.** It only proposes labels. Nothing it finds reaches a
  survey's alarm list.

## Decisions for Vandit

1. Run Phase 0 now, or after the debris folders are hand-started (the debris
   labels give it a second real test)?
2. Is DINOv2 acceptable as a new dependency (Apache-2.0 licence, ~85 MB download)?
