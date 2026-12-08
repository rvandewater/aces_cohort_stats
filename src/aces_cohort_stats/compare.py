"""Compare two cohort stats documents under a tolerance policy.

The comparison engine, policy format and report rendering are those of ``meds_summary_stats``; this
module supplies the default policy for cohort documents.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from meds_summary_stats.compare import ComparisonReport, compare_summary_stats
from meds_summary_stats.policy import ComparePolicy

#: The keyed tables. Their cells appear and disappear as they cross a suppression floor, which is
#: worth a look but is not a statistic going missing.
KEYED_TABLES = (
    "splits.by_split",
    "age_at_prediction.by_bin",
    "time.by_year",
    "demographics.*.by_category",
)

_CHURN = {"on_added": "warning", "on_removed": "warning"}

DEFAULT_RULES: tuple[dict[str, Any], ...] = (
    # Anything not named below: any movement is surfaced, 5% fails.
    {"path": "**", "kind": "relative", "warn": 0.0, "error": 0.05},
    # Changes on every run.
    {"path": "extracted_at", "kind": "ignore"},
    {"path": "aces_cohort_stats_version", "kind": "ignore"},
    # Identity. A different task definition or dataset is a different cohort, not a drifted one.
    {"path": "task.name", "kind": "exact"},
    {"path": "task.config_sha256", "kind": "exact"},
    {"path": "dataset.dataset_name", "kind": "exact"},
    {"path": "dataset.etl_name", "kind": "exact", "on_change": "warning"},
    {"path": "dataset.etl_version", "kind": "exact", "on_change": "warning"},
    {"path": "dataset.meds_version", "kind": "exact", "on_change": "warning"},
    # Schema.
    {"path": "layout.label_columns.*", "kind": "exact"},
    {"path": "layout.n_label_shards", "kind": "exact", "on_change": "warning"},
    {"path": "**.present", "kind": "exact"},
    {"path": "age_at_prediction.top_coded_at", "kind": "exact"},
    # Headline volume: the cohort itself.
    {"path": "counts.n_samples", "kind": "relative", "warn": 0.0, "error": 0.01},
    {"path": "counts.n_subjects", "kind": "relative", "warn": 0.0, "error": 0.01},
    # Prevalence is a fraction, so it is compared in absolute points.
    {"path": "**.prevalence", "kind": "absolute", "warn": 0.0, "error": 0.01},
    {"path": "counts.subject_prevalence", "kind": "absolute", "warn": 0.0, "error": 0.01},
    # Invariants that should not move at all, though a few bad rows are not a failure by themselves.
    {"path": "quality.*", "kind": "absolute", "warn": 0.0},
    *(
        rule
        for table in KEYED_TABLES
        for rule in (
            {"path": f"{table}.**", "kind": "relative", "warn": 0.0, "error": 0.05, **_CHURN},
            {"path": f"{table}.*.prevalence", "kind": "absolute", "warn": 0.0, "error": 0.02, **_CHURN},
            {"path": f"{table}.*.outcome_suppressed", "kind": "exact", "on_change": "warning", **_CHURN},
        )
    ),
)


def default_policy(**overrides: Any) -> ComparePolicy:
    """The built-in policy for cohort documents.

    A change of ``dataset.dataset_version`` relaxes numeric findings to informational, since a new
    dataset release is expected to move the cohort; identity and schema rules stay hard.

    Examples:
        >>> policy = default_policy()
        >>> policy.rule_for("counts.n_subjects").error
        0.01
        >>> policy.rule_for("time.by_year.2015.prevalence").error
        0.02
        >>> str(policy.rule_for("demographics.sex.by_category.female.n_samples").on_removed)
        'warning'
        >>> str(policy.rule_for("task.config_sha256").kind)
        'exact'
        >>> str(default_policy(fail_on="never").on_dataset_version_change)
        'relax'
    """
    extra_rules = overrides.pop("rules", [])
    return ComparePolicy.from_dict(
        {
            "extends": "none",
            "on_dataset_version_change": "relax",
            **overrides,
            "rules": [*DEFAULT_RULES, *extra_rules],
        }
    )


def load_policy(path: str | Path) -> ComparePolicy:
    r"""Reads overrides from YAML and layers them on the built-in policy.

    The file has the ``meds_summary_stats`` policy format; its rules are added after the built-in
    ones, so a rule for the same path replaces the built-in one.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as d:
        ...     fp = Path(d) / "policy.yaml"
        ...     _ = fp.write_text(
        ...         "fail_on: warning\nrules:\n  - {path: counts.n_subjects, kind: exact}\n")
        ...     policy = load_policy(fp)
        >>> str(policy.fail_on), str(policy.rule_for("counts.n_subjects").kind)
        ('warning', 'exact')
    """
    import yaml

    raw = yaml.safe_load(Path(path).read_text()) or {}
    if "extends" in raw:
        raise ValueError("A cohort policy always extends the built-in cohort policy; remove 'extends'.")
    return default_policy(**raw)


def compare_cohort_stats(
    baseline: dict[str, Any], current: dict[str, Any], policy: ComparePolicy | None = None
) -> ComparisonReport:
    """Compares two cohort stats documents.

    Examples:
        >>> from copy import deepcopy
        >>> base = {
        ...     "stats_schema_version": 1, "config": {"round_counts": 5},
        ...     "dataset": {"dataset_name": "demo", "dataset_version": "1.0"},
        ...     "task": {"name": "mortality", "config_sha256": "aa"},
        ...     "counts": {"n_samples": 1280, "n_subjects": 600, "n_positive": 130, "prevalence": 0.1016},
        ...     "splits": {"by_split": {"held_out": {"n_subjects": 90, "n_positive": 20, "prevalence": 0.1}}},
        ... }
        >>> compare_cohort_stats(base, deepcopy(base)).status
        'pass'

        Losing 5% of the subjects is a failure:

        >>> shrunk = deepcopy(base); shrunk["counts"]["n_subjects"] = 570
        >>> report = compare_cohort_stats(base, shrunk)
        >>> report.status, report.findings[0].path
        ('fail', 'counts.n_subjects')

        A split whose outcome drops under the floor is flagged, but as a warning:

        >>> hidden = deepcopy(base)
        >>> hidden["splits"]["by_split"]["held_out"] = {"n_subjects": 90, "outcome_suppressed": True}
        >>> compare_cohort_stats(base, hidden).status
        'warn'

        An edited task definition is a different cohort, whatever the numbers say:

        >>> edited = deepcopy(base); edited["task"]["config_sha256"] = "bb"
        >>> report = compare_cohort_stats(base, edited)
        >>> report.status, report.findings[0].path
        ('fail', 'task.config_sha256')

        A new dataset release is expected to move the cohort, so its numbers only inform:

        >>> released = deepcopy(shrunk); released["dataset"]["dataset_version"] = "2.0"
        >>> report = compare_cohort_stats(base, released)
        >>> report.failed, report.relaxed
        (False, True)
    """
    return compare_summary_stats(baseline, current, policy or default_policy())
