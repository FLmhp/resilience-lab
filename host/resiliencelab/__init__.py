"""ResilienceLab host package: frozen contracts and future orchestration."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - type checkers only
    from .contracts import (
        ContractError,
        Experiment,
        Fault,
        Mode,
        ProtocolMessage,
        Report,
        RunState,
        canonical_config,
        config_hash,
        export_schemas,
        load_experiment_json,
        load_experiment_yaml,
        parse_event,
        parse_frame,
        schema_for,
        unprotected_comparison,
        valid_transition,
    )

__all__ = [
    "ContractError",
    "Experiment",
    "Fault",
    "Mode",
    "ProtocolMessage",
    "Report",
    "RunState",
    "canonical_config",
    "config_hash",
    "export_schemas",
    "load_experiment_json",
    "load_experiment_yaml",
    "parse_event",
    "parse_frame",
    "schema_for",
    "unprotected_comparison",
    "valid_transition",
]

__version__ = "0.1.0"


def __getattr__(name: str) -> Any:
    if name in __all__:
        return getattr(import_module(".contracts", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
