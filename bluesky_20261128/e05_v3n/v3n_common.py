#!/usr/bin/env python3
"""E05 v3n shared constants: families, the factory's own new templates, hashing, option rendering.

Templates below are written for this factory; none is copied from, or tuned on, any evaluation benchmark.
"""
from __future__ import annotations

import hashlib
import re
from typing import Dict, List, Sequence

TARGET_PER_FAMILY = 464
LETTERS = "ABCD"
N_OPTIONS = 4
PER_CAPTURE_CAP_COMBINATORIAL = 24  # lowest-hash candidates kept per capture for combinatorial families

KEPT_V2_FAMILIES = (
    "metric_distance",
    "chiral_direction_toward",
    "chiral_direction_away",
    "relative_size_neighbor_guard",
    "camera_motion_forward",
    "camera_motion_reversed",
    "ego_polar_out_of_view_cam_k",
    "multi_instance_disambig",
)
DROPPED_V2_FAMILIES = ("large_set_count_ge5", "small_object_size_lt30cm")
NATURAL_FAMILIES = ("count_natural", "object_size_natural")
MC_FAMILIES = ("mc_rel_direction", "mc_rel_distance", "mc_appearance_order", "mc_relative_size", "mc_camera_motion")
NEW_FAMILIES = NATURAL_FAMILIES + MC_FAMILIES

# Telemetry patterns the Stage-3 loader rejects (stage2_data._TOOL_TELEMETRY_RE subset relevant to free text)
TELEMETRY_TOKEN_RE = re.compile(r"\bs\d{2,}\b|\bf\d{1,2}\b", re.IGNORECASE)


