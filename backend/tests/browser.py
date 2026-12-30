"""Запуск Playwright на отдельной временной базе PostgreSQL: python -m tests.browser."""

import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import uvicorn
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url

from app.academic.models import Student, Subject
from app.analytics.models import ModelVersion, Prediction, PredictionFactor
from app.core.config import REPO_ROOT, get_settings
from app.core.db import get_engine, get_sessionmaker
from app.integration.models import Activity, ExamResult, SyncJob
from app.main import app
from app.risk_cases.service import apply_predictions
from scripts.seed import seed
from scripts.seed_users import seed_users
from tests.conftest import migration_files


def prepare():
    with get_engine().begin() as conn:
        for path in migration_files():
            conn.exec_driver_sql(path.read_text(encoding="utf-8"))
    with get_sessionmaker()() as db:
        seed(db)
        accounts = seed_users(db)
        subject = db.scalar(select(Subject.subject_id).filter_by(subject_name="Математический анализ"))
        model = ModelVersion(algorithm="demo", version="1", roc_auc=0.85)
        job = SyncJob(lms_source="demo", status="SUCCESS")
        db.add_all([model, job])
        db.flush()
        for i, score in enumerate([86, 62, 37, 28, 17, 12, 8]):
            email = f"student{17 + i:03d}@edu.example.ru"
            student = db.scalar(select(Student.student_id).filter_by(email=email))
            pair = dict(student_id=student, subject_id=subject)
            prediction = Prediction(**pair, model_version_id=model.model_version_id,
                                    risk_level="HIGH" if score > 40 else "MEDIUM" if score > 30 else "LOW",
                                    risk_probability=score / 100)
            db.add(prediction)
            db.flush()
            factors = [("missed_assignments", 2, "count"), ("activity_drop_14d", -0.42, "ratio"),
                       ("avg_score_pct", 54, "percent")]
            for rank, (factor, value, unit) in enumerate(factors, start=1):
                db.add(PredictionFactor(prediction_id=prediction.prediction_id, rank=rank,
                                        factor=factor, value=value, unit=unit))
            apply_predictions(db, [prediction.prediction_id])
            for w in range(8):
                day = get_settings().simulation_date - timedelta(weeks=w)
                when = datetime.combine(day, datetime.min.time(), UTC)
                meta = dict(**pair, sync_job_id=job.sync_job_id, lms_record_id=f"{i}-{w}")
                db.add(ExamResult(**meta, exam_type="TEST", score=[80, 77, 75, 68, 76, 62, 59, 53][w],
                                  max_score=100, exam_date=when))
                db.add(Activity(**meta, activity_type="LOGIN", action_count=10 + i + w, occurred_at=when))
        db.commit()
        return accounts


def run():
    settings = get_settings()
    url = make_url(settings.test_database_url)
    name = "edustat_ui_" + uuid.uuid4().hex
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn, tempfile.TemporaryDirectory() as files:
        conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
        try:
            settings.database_url = url.set(database=name).render_as_string(hide_password=False)
            settings.report_dir = Path(files)
            accounts = prepare()
            server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, access_log=False))
            thread = threading.Thread(target=server.run, daemon=True)
            thread.start()
            try:
                for _ in range(200):
                    if server.started:
                        break
                    time.sleep(0.05)
                if not server.started:
                    raise RuntimeError("Не удалось запустить тестовый API")
                port = server.servers[0].sockets[0].getsockname()[1]
                env = dict(os.environ, EDUSTAT_API=f"http://127.0.0.1:{port}",
                           UI_TEACHER=accounts["smirnov"], UI_DEAN=accounts["volkov"])
                subprocess.run([shutil.which("npm"), "test"], cwd=REPO_ROOT / "frontend", env=env, check=True)
            finally:
                server.should_exit = True
                thread.join(timeout=10)
        finally:
            get_engine().dispose()
            conn.exec_driver_sql(f'DROP DATABASE "{name}" WITH (FORCE)')


if __name__ == "__main__":
    run()
