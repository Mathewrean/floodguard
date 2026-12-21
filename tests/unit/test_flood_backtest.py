from unittest import TestCase
from scripts.flood_backtest import evaluate

D = '2024-05-0'
TIMES = [D + str(day) + 'T00:00:00Z' for day in range(1, 9)]


def run(obs, rows):
    return evaluate(obs, rows, hours=24, cutoff=TIMES[1], threshold=.7, baseline_threshold=.5)


def observed(i, label, source='synthetic'):
    return {'basin': 'test-basin', 'target_utc': TIMES[i], 'label': label, 'source': source}


def forecast(i, model, baseline, issue=None):
    return {'basin': 'test-basin', 'target_utc': TIMES[i], 'issued_utc': issue or TIMES[i-1],
            'floodguard_score': model, 'baseline_score': baseline, 'source': 'synthetic-archive'}


class Backtest(TestCase):
    def test_confusion_matrix_with_same_cases_for_both_models(self):
        result = run([observed(1, 'flood'), observed(2, 'flood'), observed(3, 'no_flood'), observed(4, 'no_flood')],
                     [forecast(1, .8, .8), forecast(2, .3, .6), forecast(3, .8, .2), forecast(4, .3, .3)])
        self.assertEqual(result['scored_pairs'], 4)
        self.assertEqual(result['status'], 'comparison_available')
        self.assertEqual(result['floodguard']['recall'], .5)
        self.assertEqual(result['floodguard']['false_alarm_ratio'], .5)
        self.assertEqual(result['baseline']['precision'], 1)

    def test_unknown_missing_and_too_early_excluded_not_no_flood(self):
        result = run([observed(0, 'no_flood'), observed(1, 'unknown'), observed(2, 'flood'), observed(3, 'no_flood')],
                     [forecast(2, .8, .4, issue=TIMES[0]), forecast(3, '', .4)])
        self.assertEqual(result['scored_pairs'], 0)
        self.assertEqual(list(result['excluded'].values()), [1, 1, 1, 1])
        self.assertEqual(result['status'], 'not_scored')
        self.assertNotIn('floodguard', result)
        self.assertNotIn('baseline', result)
        self.assertFalse(result['comparison_has_both_classes'])

    def test_late_forecast_and_unreferenced_labels_rejected(self):
        with self.assertRaisesRegex(ValueError, 'before its target'):
            run([observed(1, 'flood')], [forecast(1, .7, .4, TIMES[1])])
        with self.assertRaisesRegex(ValueError, 'require a source'):
            run([observed(1, 'flood', '')], [forecast(1, .7, .4)])

    def test_duplicate_and_naive_times_rejected(self):
        with self.assertRaisesRegex(ValueError, 'unique'):
            run([observed(1, 'flood'), observed(1, 'flood')], [forecast(1, .7, .4)])
        row = forecast(1, .7, .4)
        row['issued_utc'] = '2024-05-01T00:00:00'
        with self.assertRaisesRegex(ValueError, 'explicit UTC'):
            run([observed(1, 'flood')], [row])

    def test_flood_only_evidence_cannot_establish_false_positive_rate(self):
        result = run([observed(1, 'flood')], [forecast(1, .8, 1)])
        self.assertEqual(result['status'], 'one_sided_evidence')
        self.assertIsNone(result['floodguard']['false_positive_rate'])
        self.assertFalse(result['comparison_has_both_classes'])
