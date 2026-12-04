"""Swing-trading rule sets. Each one is registered in REGISTRY with its parameter grid."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .base import BarView, Signal, Strategy


@dataclass(frozen=True)
class StrategySpec:
    name: str
    description: str
    make: Callable[[dict], Strategy]
    grid: list[dict]  # parameter sets tried by the walk-forward test
    default: dict


REGISTRY: dict[str, StrategySpec] = {}


def register(spec: StrategySpec) -> StrategySpec:
    REGISTRY[spec.name] = spec
    return spec


__all__ = ["REGISTRY", "BarView", "Signal", "Strategy", "StrategySpec", "register"]
