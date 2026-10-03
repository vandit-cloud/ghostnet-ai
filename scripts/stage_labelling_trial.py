"""Pick 50 frames for the hand-vs-tool labelling trial and load them into the BETA app.

    python scripts/stage_labelling_trial.py              # pick + upload to http://127.0.0.1:8001
    python scripts/stage_labelling_trial.py --dry-run    # pick only, print the plan

Why these frames
----------------
* TRAIN split only. The frozen test split must never be labelled through a
  tool whose output may later feed training. Train frames already carry
  ground truth, so the trial also yields a free QUALITY check: your boxes
  can be scored against the existing labels afterwards (manifest keeps them).
* Real sonar only: no GHOSTNET-SYNTH (synthetic nets) and no SONARDETECT
  (14 of 70 of its frames are slides/screenshots).
* Every class, plus a few EMPTY frames -- real labelling includes deciding a
  frame has nothing in it, and that decision takes time too.
* One frame per original image (GhostVision ships up to 12 copies of each).

Two surveys of 25, matched class-for-class, so neither side gets the easy
frames:
    "Trial A - by hand (25)"   label in By-hand mode
    "Trial B - with tool (25)" label in With-tool mode

Add one more class-matched set of 25 later (e.g. a re-run of the tool side):

    python scripts/stage_labelling_trial.py --add-set C --title "Trial C - with tool (25)"

It excludes every ORIGINAL already in the manifest (not just the same file),
uses its own seed, and appends the set to the manifest.

Writes ai/experiments/labelling-trial/manifest.json (file names, class mix,
ground-truth boxes, which survey each went to, and the uploaded file ids).
"""

from __future__ import annotations

import argparse
import json
import random
from collections import defaultdict
from pathlib import Path

DATA = Path("E:/New folder/ai/data/processed/train")
OUT = Path(__file__).resolve().parents[1] / "ai" / "experiments" / "labelling-trial"
API = "http://127.0.0.1:8001/api/v1"
NAMES = {0: "wreck", 1: "plane", 2: "debris", 3: "ghost_pot", 4: "ghost_net"}
SEED = 20261004

# bucket -> (how many, which sources it may come from)
PLAN = {
    "wreck": (14, ("AI4SHIPWRECKS", "SCTD")),
    "ghost_pot": (14, ("GHOSTVISION",)),
    "debris": (8, ("SUBPIPE",)),
    "ghost_net": (6, ("GHOSTNET-HAND",)),
    "plane": (4, ("PLANE-HAND", "SCTD")),
    "empty": (4, ("CHINA-OFFSHORE", "AI4SHIPWRECKS")),
}


def original_key(stem: str) -> str:
    """Frames sharing this key are copies or neighbours of one original."""
    src, _, rest = stem.partition("__")
    if src == "GHOSTVISION":
        return src + rest.split(".rf.")[0]
    if src in ("AI4SHIPWRECKS", "SUBPIPE"):
        return src + rest.split("__")[0]  # one survey line / one ping block
    return stem


def read_labels(lf: Path) -> list[tuple[int, list[float]]]:
    rows = []
    for line in lf.read_text().splitlines():
        p = line.split()
        if len(p) >= 5:
            rows.append((int(p[0]), [float(v) for v in p[1:5]]))
    return rows


def pick(seed: int = SEED, plan: dict | None = None, exclude: set[str] | None = None) -> dict[str, list[dict]]:
    """Pick frames per bucket. Returns {bucket: frames}; no A/B split."""
    plan = plan or PLAN
    exclude = exclude or set()
    rng = random.Random(seed)
    images = {p.stem: p for p in (DATA / "images").iterdir()}
    pools: dict[str, list] = defaultdict(list)
    for lf in sorted((DATA / "labels").glob("*.txt")):
        src = lf.stem.split("__")[0]
        rows = read_labels(lf)
        classes = {NAMES[c] for c, _ in rows}
        if not rows:
            bucket = "empty"
        elif len(classes) == 1:
            bucket = next(iter(classes))
        else:
            continue  # mixed-class frames would blur the per-class timing
        if bucket in plan and src in plan[bucket][1] and lf.stem in images:
            pools[bucket].append((lf.stem, rows))

    chosen: dict[str, list[dict]] = {}
    for bucket, (n, _) in plan.items():
        pool = pools[bucket]
        rng.shuffle(pool)
        seen, picked = set(exclude), []
        for stem, rows in pool:
            key = original_key(stem)
            if key in seen:
                continue
            seen.add(key)
            picked.append({"stem": stem, "image": str(images[stem]), "bucket": bucket,
                           "gt_yolo": [{"class": NAMES[c], "cxcywh": b} for c, b in rows]})
            if len(picked) == n:
                break
        if len(picked) < n:
            raise SystemExit(f"only {len(picked)} distinct {bucket} frames, wanted {n}")
        chosen[bucket] = picked
    return chosen


