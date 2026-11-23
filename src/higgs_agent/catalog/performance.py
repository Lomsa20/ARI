"""Relative performance of GPUs and CPUs, matched to products by their titles.

config/performance.yaml holds a score per chip (PassMark G3D Mark for GPUs, CPU Mark for
CPUs; the baseline chip = 100; source and date at its top). This module finds the chip in
a product title ("MSI GeForce RTX 5060 Ti 16G Ventus" -> "GeForce RTX 5060 Ti 16GB") and
returns its score, so "best GPU under 2000 GEL" can mean the fastest one that money buys
(search/budget.py), not the cheapest.

Matching rules:
  - NVIDIA "RTX/GTX/GT 3-4 digits [Ti/Super]", AMD "RX 3-4 digits [XT/XTX/GRE]", Intel "Arc A/B
    3-digit"; Intel "Core i5-14400F", "Core Ultra 5 225F"; AMD "Ryzen 5 5600X",
    "Athlon Silver 3050U".
  - A VRAM variant is its own chip when the table has it (RTX 5060 Ti 8GB vs 16GB); else
    the base chip's score is used and flagged unsure.
  - Laptop chips are different chips: a GPU inside a laptop is "... Laptop GPU".

Pipeline position: catalog -> [search: budget-aware picking] -> agent.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import yaml

from higgs_agent.catalog.models import Product
from higgs_agent.config import ROOT

PERFORMANCE_FILE = ROOT / "config" / "performance.yaml"

# ----- Chip patterns (on the title, case-insensitive) -----
# 3 or 4 digits: "RTX 5060", "GTX 780", "GT 1030", "RX 580", "RX 9060 XT".
_NVIDIA = re.compile(
    r"\b(RTX|GTX|GT)\s*-?\s*(\d{3,4})(?:\s*(TI\s*SUPER|TI|SUPER))?\b", re.IGNORECASE
)
_AMD_GPU = re.compile(r"\bRX\s*-?\s*(\d{3,4})(?:\s*(XTX|XT|GRE))?\b", re.IGNORECASE)
_ARC = re.compile(r"\bARC\s*([AB]\d{3})\b", re.IGNORECASE)
_VRAM = re.compile(r"\b(\d{1,2})\s*G(?:B|D?6X?|\b)", re.IGNORECASE)  # "16GB", "16G", "8G6"
_INTEL_CORE = re.compile(r"\bI([3579])\s*-?\s*(\d{4,5})([A-Z]{0,3})\b", re.IGNORECASE)
_CORE_ULTRA = re.compile(r"\bULTRA\s*([579])\s*(\d{3})([A-Z]{0,2})\b", re.IGNORECASE)
_RYZEN = re.compile(
    r"\bRYZEN\s*([3579])\s*(?:PRO\s*)?(\d{4})(X3D|XT|X|GT|GE|G|F|U|HS|HX|H)?\b", re.IGNORECASE
)
_PENTIUM = re.compile(
    r"\b(PENTIUM GOLD|PENTIUM SILVER|PENTIUM|CELERON)\s+([GJN]\d{3,4}[A-Z]?)\b", re.IGNORECASE
)
_ATHLON = re.compile(r"\bATHLON\s+(SILVER|GOLD)?\s*(\d{3,4}[A-Z]{0,2})\b", re.IGNORECASE)


def gpu_chip(title: str, *, laptop: bool = False) -> tuple[str, str | None] | None:
    """(base chip, VRAM variant) named in a title, PassMark-style, or None.

    "ASUS Dual GeForce RTX 5060 Ti 16GB" -> ("GeForce RTX 5060 Ti", "GeForce RTX 5060 Ti
    16GB"). laptop=True: the laptop version ("GeForce RTX 4060 Laptop GPU").
    """
    title = _marks(title)
    vram = _VRAM.search(title.split("|")[0])
    if m := _NVIDIA.search(title):
        suffix = {"TI": " Ti", "SUPER": " SUPER", "TISUPER": " Ti SUPER"}.get(
            re.sub(r"\s", "", (m.group(3) or "").upper()), ""
        )
        base = f"GeForce {m.group(1).upper()} {m.group(2)}{suffix}"
    elif m := _AMD_GPU.search(title):
        base = f"Radeon RX {m.group(1)}" + (f" {m.group(2).upper()}" if m.group(2) else "")
    elif m := _ARC.search(title):
        base = f"Intel Arc {m.group(1).upper()}"
    else:
        return None
    if laptop:
        return f"{base} Laptop GPU", None
    variant = f"{base} {vram.group(1)}GB" if vram and 2 <= int(vram.group(1)) <= 32 else None
    return base, variant


def cpu_chip(title: str) -> str | None:
    """The processor named in a title, PassMark-style ("AMD Ryzen 5 5600X"), or None."""
    title = _marks(title)
    if m := _CORE_ULTRA.search(title):
        return f"Intel Core Ultra {m.group(1)} {m.group(2)}{m.group(3).upper()}"
    if m := _INTEL_CORE.search(title):
        return f"Intel Core i{m.group(1)}-{m.group(2)}{m.group(3).upper()}"
    if m := _RYZEN.search(title):
        return f"AMD Ryzen {m.group(1)} {m.group(2)}{(m.group(3) or '').upper()}"
    if m := _PENTIUM.search(title):
        return f"Intel {m.group(1).title()} {m.group(2).upper()}"
    if m := _ATHLON.search(title):
        tier = f"{m.group(1).capitalize()} " if m.group(1) else ""
        return f"AMD Athlon {tier}{m.group(2).upper()}"
    return None


def _marks(title: str) -> str:
    """The title without ® and ™, which split "RTX® 4090" from its number."""
    return title.replace("®", "").replace("™", "")


# ===== Scores =====
@dataclass(frozen=True)
class Score:
    """A product's chip and its relative score (baseline chip = 100)."""

    kind: str  # "gpu" or "cpu"
    chip: str  # PassMark-style chip name
    score: int
    unsure: bool  # matched by a near name (VRAM variant missing, ...) or flagged in the file


@cache
def load_scores(path: Path = PERFORMANCE_FILE) -> dict[str, dict]:
    """config/performance.yaml as {"gpu": {chip: entry}, "cpu": {chip: entry}}."""
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    return {"gpu": data.get("gpu") or {}, "cpu": data.get("cpu") or {}}


def score_of(product: Product, scores: dict[str, dict] | None = None) -> Score | None:
    """The product's chip score, for GPUs and CPUs (as parts); None for anything else,
    and for complete computers (a laptop or PC is not compared by one chip)."""
    scores = scores if scores is not None else load_scores()
    if product.category != "pc_components" or product.subcategory not in ("gpu", "cpu"):
        return None
    if product.subcategory == "gpu":
        found = gpu_chip(product.name)
        if not found:
            return None
        base, variant = found
        table = scores["gpu"]
        if variant and variant in table:  # the exact VRAM variant
            return _score("gpu", variant, table[variant], False)
        if base in table:
            # A VRAM variant the table doesn't have, while it has others: unsure.
            others = any(_is_variant(k, base) for k in table)
            return _score("gpu", base, table[base], bool(variant and others))
        if variant is None:  # no VRAM in the title but the table only has variants
            options = [k for k in table if _is_variant(k, base)]
            if options:  # the slower variant: don't oversell
                chip = min(options, key=lambda k: table[k]["score"])
                return _score("gpu", chip, table[chip], True)
        return None
    chip = cpu_chip(product.name)
    if chip and chip in scores["cpu"]:
        return _score("cpu", chip, scores["cpu"][chip], False)
    return None


def _is_variant(name: str, base: str) -> bool:
    """True for a VRAM variant of `base` ("GeForce RTX 5060 Ti 16GB" of "GeForce RTX 5060
    Ti"), not another chip that merely starts the same ("GeForce RTX 5060 Ti" of "... 5060")."""
    return re.fullmatch(re.escape(base) + r" \d{1,2}GB", name) is not None


def _score(kind: str, chip: str, entry: dict, unsure: bool) -> Score:
    """A Score from a table entry (its own "unsure" flag counts too)."""
    return Score(kind, chip, int(entry["score"]), unsure or bool(entry.get("unsure")))
