"""顺延镜头抽测：班末余量内的 PPS 顺序抽样与按实际入样概率加权的 P90 覆盖率估计。

设计口径：
- 班末余量 = 单工位容量 − 已排交接镜头的 P90 预留，已排交接照旧不动。
- 单独放得下余量的顺延镜头可抽，其余标为无法评估。
- 抽样按 P90 预留分钟成比例无放回顺序抽取，直到余量放不下任何未抽镜头。
  实现上用 rate=预留分钟 的指数竞赛键排序后依次装入，与"在放得下的镜头中
  按预留分钟成比例逐个抽取"等价（指数竞赛中第 i 个镜头最先到达的概率为
  rate_i / Σrate），因此每个可抽镜头的入样概率都大于零。
- 实际入样概率没有闭式解，用固定随机种子模拟同一抽测流程统计得到；
  种子由运行决定，重试与并发提交得到的样本与概率不变。
- 实测收齐后按入样概率倒数加权（Hájek）估计 P90 覆盖率。
"""

from random import Random

SCHEDULED_ACTION = '本班可排'
DEFERRED_ACTION = '顺延复核'

STATUS_UNEVALUABLE = 'unevaluable'
STATUS_UNSAMPLED = 'unsampled'
STATUS_SAMPLED = 'sampled'
STATUS_MEASURED = 'measured'

MAX_REPLICATES = 8192
MIN_REPLICATES = 256
REPLICATE_BUDGET = 2_000_000


def surplus_minutes(queue_rows: list[dict], shift_minutes: int) -> int:
    """班末余量：工位容量减去已排交接镜头的 P90 预留分钟。"""
    reserved = sum(row['reserve_minutes'] for row in queue_rows if row['action'] == SCHEDULED_ACTION)
    return shift_minutes - reserved


def _weight(row: dict) -> int:
    # P90 预留为 0 的退化镜头按 1 分钟计权，保证仍有入样机会。
    return max(1, row['reserve_minutes'])


def _race_order(rng: Random, samplable: list[dict]) -> list[dict]:
    """按 rate=预留分钟 的指数竞赛键升序排列，等价于按预留分钟成比例的无放回随机顺序。"""
    return sorted(samplable, key=lambda row: (rng.expovariate(_weight(row)), row['id']))


def _fill(order: list[dict], surplus: int) -> tuple[list[str], int]:
    """按顺序装入余量，放不下的跳过；结束后剩余余量装不下任何未抽镜头。"""
    remaining = surplus
    sample = []
    for row in order:
        if row['reserve_minutes'] <= remaining:
            sample.append(row['id'])
            remaining -= row['reserve_minutes']
    return sample, remaining


def draw_sample(rng: Random, samplable: list[dict], surplus: int) -> tuple[list[str], int]:
    return _fill(_race_order(rng, samplable), surplus)


def replicate_count(shot_count: int) -> int:
    """模拟次数随可抽镜头数自适应，限制单次抽测的计算量。"""
    if shot_count <= 0:
        return 0
    return max(MIN_REPLICATES, min(MAX_REPLICATES, REPLICATE_BUDGET // shot_count))


def inclusion_probabilities(rng: Random, samplable: list[dict], surplus: int,
                            replicates: int) -> dict[str, float]:
    """重复模拟同一抽测流程，统计每个可抽镜头的实际入样概率。

    模拟内未入样的镜头按半次计，避免概率为零导致无法加权。
    """
    hits = {row['id']: 0 for row in samplable}
    for _ in range(replicates):
        sample, _ = draw_sample(rng, samplable, surplus)
        for shot_id in sample:
            hits[shot_id] += 1
    return {shot_id: round(max(count, 0.5) / replicates, 6) for shot_id, count in hits.items()}


def plan_sampling(queue_rows: list[dict], shift_minutes: int, seed: int) -> dict:
    """对交接工时单中的顺延镜头制定抽测计划，样本与概率由 seed 唯一决定。"""
    surplus = surplus_minutes(queue_rows, shift_minutes)
    rng = Random(seed)
    samplable = [row for row in queue_rows
                 if row['action'] == DEFERRED_ACTION and row['reserve_minutes'] <= surplus]
    sample, leftover = draw_sample(rng, samplable, surplus)
    sampled_ids = set(sample)
    replicates = replicate_count(len(samplable))
    probabilities = inclusion_probabilities(rng, samplable, surplus, replicates) if samplable else {}
    shots = []
    for row in queue_rows:
        if row['action'] != DEFERRED_ACTION:
            continue
        entry = {key: row[key] for key in ('position', 'id', 'scene_id', 'p90_minutes',
                                           'reserve_minutes', 'due_minutes')}
        if row['reserve_minutes'] > surplus:
            shots.append({**entry, 'status': STATUS_UNEVALUABLE, 'inclusion_probability': None,
                          'sampled': False, 'actual_minutes': None})
        else:
            shots.append({**entry,
                          'status': STATUS_SAMPLED if row['id'] in sampled_ids else STATUS_UNSAMPLED,
                          'inclusion_probability': probabilities[row['id']],
                          'sampled': row['id'] in sampled_ids, 'actual_minutes': None})
    return {'seed': seed, 'surplus_minutes': surplus, 'leftover_minutes': leftover,
            'replicates': replicates, 'shots': shots, 'estimate': None}


def estimate_coverage(shots: list[dict]) -> dict | None:
    """实测收齐后按实际入样概率倒数加权估计 P90 覆盖率，未收齐返回 None。"""
    sampled = [shot for shot in shots if shot['sampled']]
    if not sampled or any(shot['actual_minutes'] is None for shot in sampled):
        return None
    weights = [1 / shot['inclusion_probability'] for shot in sampled]
    covered = [shot['actual_minutes'] <= shot['p90_minutes'] for shot in sampled]
    return {
        'p90_coverage': round(sum(weight for weight, hit in zip(weights, covered) if hit)
                              / sum(weights), 6),
        'sampled_count': len(sampled),
        'covered_count': sum(covered),
    }
