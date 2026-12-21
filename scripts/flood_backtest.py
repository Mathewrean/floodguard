"""Compare already-issued, co-located forecasts on verified observed dates."""
import argparse
import csv
import json
import math
from datetime import UTC, datetime, timedelta


def time_utc(value):
    t = datetime.fromisoformat(value)
    if t.tzinfo is None or t.utcoffset() != timedelta():
        raise ValueError('All issue and target timestamps require explicit UTC.')
    return t.astimezone(UTC)


def index(rows, get_key):
    result = {}
    for row in rows:
        key = get_key(row)
        if not key[0].strip() or key in result:
            raise ValueError('A basin must have unique observations or forecast issue/target pairs.')
        result[key] = row
    return result


def score(value):
    if value in (None, ''):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) and 0 <= n <= 1 else None


def metrics(labels, decisions):
    counts = dict(hits=0, missed=0, false_alarms=0, correct_negatives=0)
    for label, decision in zip(labels, decisions):
        key = ('hits' if decision else 'missed') if label else ('false_alarms' if decision else 'correct_negatives')
        counts[key] += 1
    def ratio(x, d):
        return round(x/d, 4) if d else None

    hits, missed, false, correct = counts.values()
    return {**counts, 'recall': ratio(hits, hits + missed), 'precision': ratio(hits, hits + false),
            'false_alarm_ratio': ratio(false, hits + false), 'false_positive_rate': ratio(false, correct + false)}


def evaluate(observations, forecasts, *, hours, cutoff, threshold, baseline_threshold):
    if not (hours in (24, 48, 72) and score(threshold) is not None and score(baseline_threshold) is not None):
        raise ValueError('Use a supported lead (24/48/72 h) and thresholds in [0, 1].')
    cutoff = time_utc(cutoff)
    observed = index(observations, lambda x: (x['basin'], time_utc(x['target_utc'])))
    issued = index(forecasts, lambda x: (x['basin'], time_utc(x['target_utc']), time_utc(x['issued_utc'])))
    if any(issue >= target for _, target, issue in issued):
        raise ValueError('Every forecast must have been issued before its target time.')
    y, model, reference = [], [], []
    excludes = {'before_holdout': 0, 'unknown_observation': 0, 'missing_exact_lead': 0, 'missing_comparable_score': 0}
    for (basin, target), obs in observed.items():
        if target < cutoff:
            excludes['before_holdout'] += 1
            continue
        label = obs['label']
        if label not in {'flood', 'no_flood', 'unknown'}:
            raise ValueError('Observation labels must be flood, no_flood, or unknown.')
        if label == 'unknown':
            excludes['unknown_observation'] += 1
            continue
        if not obs.get('source', '').strip():
            raise ValueError('Known observations require a source reference.')
        row = issued.get((basin, target, target - timedelta(hours=hours)))
        if not row:
            excludes['missing_exact_lead'] += 1
            continue
        proposed, baseline = score(row['floodguard_score']), score(row['baseline_score'])
        if proposed is None or baseline is None:
            excludes['missing_comparable_score'] += 1
            continue
        if not row.get('source', '').strip():
            raise ValueError('Forecasts require an archive/run reference.')
        y.append(label == 'flood')
        model.append(proposed >= threshold)
        reference.append(baseline >= baseline_threshold)
    flood_days = sum(y)
    no_flood_days = len(y) - flood_days
    both_classes = bool(flood_days and no_flood_days)
    result = {
        'status': 'comparison_available' if both_classes else (
            'one_sided_evidence' if y else 'not_scored'
        ),
        'lead_hours': hours,
        'holdout_start_utc': cutoff.isoformat(),
        'scored_pairs': len(y),
        'flood_days': flood_days,
        'no_flood_days': no_flood_days,
        'excluded': excludes,
        'comparison_has_both_classes': both_classes,
    }
    if y:
        result.update(floodguard=metrics(y, model), baseline=metrics(y, reference))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('observations')
    parser.add_argument('forecasts')
    parser.add_argument('--holdout-start', required=True)
    parser.add_argument('--hours', type=int, choices=(24, 48, 72), required=True)
    parser.add_argument('--threshold', type=float, required=True)
    parser.add_argument('--baseline-threshold', type=float, required=True)
    args = parser.parse_args()
    try:
        with open(args.observations, newline='', encoding='utf-8') as observations, open(args.forecasts, newline='', encoding='utf-8') as forecasts:
            result = evaluate(csv.DictReader(observations), csv.DictReader(forecasts), hours=args.hours,
                              cutoff=args.holdout_start, threshold=args.threshold,
                              baseline_threshold=args.baseline_threshold)
    except (ValueError, KeyError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
