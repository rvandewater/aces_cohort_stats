"""Privacy-safe summary statistics over MEDS task cohorts (label sets in the MEDS label schema)."""

from importlib.metadata import PackageNotFoundError, version

from .compare import compare_cohort_stats, default_policy
from .config import ExtractConfig
from .extract import extract_cohort_stats, read_cohort_stats, write_cohort_stats

try:
    __version__ = version("meds_cohort_stats")
except PackageNotFoundError:  # pragma: no cover
    __version__ = "0.0.0"

__all__ = [
    "ExtractConfig",
    "__version__",
    "compare_cohort_stats",
    "default_policy",
    "extract_cohort_stats",
    "read_cohort_stats",
    "write_cohort_stats",
]
