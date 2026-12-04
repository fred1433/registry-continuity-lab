"""Start and stop the two local databases. Both listen on 127.0.0.1 only and
keep their files in .run/, so ./lab down followed by deleting .run/ removes
every trace."""
import os
import shutil
import subprocess
import time

import psycopg
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from .config import RUN, SQL, load

DB = "registry"


class LabError(Exception):
    pass


def ports():
    run = load()["run"]
    return run["mongo_port"], run["pg_port"]


def mongo(timeout_ms=1500):
    mport, _ = ports()
    return MongoClient("127.0.0.1", mport, serverSelectionTimeoutMS=timeout_ms, tz_aware=True)


def mongo_alive():
    try:
        mongo(800).admin.command("ping")
        return True
    except PyMongoError:
        return False


def pg(autocommit=False):
    _, pport = ports()
    try:
        return psycopg.connect(host="127.0.0.1", port=pport, user="postgres", dbname=DB,
                               autocommit=autocommit, connect_timeout=3)
    except psycopg.OperationalError as e:
        raise LabError("Postgres is not reachable on 127.0.0.1:%d. Run ./lab up first." % pport) from e


def pg_alive():
    try:
        pg().close()
        return True
    except LabError:
        return False


def require_up():
    missing = [n for n, ok in (("MongoDB", mongo_alive()), ("Postgres", pg_alive())) if not ok]
    if missing:
        raise LabError("%s not running. Start them with: ./lab up" % " and ".join(missing))


def doctor():
    rows = []
    for tool in ("mongod", "initdb", "pg_ctl", "postgres", "curl", "git"):
        path = shutil.which(tool)
        rows.append((tool, path or "MISSING"))
    return rows


def up():
    RUN.mkdir(exist_ok=True)
    mport, pport = ports()
    for tool in ("mongod", "initdb", "pg_ctl"):
        if not shutil.which(tool):
            raise LabError("%s not found on PATH. See README, 'Prerequisites'." % tool)
    if not mongo_alive():
        (RUN / "mongo").mkdir(exist_ok=True)
        log = open(RUN / "mongod.log", "ab")
        proc = subprocess.Popen(["mongod", "--dbpath", str(RUN / "mongo"), "--port", str(mport),
                                 "--bind_ip", "127.0.0.1", "--nounixsocket", "--quiet"],
                                stdout=log, stderr=log, start_new_session=True)
        (RUN / "mongod.pid").write_text(str(proc.pid))
        for _ in range(60):
            if mongo_alive():
                break
            time.sleep(0.25)
        else:
            raise LabError("mongod did not start; see .run/mongod.log")
    pgdata = RUN / "pg"
    if not (pgdata / "PG_VERSION").exists():
        subprocess.run(["initdb", "-D", str(pgdata), "-U", "postgres", "--auth=trust", "-E", "UTF8",
                        "--locale=C"], check=True, capture_output=True)
    status = subprocess.run(["pg_ctl", "-D", str(pgdata), "status"], capture_output=True)
    if status.returncode != 0:
        # TCP on 127.0.0.1 only; no Unix socket (its path length is capped and
        # a deep checkout directory would exceed it).
        started = subprocess.run(["pg_ctl", "-D", str(pgdata), "-l", str(RUN / "pg.log"), "-w", "-o",
                                  "-p %d -c listen_addresses=127.0.0.1 -c unix_socket_directories=''" % pport,
                                  "start"], capture_output=True, text=True)
        if started.returncode != 0:
            tail = (RUN / "pg.log").read_text(errors="replace").strip().splitlines()[-3:]
            raise LabError("Postgres did not start:\n  " + "\n  ".join(tail))
    admin = psycopg.connect(host="127.0.0.1", port=pport, user="postgres", dbname="postgres", autocommit=True)
    if not admin.execute("select 1 from pg_database where datname = %s", [DB]).fetchone():
        admin.execute("create database %s" % DB)
    admin.close()
    return mport, pport


def down():
    stopped = []
    if mongo_alive():
        try:
            mongo().admin.command("shutdown")
        except PyMongoError:
            pass
        stopped.append("MongoDB")
    pgdata = RUN / "pg"
    if pgdata.exists() and subprocess.run(["pg_ctl", "-D", str(pgdata), "status"], capture_output=True).returncode == 0:
        subprocess.run(["pg_ctl", "-D", str(pgdata), "-m", "fast", "-w", "stop"], check=True, capture_output=True)
        stopped.append("Postgres")
    pidfile = RUN / "mongod.pid"
    if pidfile.exists():
        pidfile.unlink()
    return stopped


def reset_target():
    """Empty target: schema, the example RLS policy, nothing else."""
    with pg(autocommit=True) as conn:
        conn.execute("drop schema if exists public cascade")
        conn.execute("create schema public")
        conn.execute((SQL / "local_supabase_shim.sql").read_text())
        conn.execute((SQL / "schema.sql").read_text())
        conn.execute((SQL / "rls.sql").read_text())