def split_ab(chosen: dict[str, list[dict]]) -> dict[str, list[dict]]:
    rng = random.Random(SEED)
    # Alternate within each bucket so A and B get the same class mix.
    split = {"A": [], "B": []}
    for bucket, frames in chosen.items():
        for i, f in enumerate(frames):
            f["trial_set"] = "A" if i % 2 == 0 else "B"
            split[f["trial_set"]].append(f)
    for frames in split.values():
        rng.shuffle(frames)  # interleave classes; order of upload ~ order in the list
    return split


def upload(split: dict[str, list[dict]], username: str, password: str, titles: dict[str, str] | None = None) -> None:
    import requests

    tok = requests.post(f"{API}/auth/login", json={"username": username, "password": password}, timeout=30)
    tok.raise_for_status()
    h = {"Authorization": f"Bearer {tok.json()['access_token']}"}
    titles = titles or {"A": "Trial A - by hand (25)", "B": "Trial B - with tool (25)"}
    for key, frames in split.items():
        s = requests.post(f"{API}/surveys", headers=h, timeout=30,
                          json={"name": titles[key], "source": "labelling-trial", "sonar_type": "side-scan"})
        s.raise_for_status()
        survey_id = s.json()["id"]
        for f in frames:
            with open(f["image"], "rb") as fh:
                r = requests.post(f"{API}/surveys/{survey_id}/files", headers=h, timeout=60,
                                  files={"file": (Path(f["image"]).name, fh)})
            r.raise_for_status()
            f["survey_id"] = survey_id
            f["survey_file_id"] = r.json()["id"]
        print(f"  {titles[key]}: {len(frames)} frames -> survey {survey_id}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--username", default="operator")
    ap.add_argument("--password", default="operator123")
    ap.add_argument("--add-set", default=None, help="append ONE new class-matched set of 25 under this key")
    ap.add_argument("--title", default=None, help="survey name for --add-set")
    args = ap.parse_args()

    if args.add_set:
        manifest = json.loads((OUT / "manifest.json").read_text(encoding="utf-8"))
        if args.add_set in manifest["sets"]:
            raise SystemExit(f"set {args.add_set} already exists")
        used = {original_key(f["stem"]) for fs in manifest["sets"].values() for f in fs}
        half = {b: (n // 2, srcs) for b, (n, srcs) in PLAN.items()}
        chosen = pick(seed=SEED + len(manifest["sets"]), plan=half, exclude=used)
        frames = [dict(f, trial_set=args.add_set) for fs in chosen.values() for f in fs]
        random.Random(SEED + 99).shuffle(frames)
        mix = defaultdict(int)
        for f in frames:
            mix[f["bucket"]] += 1
        print(f"  set {args.add_set}: {len(frames)} frames  {dict(mix)}  (excluding {len(used)} used originals)")
        if args.dry_run:
            return 0
        title = args.title or f"Trial {args.add_set} (25)"
        upload({args.add_set: frames}, args.username, args.password, titles={args.add_set: title})
        manifest["sets"][args.add_set] = frames
        (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        print(f"  manifest updated: {OUT / 'manifest.json'}")
        return 0

    split = split_ab(pick())
    for key, frames in split.items():
        mix = defaultdict(int)
        for f in frames:
            mix[f["bucket"]] += 1
        print(f"  set {key}: {len(frames)} frames  {dict(mix)}")
    if args.dry_run:
        return 0

    upload(split, args.username, args.password)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "manifest.json").write_text(json.dumps({"seed": SEED, "plan": PLAN, "sets": split}, indent=2),
                                       encoding="utf-8")
    print(f"  manifest: {OUT / 'manifest.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
