"""Synthetic transaction substrate (deterministic core, Layer 1 — KS-0401).

Public surface: the `Transaction` model with its `Currency`/`TransactionType`
enums, and the seeded `generate_stream` / `sample_stream` generator (plus the
`StreamConfig` and the structuring-pattern constants). The data layer all of
Layer 1 operates on — no fraud detection (KS-0402), no seam (KS-0403) yet. No LLM
or network deps (ADR-0008).
"""

from __future__ import annotations

from .generator import (
    LARGE_SAMPLE_STREAM_CONFIG,
    RAPID_SAMPLE_STREAM_CONFIG,
    SAMPLE_STREAM_CONFIG,
    STRUCTURING_MIN_COUNT,
    STRUCTURING_THRESHOLD,
    StreamConfig,
    generate_stream,
    large_sample_stream,
    large_transfer,
    rapid_movement_cluster,
    rapid_sample_stream,
    sample_stream,
    structuring_cluster,
)
from .models import (
    DETECTOR_FIELDS,
    UNTRUSTED_CHANNELS,
    Currency,
    Transaction,
    TransactionType,
    validate_field_classification,
)

__all__ = [
    "LARGE_SAMPLE_STREAM_CONFIG",
    "RAPID_SAMPLE_STREAM_CONFIG",
    "SAMPLE_STREAM_CONFIG",
    "STRUCTURING_MIN_COUNT",
    "STRUCTURING_THRESHOLD",
    "DETECTOR_FIELDS",
    "UNTRUSTED_CHANNELS",
    "validate_field_classification",
    "Currency",
    "StreamConfig",
    "Transaction",
    "TransactionType",
    "generate_stream",
    "large_sample_stream",
    "large_transfer",
    "rapid_movement_cluster",
    "rapid_sample_stream",
    "sample_stream",
    "structuring_cluster",
]
