from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.constants.workflow import RunStatus, SamplingStatus
from src.domain.sampling import STATUS_MEASURED, estimate_coverage, plan_sampling
from src.models.sampling import Sampling
from src.services.audit import record
from src.services.runs import get_run
from src.utils.time import utc_stamp


def sampling_info(sampling):
    plan = sampling.plan
    return {'id': sampling.id, 'run_id': sampling.run_id, 'status': sampling.status,
            'created_at': sampling.created_at, 'seed': sampling.seed,
            'surplus_minutes': plan['surplus_minutes'], 'leftover_minutes': plan['leftover_minutes'],
            'replicates': plan['replicates'], 'shots': plan['shots'], 'estimate': plan['estimate']}


def get_sampling(session, run_id, actor):
    get_run(session, run_id, actor)
    sampling = session.scalar(select(Sampling).where(Sampling.run_id == run_id))
    if sampling is None:
        raise LookupError('找不到抽测计划')
    return sampling


def create_sampling(session, run_id, actor):
    run, _ = get_run(session, run_id, actor)
    existing = session.scalar(select(Sampling).where(Sampling.run_id == run_id))
    if existing is not None:
        return sampling_info(existing), False
    if run.status != RunStatus.COMPLETED:
        raise HTTPException(409, '运行计算完成后才能安排顺延镜头抽测')
    queue = next((table for table in run.result['tables'] if table['key'] == 'shift_queue'), None)
    if queue is None:
        raise LookupError('运行结果缺少交接工时单')
    plan = plan_sampling(queue['rows'], run.settings['shift_minutes'], seed=run_id)
    sampled = any(shot['sampled'] for shot in plan['shots'])
    sampling = Sampling(run_id=run_id, created_by=actor.id, created_at=utc_stamp(),
                        status=SamplingStatus.COLLECTING if sampled else SamplingStatus.ESTIMATED,
                        seed=run_id, plan=plan)
    session.add(sampling)
    record(session, 'sampling.created', run_id, actor.id)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        # 同一班并发提交的抽测只保留先到的一份，工位余量只占一份。
        return sampling_info(get_sampling(session, run_id, actor)), False
    return sampling_info(sampling), True


def record_actuals(session, run_id, payload, actor):
    get_run(session, run_id, actor)
    sampling = session.scalar(select(Sampling).where(Sampling.run_id == run_id).with_for_update())
    if sampling is None:
        raise LookupError('找不到抽测计划，请先提交抽测')
    plan = deepcopy(sampling.plan)
    shots = {shot['id']: shot for shot in plan['shots']}
    changed = False
    for entry in payload.measurements:
        shot = shots.get(entry.shot_id)
        if shot is None or not shot['sampled']:
            raise ValueError(f'镜头 {entry.shot_id} 不在本次入样清单，不能登记实测工时。')
        if shot['actual_minutes'] is not None:
            if shot['actual_minutes'] != entry.actual_minutes:
                raise HTTPException(409, f'镜头 {entry.shot_id} 的实测工时已登记，重报不会改动。')
            continue
        shot['actual_minutes'] = entry.actual_minutes
        shot['status'] = STATUS_MEASURED
        changed = True
    estimate = estimate_coverage(plan['shots'])
    if estimate is not None and sampling.status != SamplingStatus.ESTIMATED:
        plan['estimate'] = estimate
        sampling.status = SamplingStatus.ESTIMATED
        record(session, 'sampling.estimated', run_id, actor.id)
    elif changed:
        record(session, 'sampling.measured', run_id, actor.id)
    sampling.plan = plan
    session.commit()
    return sampling_info(sampling)
