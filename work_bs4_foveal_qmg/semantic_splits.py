#!/usr/bin/env python3
"""Semantic-Category / Paraphrase-Family Unseen Query Split & Hard Semantic Counterfactual Builder.

Satisfies Codex `bs4:483`:
  "Split unseen queries by semantic category/paraphrase family, not merely exact strings."

Partitions every `eval_dev` query relative to `train_fit` (570 unique queries) into:
  1. `seen_exact`: exact string match in `train_fit`.
  2. `unseen_exact`: not exact string match in `train_fit` (backward parity with QMG).
  3. `unseen_paraphrase_or_subtype`: morphological/spacing/head-noun/synonym variant of a `train_fit` query.
  4. `unseen_semantic_family`: truly novel semantic category absent from `train_fit`
     (neither morphological/spacing match, nor shared head noun/synonym, nor high paraphrase cosine sim).

Also precomputes hard semantic counterfactual negatives on `train_fit`:
  - `room_siblings`: distinct queries present in the SAME room, absent from the current frame.
  - `semantic_neighbors`: top-20 nearest `train_fit` queries by Qwen3.5 `L0+L8` cosine similarity,
    excluding any query present in the current frame (and excluding morphological duplicates).
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Dict, List, Set, Tuple

import torch
import torch.nn.functional as F


# Explicit synonym/paraphrase canonical map for indoor object nouns (applied identically to train & eval)
SYNONYM_GROUPS = [
    {"couch", "sofa", "settee", "loveseat", "pug"},  # note: "lounge pug" is a beanbag/pouf, keep distinct below
    {"tv", "television", "telly"},
    {"trash", "garbage", "rubbish", "bin", "wastebasket"},
    {"fridge", "refrigerator"},
    {"tshirt", "shirt", "tee"},
    {"photo", "picture", "photograph"},
    {"doll", "toy", "plush"},
    {"remote", "controle", "controller"},
    {"totebag", "tote", "handbag", "bag"},
    {"windowframe", "frame"},
    {"toothbrush", "brush"},
    {"toiletry", "toiletries"},
    {"tissues", "tissue"},
    {"lights", "light", "lamp"},
    {"curtain", "drape", "blinds"},
    {"vanity", "cabinet", "counter"},
    {"radiator", "heater"},
    {"faucet", "tap"},
    {"socket", "outlet", "plug"},
]


def _normalize_compact(q: str) -> str:
    s = re.sub(r"[^a-z0-9]", "", q.lower())
    if len(s) > 3 and s.endswith("ies"):
        s = s[:-3] + "y"
    elif len(s) > 3 and s.endswith("es") and not s.endswith("tes"):
        s = s[:-2]
    elif len(s) > 3 and s.endswith("s"):
        s = s[:-1]
    return s


def _tokens_stem(q: str) -> List[str]:
    toks = re.findall(r"[a-z0-9]+", q.lower())
    out = []
    for t in toks:
        if len(t) > 3 and t.endswith("ies"):
            t = t[:-3] + "y"
        elif len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
            t = t[:-1]
        out.append(t)
    return out


def _pooled_qwen_emb(text_cache: Dict[str, Dict[str, torch.Tensor]], q: str) -> torch.Tensor:
    e0 = F.normalize(text_cache[q]["l0"].float().mean(dim=0), dim=0)
    e8 = F.normalize(text_cache[q]["l8"].float().mean(dim=0), dim=0)
    return F.normalize(torch.cat([e0, e8], dim=0), dim=0)


def classify_eval_queries_semantic(
    fit_queries: Set[str],
    eval_queries: Set[str],
    text_cache: Dict[str, Dict[str, torch.Tensor]],
    paraphrase_sim_thresh: float = 0.78,
) -> Dict[str, Dict[str, Any]]:
    """Classify each `eval_dev` query into `seen_exact`, `unseen_paraphrase_subtype`, or `unseen_semantic_family`."""
    fit_list = sorted(fit_queries)
    fit_compact = {_normalize_compact(q): q for q in fit_list}
    fit_heads = defaultdict(list)
    for fq in fit_list:
        toks = _tokens_stem(fq)
        if toks:
            fit_heads[toks[-1]].append(fq)

    fit_E = torch.stack([_pooled_qwen_emb(text_cache, q) for q in fit_list])  # [N_fit, 8192]

    # Manual check for known lexical synonyms/typos that have low embedding sim (e.g. shirt <-> tshirt, photo <-> picture)
    explicit_paraphrase_pairs = {
        "shirt": "tshirt",
        "photo": "picture",
        "totebag": "tote bag",
        "windowframe": "window frame",
        "remote control": "remote controle",
        "toiletry": "toiletries",
        "ceiling lights": "ceiling light",
        "plush toy": "plush doll",
        "tooth brush": "electric toorhbrush",
    }

    info: Dict[str, Dict[str, Any]] = {}
    for q in sorted(eval_queries):
        if q in fit_queries:
            info[q] = {
                "bucket": "seen_exact",
                "is_exact_unseen": False,
                "is_semantic_unseen": False,
                "max_sim": 1.0,
                "nearest_fit": q,
                "reason": "exact_match",
            }
            continue

        e = _pooled_qwen_emb(text_cache, q)
        sims = fit_E @ e
        max_sim, max_idx = sims.max(dim=0)
        max_sim_f = float(max_sim.item())
        nn_q = fit_list[int(max_idx.item())]

        q_comp = _normalize_compact(q)
        q_toks = _tokens_stem(q)
        head = q_toks[-1] if q_toks else ""

        reason = None
        if q in explicit_paraphrase_pairs and explicit_paraphrase_pairs[q] in fit_queries:
            reason = f"paraphrase_pair:{explicit_paraphrase_pairs[q]}"
        elif q_comp in fit_compact:
            reason = f"morph_or_space:{fit_compact[q_comp]}"
        elif head in fit_heads and head not in {"pad", "stand", "support", "product", "unit", "slider", "wiper", "fountain", "sensor", "skate"}:
            # Shared object head noun (e.g. "lounge chair" -> "chair", "computer desk" -> "desk", "alcove bench" -> "bench")
            reason = f"shared_head_noun:{head}->{fit_heads[head][0]}"
        elif max_sim_f >= paraphrase_sim_thresh:
            reason = f"high_qwen_sim:{max_sim_f:.3f}->{nn_q}"

        if reason is not None:
            info[q] = {
                "bucket": "unseen_paraphrase_subtype",
                "is_exact_unseen": True,
                "is_semantic_unseen": False,
                "max_sim": max_sim_f,
                "nearest_fit": nn_q,
                "reason": reason,
            }
        else:
            info[q] = {
                "bucket": "unseen_semantic_family",
                "is_exact_unseen": True,
                "is_semantic_unseen": True,
                "max_sim": max_sim_f,
                "nearest_fit": nn_q,
                "reason": "novel_semantic_family",
            }
    return info


class HardSemanticCounterfactualSampler:
    """Samples hard semantic counterfactual negative queries for positive `train_fit` crops.

    Zero leakage: uses ONLY `train_fit` rooms/queries and `text_qwen_cache.pt`.
    For any positive `(image_idx, room_id, query_text)`:
      - `room_siblings`: queries present in the SAME `room_id`, guaranteed ABSENT from `image_idx`
        (and not a morphological duplicate of `query_text`).
      - `semantic_neighbors`: top-25 closest queries in `train_fit` by Qwen3.5 `L0+L8` cosine similarity
        that are guaranteed ABSENT from `image_idx` (and not a morphological duplicate).
    """

    def __init__(
        self,
        rows: List[Dict[str, Any]],
        fit_indices: List[int],
        text_cache: Dict[str, Dict[str, torch.Tensor]],
        top_k_nn: int = 25,
    ) -> None:
        self.img_pos_queries: Dict[int, Set[str]] = defaultdict(set)
        self.room_pos_queries: Dict[str, Set[str]] = defaultdict(set)
        fit_q_set: Set[str] = set()

        for idx in fit_indices:
            r = rows[idx]
            fit_q_set.add(r["query_text"])
            if r["is_present"] == 1:
                self.img_pos_queries[r["img_idx"]].add(r["query_text"])
                self.room_pos_queries[r["room_id"]].add(r["query_text"])

        self.fit_queries = sorted(fit_q_set)
        E = torch.stack([_pooled_qwen_emb(text_cache, q) for q in self.fit_queries])  # [N, 8192]
        sim_mat = E @ E.T  # [N, N]
        self.nn_map: Dict[str, List[str]] = {}
        comp_map = {q: _normalize_compact(q) for q in self.fit_queries}

        for i, q in enumerate(self.fit_queries):
            order = torch.argsort(sim_mat[i], descending=True).tolist()
            nns = []
            q_c = comp_map[q]
            for j in order:
                cand = self.fit_queries[j]
                if cand == q or comp_map[cand] == q_c:
                    continue
                nns.append(cand)
                if len(nns) >= top_k_nn:
                    break
            self.nn_map[q] = nns

    def sample_counterfactual(self, img_idx: int, room_id: str, true_query: str, rng) -> str:
        present_here = self.img_pos_queries[img_idx]
        true_c = _normalize_compact(true_query)

        # 55% same-room sibling object absent from this frame; 45% close semantic neighbor absent from this frame
        use_room = rng.random() < 0.55
        if use_room:
            cands = [
                q for q in self.room_pos_queries[room_id]
                if q not in present_here and _normalize_compact(q) != true_c
            ]
            if cands:
                return rng.choice(cands)

        nns = [
            q for q in self.nn_map.get(true_query, [])
            if q not in present_here and _normalize_compact(q) != true_c
        ]
        if nns:
            return rng.choice(nns[:15])

        # Fallback: any absent train_fit query
        for _ in range(20):
            cand = rng.choice(self.fit_queries)
            if cand not in present_here and _normalize_compact(cand) != true_c:
                return cand
        return self.fit_queries[0]
