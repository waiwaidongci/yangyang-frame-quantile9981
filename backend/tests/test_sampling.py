"""顺延镜头抽测领域逻辑的核对：饱和性、入样机会、确定性与加权估计。"""

import unittest
from random import Random

from src.domain.project import analyze, demo_rows
from src.domain.sampling import (STATUS_MEASURED, STATUS_SAMPLED, STATUS_UNEVALUABLE, STATUS_UNSAMPLED,
                                 draw_sample, estimate_coverage, plan_sampling, replicate_count,
                                 surplus_minutes)


def demo_plan():
    result = analyze(demo_rows(), {})
    queue = next(table for table in result['tables'] if table['key'] == 'shift_queue')
    return queue['rows'], result['metrics']['本班已预留分钟']


def naive_sequential_pps(rng, samplable, surplus):
    """参照实现：每步在放得下的镜头中按预留分钟成比例抽一个，直到放不下。"""
    remaining_pool = list(samplable)
    remaining = surplus
    sample = []
    while True:
        eligible = [row for row in remaining_pool if row['reserve_minutes'] <= remaining]
        if not eligible:
            return sample, remaining
        total = sum(max(1, row['reserve_minutes']) for row in eligible)
        pick = rng.uniform(0, total)
        for row in eligible:
            pick -= max(1, row['reserve_minutes'])
            if pick <= 0:
                sample.append(row['id'])
                remaining -= row['reserve_minutes']
                remaining_pool.remove(row)
                break


class SurplusTest(unittest.TestCase):
    def test_surplus_excludes_scheduled_reserve(self):
        rows, reserved = demo_plan()
        self.assertEqual(reserved, 166)
        self.assertEqual(surplus_minutes(rows, 240), 74)

    def test_surplus_without_scheduled(self):
        rows = [{'action': '顺延复核', 'reserve_minutes': 30}]
        self.assertEqual(surplus_minutes(rows, 240), 240)


class DemoPlanTest(unittest.TestCase):
    def setUp(self):
        rows, _ = demo_plan()
        self.plan = plan_sampling(rows, 240, seed=7)

    def test_unevaluable_marked_when_individually_too_large(self):
        unevaluable = {shot['id'] for shot in self.plan['shots'] if shot['status'] == STATUS_UNEVALUABLE}
        self.assertEqual(unevaluable, {'RA-P01-01', 'RA-P02-02', 'RA-P01-03', 'RA-P02-04',
                                       'RA-P01-05', 'RA-P02-05', 'RA-P01-06'})
        for shot in self.plan['shots']:
            if shot['status'] == STATUS_UNEVALUABLE:
                self.assertIsNone(shot['inclusion_probability'])
                self.assertFalse(shot['sampled'])

    def test_every_samplable_shot_has_positive_probability(self):
        samplable = [shot for shot in self.plan['shots'] if shot['status'] != STATUS_UNEVALUABLE]
        self.assertEqual({shot['id'] for shot in samplable}, {'RA-P02-06', 'RA-P02-01', 'RA-P01-04'})
        for shot in samplable:
            self.assertGreater(shot['inclusion_probability'], 0)
            self.assertLessEqual(shot['inclusion_probability'], 1)

    def test_sample_saturates_surplus(self):
        self.assertEqual(self.plan['surplus_minutes'], 74)
        sampled = [shot for shot in self.plan['shots'] if shot['sampled']]
        self.assertEqual(len(sampled), 1)
        used = sum(shot['reserve_minutes'] for shot in sampled)
        self.assertEqual(self.plan['leftover_minutes'], 74 - used)
        unsampled = [shot for shot in self.plan['shots'] if not shot['sampled']]
        self.assertTrue(all(shot['reserve_minutes'] > self.plan['leftover_minutes'] for shot in unsampled))

    def test_probabilities_match_closed_form(self):
        # 演示余量 74 分钟只装得下一个镜头，入样概率即预留分钟占比。
        expected = {'RA-P02-06': 61 / 189, 'RA-P02-01': 61 / 189, 'RA-P01-04': 67 / 189}
        for shot in self.plan['shots']:
            if shot['id'] in expected:
                self.assertAlmostEqual(shot['inclusion_probability'], expected[shot['id']], delta=0.02)

    def test_plan_is_deterministic(self):
        rows, _ = demo_plan()
        again = plan_sampling(rows, 240, seed=7)
        self.assertEqual(self.plan, again)
        self.assertEqual(self.plan['seed'], 7)

    def test_seed_changes_sample_not_surplus(self):
        rows, _ = demo_plan()
        samples = {tuple(shot['id'] for shot in plan_sampling(rows, 240, seed=seed)['shots'] if shot['sampled'])
                   for seed in range(40)}
        self.assertGreater(len(samples), 1)


