"""Демо-стенд PostgreSQL. Из backend: python -m scripts.seed_demo init|reset|check|serve."""

import argparse
import json
import re
import secrets
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

import psycopg
import uvicorn
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from app.core.config import REPO_ROOT, get_settings
from app.reporting import service
from app.reporting.models import Job
from scripts.demo_scenarios import inventory, prepare, require

SOURCE = "edustat"
TEMPLATE = "edustat_demo_template"
DEMO = "edustat_demo"
ROOT = REPO_ROOT / "demo_reports"
MARK = "edustat-demo-v1"
LOCK = "edustat.seed_demo"


def source_url() -> URL:
    cfg = get_settings()
    url = make_url(cfg.database_url)
    require(url.drivername == "postgresql+psycopg" and url.database == SOURCE
            and url.host in ("localhost", "127.0.0.1", "::1") and not url.query,
            "Нужна локальная исходная БД edustat с обычным URL PostgreSQL без параметров")
    require(make_url(cfg.test_database_url).database not in (DEMO, TEMPLATE, SOURCE),
            "Рабочую базу и демо-базы нельзя использовать как тестовую БД")
    require(not ROOT.is_symlink() and not ROOT.is_junction()
            and not cfg.report_dir.resolve().is_relative_to(ROOT),
            "Каталог demo_reports должен быть отдельным локальным каталогом")
    return url


def execute(conn, command, *names):
    return conn.execute(sql.SQL(command).format(*map(sql.Identifier, names)))


def info(conn, name):
    return conn.execute("""
        SELECT oid, datallowconn, shobj_description(oid, 'pg_database')
        FROM pg_database WHERE datname=%s
    """, (name,)).fetchone()


def managed(conn, name):
    require(name in (DEMO, TEMPLATE), "Недопустимое имя демо-базы")
    row = info(conn, name)
    require(row, f"Нет {name}. Сначала выполните init")
    oid, accessible, comment = row
    require(comment and comment.startswith(f"{MARK}:{name}:{oid}:"),
            f"База {name} не принадлежит seed_demo. Операция отменена")
    require(accessible == (name == DEMO), f"Изменён режим доступа к {name}")
    return oid, json.loads(comment.split(":", 3)[3])


def drop_temporary(conn, name, oid):
    # Даже при ошибке не удаляем ни постоянное имя, ни чужой объект с совпавшим именем.
    require(re.fullmatch(r"edustat_demo_(build|old)_[0-9a-f]{32}", name)
            and info(conn, name)[0] == oid, "Попытка удаления посторонней БД")
    execute(conn, "DROP DATABASE {}", name)


