from fastapi import APIRouter, Response

from src.controllers.dependencies import Actor, Admin, Db, Writer
from src.controllers.report import report_csv, report_detail
from src.schemas.reviews import ReviewCreate, ReviewInfo
from src.schemas.runs import RunCreate, RunInfo
from src.schemas.sampling import ActualsSubmit, SamplingInfo
from src.services import reviews, runs, sampling

router = APIRouter(prefix='/runs')


@router.get('', response_model=list[RunInfo])
def list_all(session: Db, actor: Actor):
    return runs.list_runs(session, actor)


@router.post('', response_model=RunInfo, status_code=202)
def create(payload: RunCreate, session: Db, actor: Writer):
    return runs.create_run(session, payload, actor)


@router.get('/{run_id}')
def detail(run_id: int, session: Db, actor: Actor):
    return report_detail(session, run_id, actor)


@router.post('/{run_id}/review', response_model=ReviewInfo, status_code=201)
def review(run_id: int, payload: ReviewCreate, session: Db, actor: Admin):
    return reviews.submit(session, run_id, payload, actor)


@router.post('/{run_id}/sampling', response_model=SamplingInfo, status_code=201)
def create_sampling(run_id: int, session: Db, actor: Writer, response: Response):
    info, created = sampling.create_sampling(session, run_id, actor)
    if not created:
        response.status_code = 200
    return info


@router.get('/{run_id}/sampling', response_model=SamplingInfo)
def sampling_detail(run_id: int, session: Db, actor: Actor):
    return sampling.sampling_info(sampling.get_sampling(session, run_id, actor))


@router.post('/{run_id}/sampling/actuals', response_model=SamplingInfo)
def submit_actuals(run_id: int, payload: ActualsSubmit, session: Db, actor: Writer):
    return sampling.record_actuals(session, run_id, payload, actor)


@router.get('/{run_id}/export/{key}')
def export(run_id: int, key: str, session: Db, actor: Actor):
    return report_csv(session, run_id, key, actor)
