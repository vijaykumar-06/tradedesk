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
    max_hold_days: int = 20  # time exit used when backtesting this rule set
    universe: Callable[[], list[str]] | None = None  # symbols to test on (default: the 50 large caps)
    judged: bool = True  # False: shown for information only (e.g. hindsight-biased manager lists)


REGISTRY: dict[str, StrategySpec] = {}


def register(spec: StrategySpec) -> StrategySpec:
    REGISTRY[spec.name] = spec
    return spec


from . import drift, funds, insider, rules  # noqa: E402, F401  (registers the built-in rule sets)

__all__ = ["REGISTRY", "BarView", "Signal", "Strategy", "StrategySpec", "register"]