def remove_files(folder: Path) -> None:
    if not folder.exists():
        return
    require(folder.parent == ROOT and folder.name.isdecimal() and not folder.is_symlink()
            and not folder.is_junction(), "Неверный каталог отчётов")
    for path in folder.iterdir():
        if re.fullmatch(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\.(xlsx|part)", path.name):
            path.unlink()
    if not any(folder.iterdir()):
        folder.rmdir()


@contextmanager
def sessions(url, name, oid):
    cfg = get_settings()
    previous = cfg.report_dir
    engine = create_engine(url.set(database=name))
    try:
        cfg.report_dir = ROOT / str(oid)
        factory = sessionmaker(engine, expire_on_commit=False)
        with factory() as db:
            actual = db.scalar(text("SELECT oid FROM pg_database WHERE datname=current_database()"))
            require(actual == oid, "Подключение ведёт в другую базу")
        yield factory
    finally:
        cfg.report_dir = previous
        engine.dispose()


def check_reports(db):
    jobs = db.scalars(select(Job)).all()
    require(len(jobs) == 2 and {j.report_type for j in jobs} == {"GROUP_PERFORMANCE", "RISK_SUMMARY"},
            "Ожидаются два исходных отчёта. Выполните reset")
    for job in jobs:
        path = service.file_path(job.report_id)
        require(job.status == "READY" and job.expires_at > datetime.now(UTC)
                and job.file_path == path.name and path.is_file(), "Нет свежего XLSX. Выполните reset")
        with ZipFile(path) as book:
            require("xl/workbook.xml" in book.namelist() and book.testzip() is None, "Повреждён XLSX")
    linked = db.scalar(text("""
        SELECT count(DISTINCT r.report_id) FROM notification.notification n JOIN reporting.report r
          ON n.staff_id=r.staff_id AND n.link='/reports/' || r.report_id::text
         WHERE n.type='REPORT_READY' AND NOT n.is_read
    """))
    require(linked == 2, "Нет пары непрочитанных уведомлений о готовых отчётах. Выполните reset")


def restore(factory, expected):
    with factory.begin() as db:
        require(inventory(db) == expected, "Эталон изменился. Замена демо-базы отменена")
        # Сохраняем возраст открытых мер при показе через несколько недель после init.
        db.execute(text("""
            UPDATE analytics.risk_case SET in_progress_at = in_progress_at +
                greatest(interval '0', now() - (SELECT max(created_at) FROM notification.notification))
             WHERE status='IN_PROGRESS' AND reminded_at IS NULL
        """))
        ids = db.scalars(select(Job.report_id).where(Job.status == "QUEUED")).all()
        require(len(ids) == 2, "В эталоне нет пары заданий XLSX")
        db.execute(text("UPDATE reporting.report SET created_at=now(), expires_at=now()+interval '7 days'"))
    for report_id in ids:
        service.generate(factory, report_id)
    with factory() as db:
        check_reports(db)


def build(conn, url, target):
    """Готовим замену под уникальным именем. Переименование обеих баз — одна транзакция."""
    require(target in (TEMPLATE, DEMO), "Можно подготовить только демо-базы")
    old_oid = None
    if target == TEMPLATE:
        require(not info(conn, TEMPLATE) and not info(conn, DEMO),
                "Стенд уже существует. Для повторного показа используйте reset")
        source = SOURCE
    else:
        source = TEMPLATE
        _, expected = managed(conn, TEMPLATE)
        if info(conn, DEMO):
            old_oid, _ = managed(conn, DEMO)
            require(not conn.execute("SELECT 1 FROM pg_stat_activity WHERE datname=%s", (DEMO,)).fetchone(),
                    "Закройте подключения к edustat_demo и повторите reset")
    temp = "edustat_demo_build_" + uuid4().hex
    old = "edustat_demo_old_" + uuid4().hex
    execute(conn, "CREATE DATABASE {} TEMPLATE {}", temp, source)
    oid = info(conn, temp)[0]
    folder = ROOT / str(oid)
    created = False
    try:
        if target == DEMO:
            folder.mkdir(parents=True, exist_ok=False)
            created = True
        with sessions(url, temp, oid) as factory:
            if target == TEMPLATE:
                with factory.begin() as db:
                    prepare(db)
                    db.flush()
                    expected = inventory(db)
            else:
                restore(factory, expected)
        comment = f"{MARK}:{target}:{oid}:" + json.dumps(expected)
        with conn.transaction():
            if old_oid:
                require(managed(conn, DEMO)[0] == old_oid, "База изменилась во время сборки")
                execute(conn, "ALTER DATABASE {} RENAME TO {}", DEMO, old)
            execute(conn, "ALTER DATABASE {} RENAME TO {}", temp, target)
            conn.execute(sql.SQL("COMMENT ON DATABASE {} IS {}").format(
                sql.Identifier(target), sql.Literal(comment)))
            if target == TEMPLATE:
                execute(conn, "ALTER DATABASE {} ALLOW_CONNECTIONS false", TEMPLATE)
    except BaseException:
        if info(conn, temp):
            drop_temporary(conn, temp, oid)
            if created:
                remove_files(folder)
        raise
    if old_oid:
        drop_temporary(conn, old, old_oid)
        remove_files(ROOT / str(old_oid))


def check(conn, url):
    _, expected = managed(conn, TEMPLATE)
    oid, baseline = managed(conn, DEMO)
    with sessions(url, DEMO, oid) as factory, factory() as db:
        stats = inventory(db)
        require(stats == expected == baseline, "Состояние отличается от эталона. Выполните reset")
        check_reports(db)
        print(f"Модель {stats['model']}, студентов {stats['students']}, прогнозов {stats['predictions']}")
        print(f"ИНБО-05-24: {stats['levels']}, для показа случай №{stats['live']}")
        print("Случаи:", stats["cases"])
        print("Уведомления без XLSX:", stats["notices"])
        if "RISK_CASE_OVERDUE" not in stats["notices"]:
            print("Нет напоминания: на момент подготовки не было случая в работе старше 14 дней.")
        print("Два отчёта XLSX доступны. Стенд готов к показу.")


def run(command):
    url = source_url()
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as control:
            conn = control.connection.driver_connection
            require(conn.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (LOCK,)).fetchone()[0],
                    "Стенд занят. Остановите demo API (Ctrl+C) или дождитесь другой команды")
            if command == "serve":
                oid, _ = managed(conn, DEMO)
                cfg = get_settings()
                cfg.database_url = url.set(database=DEMO).render_as_string(hide_password=False)
                cfg.report_dir = ROOT / str(oid)
                cfg.jwt_secret = SecretStr(secrets.token_hex(32))
                print("EduStat · edustat_demo · http://127.0.0.1:8000/docs")
                uvicorn.run("app.main:app", host="127.0.0.1", port=8000)
                return
            if command == "init":
                build(conn, url, TEMPLATE)
            if command in ("init", "reset"):
                build(conn, url, DEMO)
            check(conn, url)
    finally:
        admin.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["init", "reset", "check", "serve"])
    try:
        run(parser.parse_args().command)
    except psycopg.errors.ObjectInUse:
        parser.exit(1, "Закройте подключения к копируемой базе, включая API и SQL-клиенты.\n")
    except (RuntimeError, OSError, ValueError, BadZipFile, psycopg.Error, SQLAlchemyError) as exc:
        parser.exit(1, f"Демо-стенд: {exc}\n")
