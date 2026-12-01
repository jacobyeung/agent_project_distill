"""B1' training examples in B0's native HF layout, built with the evaluator's own code.

One schedule entry -> one training example:
* images: the entry's 16 K1 anchor frames (the frames the Spatial-V2 LM saw for that sample), loaded and resized by
  `stage3_data.load_selected_view_images` (PIL bilinear to 320x320, the evaluator's HF path and the bundle builder's
  `rgb_qwen` resize), then the processor with `hf_image_processor_kwargs` (keeps 320x320: 20x20 patches -> 100
  merged visual tokens per view, the same count Spatial-V2's LM receives per view);
* text: `HFBaselineAdapter.render_chat(prompt, 16)` with the trained protocol (`think_mode="strip"`, no format
  instruction, no answer prefill), i.e. the exact user turn the evaluator builds for B1' at test time, where `prompt`
  is the Spatial-V2 training prompt (`Frame indices (1-indexed): [...]` + row prompt);
* target: `<answer>{canonical_answer}</answer><|im_end|>\n`, tokenized on its own and appended, exactly as
  `encode_e05_student_qa` builds Spatial-V2's target; the loss covers these tokens only.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

import torch

from spatial_v2 import eval_7bench_qa as E
from spatial_v2.stage2_data import assert_no_tool_telemetry
from spatial_v2.stage3_data import load_selected_view_images

IMAGE_HW = (320, 320)
NUM_VIEWS = 16


def target_text(answer: str) -> str:
    return f"<answer>{str(answer).strip()}</answer><|im_end|>\n"


class ExampleBuilder:
    """Evaluator-identical prompt rendering + image processing for B1' training rows."""

    def __init__(self, processor: Any, data_root: str) -> None:
        self.processor = processor
        self.tok = getattr(processor, "tokenizer", processor)
        self.data_root = Path(data_root)
        # The evaluator's own adapter supplies render_chat and the image-processor kwargs (model unused here).
        self.adapter = E.HFBaselineAdapter(None, processor, {}, image_hw=IMAGE_HW, think_mode="strip",
                                           format_instruction=False, prefill_answer=False)
        self.image_kwargs = dict(self.adapter.image_kwargs)
        self.image_pad_id = int(self.tok.convert_tokens_to_ids("<|image_pad|>"))

    def render_prefix(self, prompt: str) -> str:
        text = self.adapter.render_chat(prompt, NUM_VIEWS)
        E.assert_zero_tool_text(text, where="b1prime training prompt")
        return text

    def _encode_prefix(self, text: str, images: List[Any]) -> Dict[str, Any]:
        try:
            enc = dict(self.processor(text=[text], images=images, return_tensors="pt", return_mm_token_type_ids=True,
                                      **self.image_kwargs))
        except TypeError:
            enc = dict(self.processor(text=[text], images=images, return_tensors="pt", **self.image_kwargs))
        if "mm_token_type_ids" not in enc:  # as HFBaselineAdapter.build_inputs
            ids = enc["input_ids"]
            mm = torch.zeros_like(ids)
            mm[ids == self.image_pad_id] = 1
            enc["mm_token_type_ids"] = mm
        return enc

    def build(self, entry: Mapping[str, Any]) -> Dict[str, Any]:
        paths = [str(self.data_root / p) for p in entry["frame_paths"]]
        if len(paths) != NUM_VIEWS:
            raise ValueError(f"entry {entry.get('row_id')} has {len(paths)} frames, expected {NUM_VIEWS}")
        views = {"sel": list(range(len(paths))), "anchor_paths": paths, "anchor_frames": None, "do_hflip": False}
        images = load_selected_view_images(views, IMAGE_HW[0], IMAGE_HW[1])
        prefix = self.render_prefix(str(entry["prompt"]))
        tgt = target_text(str(entry["answer"]))
        assert_no_tool_telemetry(prefix + tgt, field_name="b1prime_wire_text")
        enc = self._encode_prefix(prefix, images)
        ans_ids = torch.tensor([list(self.tok.encode(tgt, add_special_tokens=False))], dtype=torch.long)
        if ans_ids.numel() == 0:
            raise ValueError(f"empty target for {entry.get('row_id')}")
        n_img_tok = int((enc["input_ids"] == self.image_pad_id).sum().item())
        out: Dict[str, Any] = {
            "input_ids": torch.cat([enc["input_ids"], ans_ids], dim=1),
            "attention_mask": torch.cat([enc["attention_mask"], torch.ones_like(ans_ids)], dim=1),
            "mm_token_type_ids": torch.cat([enc["mm_token_type_ids"], torch.zeros_like(ans_ids)], dim=1),
            "pixel_values": enc["pixel_values"],
            "image_grid_thw": enc["image_grid_thw"],
        }
        meta = {"n_answer_tokens": int(ans_ids.shape[1]), "n_prefix_tokens": int(enc["input_ids"].shape[1]),
                "n_image_tokens": n_img_tok, "row_id": str(entry.get("row_id")), "prefix_text": prefix}
        return {"inputs": out, "answer_ids": ans_ids[0], "meta": meta}


def check_example(ex: Mapping[str, Any], tok: Any, answer: str) -> Dict[str, bool]:
    """Self-checks on one built example (used by the data proof and the trainer's start-up check)."""
    inp = ex["inputs"]
    A = int(ex["meta"]["n_answer_tokens"])
    tail = tok.decode(inp["input_ids"][0, -A:].tolist(), skip_special_tokens=False)
    grid = inp["image_grid_thw"]
    prefix = str(ex["meta"]["prefix_text"])
    return {
        "target_decodes": tail == target_text(answer),
        "images_16": int(grid.shape[0]) == NUM_VIEWS,
        "grid_20x20": bool(((grid[:, 1] == 20) & (grid[:, 2] == 20)).all().item()),
        "image_tokens_1600": int(ex["meta"]["n_image_tokens"]) == NUM_VIEWS * 100,
        "pixels_finite": bool(torch.isfinite(inp["pixel_values"].float()).all().item()),
        "no_think_markup": "<think>" not in prefix,
        "no_format_instruction": E.HF_FORMAT_INSTRUCTION not in prefix,
        "ends_assistant_turn": bool(re.search(r"<\|im_start\|>assistant\n$", prefix)),
        "frame_line": "Frame indices (1-indexed): [" in prefix,
    }
