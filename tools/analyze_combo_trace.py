"""Summarize incoming LB+stick samples and the corresponding outgoing touch positions."""

import argparse
import json
import math
from pathlib import Path

from controller_mapper.model import Profile


def analyze(path: Path, profile: Profile):
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:  # a live buffered file can end mid-write
            continue
    samples = {row["sample"]: row for row in rows if row["kind"] == "sample"}
    combo = {index: row for index, row in samples.items() if "lb" in row["state"]["buttons"]
             and math.hypot(row["state"]["lx"], row["state"]["ly"]) > profile.deadzone}
    gaps = [b["t"]-a["t"] for a,b in zip(samples.values(),list(samples.values())[1:])]
    frames = [row for row in rows if row["kind"] == "frame" and row["sample"] in combo]
    left_positions = []
    for row in frames:
        for contact in row["contacts"]:
            if not contact["touching"]:
                continue
            u, v = contact["x"]/65535, contact["y"]/65535
            x,y = (v,1-u) if profile.orientation == "landscape-left" else (1-v,u) if profile.orientation == "landscape-right" else (u,v)
            if abs(x-profile.left_stick.center.x) <= profile.left_stick.radius.x+.001 and abs(y-profile.left_stick.center.y) <= profile.left_stick.radius.y+.001:
                left_positions.append({"sample": row["sample"], "t": row["t"], "identity": contact["identity"], "x": x, "y": y})
    moved = [p for p in left_positions if math.hypot(p["x"]-profile.left_stick.center.x,p["y"]-profile.left_stick.center.y) > .002]
    elapsed = max((r["t"] for r in samples.values()),default=0)
    return {
        "samples": len(samples), "elapsed_seconds": round(elapsed,3),
        "observed_sample_hz": round(len(samples)/elapsed,2) if elapsed else 0,
        "max_sample_gap_ms": round(max(gaps,default=0)*1000,2),
        "lb_and_stick_samples": len(combo), "frames_for_combination": len(frames),
        "left_contacts_for_combination": len(left_positions), "left_contacts_away_from_center": len(moved),
        "left_contact_identities": sorted({p["identity"] for p in left_positions}),
        "position_examples": moved[:2]+moved[-2:],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--profile", type=Path, default=Path("profiles/nba2k-allstar-mini6-controller-layout.json"))
    args = parser.parse_args()
    print(json.dumps(analyze(args.trace,Profile.load(args.profile)),indent=2))
