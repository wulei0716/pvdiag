"""轻量作业队列：排队 → 领取 → 成功/失败重排，失败作业在 doctor 里可见。"""
from datetime import date, timedelta

from pvdiag import jobs
from pvdiag.config import Settings
from pvdiag.storage import Store


def _env(tmp_path):
    s = Settings(data_dir=tmp_path / "data")
    s.ensure_dirs()
    return s, Store(s.db_path, s.samples_dir)


def test_job_lifecycle_done(tmp_path):
    s, store = _env(tmp_path)
    job_id = store.enqueue_job("demo", {"n": 1})
    claimed = store.claim_jobs(limit=5)
    assert [j["job_id"] for j in claimed] == [job_id] and claimed[0]["status"] == "running"
    store.finish_job(job_id, "done", "ok")
    assert store.job_counts() == {"done": 1}
    store.close()


def test_failed_job_retries_with_backoff_then_fails(tmp_path, monkeypatch):
    s, store = _env(tmp_path)

    def boom(settings, payload):
        raise RuntimeError("磁盘满")

    monkeypatch.setitem(jobs.HANDLERS, "boom", boom)
    job_id = store.enqueue_job("boom", {}, max_attempts=2)
    stats = jobs.run_jobs(s, store, limit=1)
    assert stats["retried"] == 1
    row = store.recent_jobs(limit=1).iloc[0]
    assert row["status"] == "pending" and row["attempts"] == 1 and "磁盘满" in row["last_error"]
    # 退避时间在未来 → 立刻再跑不会被领取
    assert not store.claim_jobs(limit=1)
    # 时间推后再跑 → 达到 max_attempts 判失败
    from pvdiag.clock import now as _now
    future = (_now() + timedelta(hours=1)).isoformat()
    stats = jobs.run_jobs(s, store, limit=1, now=future)
    assert stats["failed"] == 1
    assert store.recent_jobs(limit=1).iloc[0]["status"] == "failed"
    store.close()


def test_unknown_kind_fails_fast(tmp_path):
    s, store = _env(tmp_path)
    store.enqueue_job("nope")
    stats = jobs.run_jobs(s, store, limit=1)
    assert stats["unknown"] == 1 and store.job_counts() == {"failed": 1}
    store.close()


def test_register_default_jobs_is_idempotent(tmp_path):
    s, store = _env(tmp_path)
    jobs.register_default_jobs(store)
    jobs.register_default_jobs(store)
    kinds = store.query("SELECT kind FROM jobs")["kind"].tolist()
    assert sorted(kinds) == ["backup", "maintain"]
    store.close()


def test_doctor_reports_failed_jobs(tmp_path):
    from pvdiag.health import _jobs_check
    s, store = _env(tmp_path)
    store.enqueue_job("nope")
    jobs.run_jobs(s, store, limit=1)
    status, detail = _jobs_check(store)
    assert status == "warn" and "失败" in detail
    store.close()


def test_doctor_job_detail_mentions_latest(tmp_path):
    """doctor 的作业队列一项要带"最近一次作业"（kind/状态/时间），方便判断队列是否在动。"""
    from pvdiag.health import _jobs_check
    s, store = _env(tmp_path)
    store.enqueue_job("backup")
    stats = jobs.run_jobs(s, store, limit=1)      # backup handler 真实执行
    status, detail = _jobs_check(store)
    assert status == "ok" and "最近：" in detail and "backup" in detail
    store.close()
