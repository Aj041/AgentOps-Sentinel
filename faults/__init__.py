"""Deterministic fault injection and workload generation library (Person 2)."""

from faults.run import RunRecord, run_fault_scenario
from faults.workloads import (
    REPEATED_POOL,
    generate_mixed_workload,
    generate_repeated_workload,
    generate_shift_workload,
    generate_unique_workload,
)

__all__ = [
    "REPEATED_POOL",
    "RunRecord",
    "generate_mixed_workload",
    "generate_repeated_workload",
    "generate_shift_workload",
    "generate_unique_workload",
    "run_fault_scenario",
]
