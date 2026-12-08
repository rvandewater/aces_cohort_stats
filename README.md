# aces_cohort_stats

Privacy-safe summary statistics over [ACES](https://github.com/justin13601/ACES) task cohorts: a
MEDS label set plus the MEDS dataset it was extracted from. A sibling of
[`meds_summary_stats`](https://github.com/Medical-Event-Data-Standard/meds_summary_stats), where the
unit is a prediction sample in a task cohort instead of a dataset.

> [!WARNING]
> Under initial development. The output format is not stable, and it has only been run on synthetic
> cohorts so far.

## Three commands

```bash
# Reduce a cohort to a small, aggregated file.
extract_ACES_cohort_stats /path/to/labels /path/to/meds -o stats.json --task-config task.yaml

# Diff two such files against a tolerance policy. Exit code 1 if it regressed.
compare_ACES_cohort_stats baseline.json stats.json

# With no data access: which stored files were extracted with an outdated task definition?
check_ACES_cohort_stats cohort_stats/ --tasks-dir tasks/
```

All three are importable (`extract_cohort_stats`, `compare_cohort_stats`,
`aces_cohort_stats.store.check_freshness`). The extractor prints only the output path. It never
prints or logs row-level data.

```python
from aces_cohort_stats import extract_cohort_stats

stats = extract_cohort_stats("/path/to/labels", "/path/to/meds")
stats["splits"]["by_split"]["held_out"]
# {'n_samples': 195, 'n_subjects': 90, 'n_positive': 20, 'prevalence': 0.1026}
```

## What it emits

| Block               | Contents                                                                                      |
| ------------------- | --------------------------------------------------------------------------------------------- |
| `counts`            | samples, subjects, positives, prevalence, subject-level prevalence                            |
| `splits.by_split`   | the same per split                                                                            |
| `age_at_prediction` | moments, quantiles, and a table by fixed age bin (`0-17`, `18-29`, by decade, `90+`)          |
| `history`           | days from first event to prediction; measurements, events and distinct codes before each prediction |
| `time.by_year`      | a table by prediction year, as recorded (shifted years on a date-shifted source)              |
| `demographics`      | a table by category for each mapped attribute; sex by default                                 |
| `per_subject`       | samples per subject                                                                           |
| `quality`           | duplicate samples, null prediction times, predictions before birth or with no history         |
| `dataset`, `task`   | dataset name and version, ETL and MEDS versions; task name and a sha256 of the task YAML      |
| `layout`, `config`  | label columns and shard count; the thresholds the file was extracted with                     |

Every table has samples, subjects, positives and prevalence per cell. A sample's history is its
subject's rows at or before the prediction time, plus their static rows: nothing after the
prediction is counted.

### Demographics

MEDS has no standard code for sex. By default sex is read with the predicates
[MEDS-DEV](https://github.com/Medical-Event-Data-Standard/MEDS-DEV) tasks use,
`^(GENDER|SEX)//(F|FEMALE|Female|female)$` and its male counterpart. To use other codes, or add
attributes, pass a mapping whose categories are written like ACES predicates:

```yaml
# demographics.yaml
sex:
  female: [Gender/F]
  male: {code: {regex: "^Gender/M"}}
```

```bash
extract_ACES_cohort_stats /path/to/labels /path/to/meds -o stats.json --demographics demographics.yaml
```

Subjects with no mapped code, or with codes for two categories, are pooled under `<other>`. Only the
names you chose appear in the output, never the codes or patterns. `--no-demographics` turns the
block off.

## The privacy contract

1. **Floors count subjects, not samples.** A subject can contribute many prediction samples.
2. **No small cells.** A cell with fewer than `min_cell_size` subjects (default 20) is dropped; only
   a `<suppressed>` rollup says how many were.
3. **No small or one-sided outcomes.** Positives and prevalence are reported for a cell only when at
   least `min_outcome_cell_size` subjects (default 10) have a positive sample and as many have a
   negative one. That also withholds 0% and 100% prevalence.
4. **No recovery by subtraction.** Totals are published, so hiding continues with the next-smallest
   cell until the hidden cells number at least two and together clear the floor.
5. **Rounded counts.** Every count of samples or subjects is rounded to a multiple of `round_counts`
   (default 5) and prevalence is the ratio of rounded counts, so related cohorts and successive
   versions of a file cannot be subtracted to isolate a few subjects.
6. **No extremes.** No minimum or maximum; quantiles need `min_numeric_cell_size` observations
   beyond them on each side, means are rounded to at least `std / n`, and ages are top-coded at 90.
7. **No identifiers or digests of them.** No subject ID, no timestamp, no code string, no hash over
   rows. The task config is recorded as a sha256 only, since its predicates name dataset codes.
8. **No tiny cohorts.** Fewer than `min_cohort_size` subjects (default 20) and nothing is emitted.

This is statistical disclosure control. It is not differential privacy or a HIPAA expert
determination, and each data source's use agreement still decides what may be published.
[`docs/design.md`](docs/design.md) has the full risk assessment.

## Comparing

Comparison uses the engine, policy format and reports of `meds_summary_stats`, with a default policy
for cohort files:

- Any movement is reported. Subject and sample counts fail at 1%, prevalence at 1 point (2 points
  inside a table), everything else at 5%.
- A different task definition (`task.config_sha256`) or dataset name always fails.
- A cell crossing a suppression floor is a warning.
- A different `dataset.dataset_version` relaxes numeric findings to informational: a new release is
  expected to move the cohort.

`--policy overrides.yaml` layers rules on top; `--markdown` and `--output` write reports.

## Keeping stats files next to task definitions

`--output-root` places a file at `<root>/<dataset_name>/<dataset_version>/<task name>.json`, so a new
dataset version adds files instead of overwriting them:

```bash
extract_ACES_cohort_stats labels/ meds/ --output-root cohort_stats \
	--task-config tasks/mortality/in_icu/first_24h.yaml --task-name mortality/in_icu/first_24h
```

`check_ACES_cohort_stats` then compares each file's recorded task digest with the task YAML in the
repository. It reads no data, so it can run in public CI and flag the files someone with data access
needs to regenerate after a task is edited:

```yaml
  - name: Cohort stats are up to date with the task definitions
    run: uvx --from aces_cohort_stats check_ACES_cohort_stats cohort_stats --tasks-dir src/MEDS_DEV/tasks
```

## Status

Not yet done: a PyPI release (install from this repository until then), the MEDS-DEV side (calling this from result packaging and submission processing), a
run on real data, and merging the three passes the extractor makes over the data shards. Not carried
over from `meds_summary_stats`: numeric value moments, code concentration, ontology coverage, and
vocabulary digests.

## Development

```bash
uv sync --group dev
```

```bash
uv run pytest
```

Tests use synthetic cohorts only.

## License

MIT