def sha256_hex(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def hash_int(s: str) -> int:
    return int(sha256_hex(s)[:16], 16)


def slug(canonical: str) -> str:
    return canonical.replace("/", "_")


def render_mc_prompt(question: str, options: Sequence[str]) -> str:
    """Render options exactly as the Stage-3 evaluator does: question + "\\nA. ...\\nB. ..."."""
    return question + "\n" + "\n".join(f"{LETTERS[i]}. {o}" for i, o in enumerate(options))


# --- New templates (factory's own wording) ---------------------------------------------------------
TEMPLATES: Dict[str, List[str]] = {
    "mc_rel_direction": [
        "Imagine standing at the {a} and facing the {b}. Where is the {c} relative to you?",
        "You are positioned at the {a}, looking straight at the {b}. In which direction does the {c} lie?",
        "From the {a}, with your heading pointed at the {b}, which sector contains the {c}?",
        "Picture yourself at the {a}, turned to face the {b}. Which way is the {c}?",
        "Standing by the {a} and oriented toward the {b}, where would you find the {c}?",
        "Take the {a} as your position and the {b} as straight ahead. Where is the {c}?",
    ],
    "mc_rel_distance_closest": [
        "Measured between nearest surfaces, which of these objects is closest to the {r}?",
        "Which object listed below lies nearest to the {r}?",
        "Of the following objects, which one has the smallest gap to the {r}?",
        "Which of these is physically closest to the {r} in the room?",
        "Considering 3D distances in the room, which object is nearest the {r}?",
        "Pick the object with the shortest separation from the {r}.",
    ],
    "mc_rel_distance_farthest": [
        "Measured between nearest surfaces, which of these objects is farthest from the {r}?",
        "Which object listed below lies farthest from the {r}?",
        "Of the following objects, which one has the largest gap to the {r}?",
        "Which of these is physically farthest from the {r} in the room?",
        "Considering 3D distances in the room, which object is most distant from the {r}?",
        "Pick the object with the longest separation from the {r}.",
    ],
    "mc_appearance_order": [
        "In what order do these objects first come into view in the video?",
        "Which sequence lists the objects in the order they first appear?",
        "As the camera moves through the room, which order matches when each object is first seen?",
        "Which option gives the correct order of first appearance?",
        "Order these objects by the moment each first becomes visible. Which sequence is right?",
        "Which listing follows the order in which the objects are first shown?",
    ],
    "mc_relative_size_largest": [
        "Which of these objects is the largest along its longest side?",
        "Comparing the longest 3D dimension of each object, which one is the biggest?",
        "Which listed object has the greatest maximum extent in real 3D space?",
        "Ignoring how big things look in the image, which object is physically the largest?",
        "Which of the following objects spans the most along its longest edge?",
        "Pick the object with the largest real-world size.",
    ],
    "mc_relative_size_smallest": [
        "Which of these objects is the smallest along its longest side?",
        "Comparing the longest 3D dimension of each object, which one is the smallest?",
        "Which listed object has the shortest maximum extent in real 3D space?",
        "Ignoring how big things look in the image, which object is physically the smallest?",
        "Which of the following objects spans the least along its longest edge?",
        "Pick the object with the smallest real-world size.",
    ],
    "mc_camera_translation": [
        "Between frame {t0} and frame {t1}, in which direction did the camera move, relative to the way it faced at frame {t0}?",
        "From frame {t0} to frame {t1}, which way did the camera travel with respect to its heading at frame {t0}?",
        "Taking the camera's facing direction at frame {t0} as forward, where did it move by frame {t1}?",
        "Relative to its own heading at frame {t0}, which direction best describes the camera's movement to frame {t1}?",
        "How did the camera's position change from frame {t0} to frame {t1}, judged from its orientation at frame {t0}?",
        "Which direction did the camera shift between frame {t0} and frame {t1}, using its view at frame {t0} as reference?",
    ],
    "mc_camera_turn": [
        "Between frame {t0} and frame {t1}, how did the camera's heading turn?",
        "From frame {t0} to frame {t1}, which option best describes the change in the camera's facing direction?",
        "How much and which way did the camera rotate horizontally from frame {t0} to frame {t1}?",
        "Comparing frame {t0} with frame {t1}, how did the direction the camera faces change?",
        "Which describes the camera's horizontal turn between frame {t0} and frame {t1}?",
        "From frame {t0} to frame {t1}, the camera turned in which way and by roughly how much?",
    ],
}

DIRECTION_FRAMES = {
    # name: (sector labels, boundary angles deg); bearing: 0 = ahead, + = right (factory ego_polar convention)
    "quadrant": (("front", "right", "back", "left"), (-135.0, -45.0, 45.0, 135.0)),
    "diagonal": (("front-left", "front-right", "back-left", "back-right"), (-180.0, -90.0, 0.0, 90.0)),
}
TRANSLATION_OPTIONS = ("forward", "backward", "left", "right")
TURN_OPTIONS = (
    "turned left by less than 90 degrees",
    "turned left by more than 90 degrees",
    "turned right by less than 90 degrees",
    "turned right by more than 90 degrees",
)


def angular_margin(angle_deg: float, boundaries: Sequence[float]) -> float:
    return min(abs(((angle_deg - b + 180.0) % 360.0) - 180.0) for b in boundaries)


def quadrant_label(b: float) -> str:
    if -45.0 < b < 45.0:
        return "front"
    if 45.0 <= b < 135.0:
        return "right"
    if -135.0 < b <= -45.0:
        return "left"
    return "back"


def diagonal_label(b: float) -> str:
    if 0.0 <= b < 90.0:
        return "front-right"
    if 90.0 <= b <= 180.0:
        return "back-right"
    if -90.0 <= b < 0.0:
        return "front-left"
    return "back-left"


def translation_label(b: float) -> str:
    q = quadrant_label(b)
    return {"front": "forward", "back": "backward", "left": "left", "right": "right"}[q]


def turn_label(yaw_left_deg: float) -> str:
    """yaw_left_deg: + = left / counter-clockwise (factory camera_motion convention)."""
    if 0.0 < yaw_left_deg < 90.0:
        return TURN_OPTIONS[0]
    if yaw_left_deg >= 90.0:
        return TURN_OPTIONS[1]
    if -90.0 < yaw_left_deg <= 0.0:
        return TURN_OPTIONS[2]
    return TURN_OPTIONS[3]
