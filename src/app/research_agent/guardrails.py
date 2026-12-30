"""Anti-overfitting checks for research orchestration (not a performance guarantee)."""
from __future__ import annotations

from typing import Any


class AntiOverfittingGuard:
    def __init__(self, *, max_parameter_combinations: int = 100) -> None:
        self.max_parameter_combinations = max_parameter_combinations

    def validate_backtest_spec(self, spec: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        required = {"train_start", "train_end", "test_start", "test_end"}
        missing = required - set(spec)
        if missing:
            errors.append("MISSING_SPLIT_DATES:" + ",".join(sorted(missing)))
        else:
            if not spec["train_start"] < spec["train_end"] <= spec["test_start"] < spec["test_end"]:
                errors.append("INVALID_CHRONOLOGICAL_SPLIT")
        if spec.get("out_of_sample") is not True:
            errors.append("OUT_OF_SAMPLE_REQUIRED")
        grid = spec.get("parameter_grid", {})
        combinations = 1
        for values in grid.values():
            if not isinstance(values, list) or not values:
                errors.append("INVALID_PARAMETER_GRID")
                combinations = 0
                break
            combinations *= len(values)
        if combinations > self.max_parameter_combinations:
            errors.append("PARAMETER_GRID_TOO_LARGE")
        stresses = set(spec.get("stress_tests", []))
        if not {"crash", "spike"} <= stresses:
            errors.append("CRASH_AND_SPIKE_STRESS_REQUIRED")
        return errors

    def ensure_valid(self, spec: dict[str, Any]) -> None:
        errors = self.validate_backtest_spec(spec)
        if errors:
            raise ValueError("Anti-overfitting guard rejected research: " + ",".join(errors))
