"""Validated Mixamo deltas and private, atomic custom pose storage."""
from __future__ import annotations

import math
import re
import threading
import time
import uuid
from pathlib import Path

from .settings import _read, _write

POSABLE_JOINTS = (
    "Hips", "Spine", "Spine2", "Neck", "Head",
    "LeftArm", "LeftForeArm", "LeftHand", "RightArm", "RightForeArm", "RightHand",
    "LeftUpLeg", "LeftLeg", "RightUpLeg", "RightLeg",
)
HAND_GRIPS = ("relaxed", "fist", "pointing", "open", "holding")


def _curl(fingers, thumb, index=None):
    return {"Thumb": thumb, "Index": index or fingers, "Middle": fingers,
            "Ring": fingers.copy(), "Pinky": fingers.copy()}


FINGER_CURLS = {
    "relaxed": _curl([18, 22, 15], [12, 10, 8]),
    "fist": _curl([78, 88, 72], [35, 45, 35]),
    "pointing": _curl([78, 88, 72], [30, 35, 25], [4, 4, 2]),
    "open": _curl([-4, -2, 0], [-8, -4, 0]),
    "holding": _curl([52, 58, 42], [28, 32, 22]),
}
_LOCK = threading.RLock()


def validate_bone_rotations(value) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("Expected joint rotations")
    result = {}
    for name, angles in value.items():
        if not isinstance(name, str):
            raise ValueError("Invalid joint")
        joint = re.sub(r"^mixamorig:?", "", name)
        if joint not in POSABLE_JOINTS or joint in result:
            raise ValueError("Unknown or repeated joint")
        if not isinstance(angles, list) or len(angles) != 3 or any(
                type(a) not in (int, float) or (type(a) is float and not math.isfinite(a))
                for a in angles):
            raise ValueError("Expected three finite angles")
        if any(not -180 <= a <= 180 for a in angles):
            raise ValueError("Joint angles must be between -180 and 180")
        result[joint] = [float(a) for a in angles]
    return result


def validate_hand_grips(value) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict) or any(
            k not in ("left", "right") or v not in HAND_GRIPS for k, v in value.items()):
        raise ValueError("Invalid hand grip")
    return value.copy()


def _slug(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", value):
        raise ValueError("Invalid pose identifier")
    return value


class PoseStore:
    def __init__(self, config_dir: Path):
        self.path = Path(config_dir) / "custom_poses.json"

    def list_poses(self) -> list[dict]:
        with _LOCK:
            if any(p.is_symlink() for p in self.path.parents):
                raise ValueError("Unsafe pose directory")
            rows = _read(self.path).get("poses", [])
            if not isinstance(rows, list) or len(rows) > 200 or not all(isinstance(r, dict) for r in rows):
                raise ValueError("Invalid pose data")
            return rows

    def save_pose(self, title: str, *, base_pose: str = "standing", bone_rotations: dict | None = None,
                  hand_grips: dict | None = None, pose_id: str | None = None) -> dict:
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 80 or not title.isprintable():
            raise ValueError("Use 1–80 printable characters")
        key = uuid.uuid4().hex if pose_id is None else _slug(pose_id)
        with _LOCK:
            rows = self.list_poses()
            idx = next((i for i, row in enumerate(rows) if row["id"] == key), len(rows))
            if idx >= 200:
                raise ValueError("Maximum of 200 poses")
            pose = dict(id=key, title=title.strip(), base_pose=_slug(base_pose),
                        bone_rotations=validate_bone_rotations(bone_rotations),
                        hand_grips=validate_hand_grips(hand_grips),
                        created_at=rows[idx]["created_at"] if idx < len(rows) else int(time.time()))
            rows[idx:idx + 1] = [pose]
            _write(self.path, {"poses": rows})
            return pose

    def delete_pose(self, pose_id: str) -> bool:
        key = _slug(pose_id)
        with _LOCK:
            rows = self.list_poses()
            remaining = [r for r in rows if r["id"] != key]
            if len(rows) == len(remaining):
                return False
            _write(self.path, {"poses": remaining})
            return True
