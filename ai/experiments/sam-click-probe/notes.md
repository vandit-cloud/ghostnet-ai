# SAM click-to-outline probe (3 Oct 2026)

`python ai/scripts/sam_click_probe.py --model <weight>`, beta branch
`beta/reviewed-learning`. Question: in a labelling screen, can a reviewer outline
an object with one click instead of drawing it? SAM was trained on photographs,
so this is measured on our own labels, not assumed.

Clicks are SIMULATED at the exact centre of each ground-truth box (or the most
interior point of each net polygon): an upper bound on what a real click gets.
Pass rules were fixed before any number was seen -- usable = IoU >= 0.5,
accept-as-is = IoU >= 0.7, and SAM must beat a click-centred box of the class's
median size ("stamp").

Frozen test split (wreck 836, ghost_pot 567, debris 629 boxes) plus all 425
ghost_net polygons over 73 chips.

## Result: usable (IoU >= 0.5)

| class      | MobileSAM | SAM2.1-t | SAM2.1-b | stamp baseline |
|------------|-----------|----------|----------|----------------|
| wreck      | 0.474     | **0.556**| 0.565    | 0.170          |
| ghost_pot  | 0.206     | 0.229    | 0.233    | **0.531**      |
| debris     | 0.251     | 0.186    | 0.308    | **0.534**      |
| ghost_net 1 click | 0.002 | 0.014 | 0.019   | --             |
| ghost_net 3 clicks| 0.016 | 0.059 | 0.042   | --             |

Seconds per image (RTX 3050, no embedding cache): 0.08 / 0.17 / 0.37.

## What it says

- **Wreck: SAM works, and it knows when.** SAM2.1-t, wrecks > 2% of frame:
  0.627 usable, 0.451 accept-as-is. SAM's own score sorts it: top third 0.81
  usable, bottom third 0.27 (SAM2.1-b: 0.82 / 0.31). So routing can be
  automatic -- high score pre-fills, low score asks for a hand box.
- **ghost_pot: a fixed-size "stamp" beats SAM 2:1.** Pots are near-uniform in
  size; SAM grabs the bright return or its shadow, not the labelled extent.
  In the 0.5-2% bucket (320 of 567 pots) stamp is 0.703 usable, SAM 0.06.
  SAM's score does not separate good from bad for pots (0.11-0.24 by tercile).
  Caveat: the stamp size here is the test split's own median; in the tool it
  must come from train.
- **debris: neither works.** Median debris box is 36% of the frame (debris
  comes from SONARDETECT; see `ai/experiments/sonardetect-review/`); SAM swallows
  the frame 18-59% of the time. Drag-a-box by hand.
- **ghost_net: SAM fails outright** -- confirmed visually, not a prompt bug
  (`debug_overlay.png`): one click gets one bead, three clicks get the whole
  frame (60-74% whole-frame rate). Real nets are dotted chains, the shape SAM
  understands least. Use the U-Net's mask as the pre-draw and correct it.
- **The "SAM is tight, labels are loose" margin was wrong.** One pot image
  suggested it; the val-fitted margin made pot and debris scores worse, not
  better. Kept in the report as a refuted hypothesis.
- SAM2.1-b buys ~1 point on wrecks at 2x the time. Use SAM2.1-t.

## Routing this implies for the labelling screen

| object        | tool                                   |
|---------------|----------------------------------------|
| wreck         | click -> SAM2.1-t; auto-fill if SAM score high, else reviewer adjusts |
| ghost_pot     | click -> stamp a standard pot box       |
| debris        | drag a box by hand                      |
| ghost_net     | U-Net pre-draw, reviewer erases/extends |
| anything the detector already found | pre-label, accept/reject |