class SaturationPropertyTest(unittest.TestCase):
    def test_fill_always_saturates_on_random_instances(self):
        rng = Random(20261126)
        for _ in range(300):
            count = rng.randint(1, 12)
            surplus = rng.randint(1, 720)
            pool = [{'id': f'S{i}', 'reserve_minutes': rng.randint(1, 720)} for i in range(count)]
            samplable = [row for row in pool if row['reserve_minutes'] <= surplus]
            sample, leftover = draw_sample(Random(rng.random()), samplable, surplus)
            self.assertLessEqual(surplus - leftover, surplus)
            chosen = {row['id'] for row in samplable} & set(sample)
            self.assertEqual(set(sample), chosen)
            for row in samplable:
                if row['id'] not in sample:
                    self.assertGreater(row['reserve_minutes'], leftover)

    def test_race_order_matches_naive_sequential_pps(self):
        # 竞赛键装入与逐步 PPS 抽取的入样概率分布一致。
        rng = Random(2611)
        for _ in range(20):
            count = rng.randint(2, 8)
            surplus = rng.randint(10, 200)
            pool = [{'id': f'S{i}', 'reserve_minutes': rng.randint(1, 120)} for i in range(count)]
            samplable = [row for row in pool if row['reserve_minutes'] <= surplus]
            if not samplable:
                continue
            replicates = 4000
            race_hits = {row['id']: 0 for row in samplable}
            naive_hits = {row['id']: 0 for row in samplable}
            for _ in range(replicates):
                for shot_id in draw_sample(Random(rng.random()), samplable, surplus)[0]:
                    race_hits[shot_id] += 1
                for shot_id in naive_sequential_pps(Random(rng.random()), samplable, surplus)[0]:
                    naive_hits[shot_id] += 1
            for shot_id in race_hits:
                self.assertAlmostEqual(race_hits[shot_id] / replicates,
                                       naive_hits[shot_id] / replicates, delta=0.05)


class EstimateTest(unittest.TestCase):
    def shots(self, actuals):
        rows, _ = demo_plan()
        plan = plan_sampling(rows, 240, seed=7)
        for shot in plan['shots']:
            if shot['sampled'] and shot['id'] in actuals:
                shot['actual_minutes'] = actuals[shot['id']]
                shot['status'] = STATUS_MEASURED
        return plan['shots']

    def test_none_until_all_measured(self):
        self.assertIsNone(estimate_coverage(self.shots({})))

    def test_weighted_coverage(self):
        rows, _ = demo_plan()
        plan = plan_sampling(rows, 240, seed=7)
        sampled = next(shot for shot in plan['shots'] if shot['sampled'])
        for actual, expected_hit in ((sampled['p90_minutes'], True), (sampled['p90_minutes'] + 5, False)):
            estimate = estimate_coverage(self.shots({sampled['id']: actual}))
            self.assertEqual(estimate['sampled_count'], 1)
            self.assertEqual(estimate['covered_count'], int(expected_hit))
            self.assertEqual(estimate['p90_coverage'], 1.0 if expected_hit else 0.0)

    def test_hajek_weighting_uses_inverse_probability(self):
        shots = [
            {'sampled': True, 'inclusion_probability': 0.25, 'p90_minutes': 50.0, 'actual_minutes': 40.0},
            {'sampled': True, 'inclusion_probability': 0.5, 'p90_minutes': 50.0, 'actual_minutes': 60.0},
            {'sampled': False, 'inclusion_probability': 0.25, 'p90_minutes': 50.0, 'actual_minutes': None},
        ]
        estimate = estimate_coverage(shots)
        # (1/0.25 × 1 + 1/0.5 × 0) / (1/0.25 + 1/0.5) = 4/6
        self.assertAlmostEqual(estimate['p90_coverage'], round(4 / 6, 6))
        self.assertEqual(estimate['covered_count'], 1)


class ReplicateTest(unittest.TestCase):
    def test_replicate_count_bounds(self):
        self.assertEqual(replicate_count(0), 0)
        self.assertEqual(replicate_count(3), 8192)
        self.assertGreaterEqual(replicate_count(5000), 256)
        self.assertLessEqual(replicate_count(5000), 8192)


if __name__ == '__main__':
    unittest.main()
