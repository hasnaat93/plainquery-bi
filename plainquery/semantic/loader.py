"""Load semantic/metrics.yaml into typed models, once per process. OWNER: semantic-core order (wave 1)."""

from __future__ import annotations

from pathlib import Path

from plainquery.semantic.contracts import MetricDetail, MetricRef, MetricSummary
from plainquery.semantic.models import MetricDef, SemanticModel


def load_semantic(path: Path | None = None) -> SemanticModel:
    """Parse and validate (pydantic) the YAML. Raises a clear error if a referenced name is missing."""
    raise NotImplementedError("semantic-core order")


def semantic() -> SemanticModel:
    """Cached SemanticModel for config.METRICS_YAML."""
    raise NotImplementedError("semantic-core order")


def metric_ref(m: MetricDef) -> MetricRef:
    raise NotImplementedError("semantic-core order")


def list_metric_summaries(model: SemanticModel | None = None) -> list[MetricSummary]:
    raise NotImplementedError("semantic-core order")


def describe_metric(metric_id: str, model: SemanticModel | None = None) -> MetricDetail:
    """Raises SemanticError (code `unknown_metric`) naming the known ids."""
    raise NotImplementedError("semantic-core order")
