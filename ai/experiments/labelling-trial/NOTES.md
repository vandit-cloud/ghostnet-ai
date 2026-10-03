# Labelling trial: hand vs model-assisted (4 Oct 2026)

Staged by `scripts/stage_labelling_trial.py`, scored by `scripts/score_labelling_trial.py`
(beta DB `ghostnet_beta`). One labeller (Vandit). TRAIN-split frames only, real sonar only
(no GHOSTNET-SYNTH, no SONARDETECT), one frame per original, class-matched sets of 25:
7 wreck, 7 ghost_pot, 4 debris (SubPipe), 3 ghost_net, 2 plane, 2 empty.

Scoring rules (fixed before the numbers): first save per frame = time, last save =
accuracy; boxes matched one-to-one to the expert labels at IoU >= 0.5 with the class
agreeing; nets compared as "expert net box has >= 1% painted pixels".

## Sets

- **A (by hand):** valid. 23/25 saved (2 pipe frames never saved).
- **B (with tool):** INVALID, excluded. `sam_autofill()` still raised, so 13/13
  wreck clicks returned 501 and 15/24 frames were saved with no boxes. Kept for
  the record; survey renamed "BROKEN run".
- **C (with tool, re-run):** valid. 24/25 saved, fresh frames (no original from A
  or B), temporary autofill rule `score >= 0.7 and mask_area_frac < 0.5`.

## Result (A vs C)

| | A by hand | C with tool |
|---|---|---|
| total time | 17.1 min | 17.4 min |
| median s / frame | 20.5 | 37.5 |
| boxes matching an expert box | 8 | 24 |
| box recall / precision | 0.235 / 0.235 | 0.571 / 0.511 |
| mean IoU of matches | 0.69 | 0.80 |
| **s per correct box** | **~128** | **~44** |

**About 3x more expert-agreeing boxes per minute with the tool, and tighter boxes.**
Per frame the tool side is SLOWER -- more got labelled per frame -- so time per frame
is the wrong metric; time per correct label is the right one.

Where the gain came from: accepting model pre-labels (4/4 pipes, most wrecks and
pots), not SAM clicks.

## Caveats (state them with the number)

1. One labeller, ~24 frames per side; C was done after A (practice effect).
2. Part of A's low accuracy is procedure, not speed: two pipe frames painted with
   the net brush, two left unsaved.
3. GhostVision pot labels are known to omit pots, so pot "false positives" on both
   sides are partly real pots. Pot accuracy understates both sides.
4. Every net in C was the U-Net outline accepted untouched, and on one POT frame 7
   U-Net net outlines were accepted (likely via the accept-all key). Untouched
   model outputs must not flow into training unchecked -- the export flags them.
