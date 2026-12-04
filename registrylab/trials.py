"""The five trials. Each one starts from an empty target, runs for real, and
writes results/trial_<X>.json. Nothing here is mocked: the kill in B is a real
SIGKILL, the links in E are fetched over HTTP with curl."""
import json
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import checks, generate, migrate
from .config import RESULTS, ROOT, code_version, load
from .services import mongo, pg, require_up, reset_target

TITLES = {
    "A": "Normal import: the record, its links and its history arrive intact",
    "B": "Killed mid-batch, then resumed: no duplicate, no lost event",
    "C": "Wrong owner injected, counts identical: the cutover is blocked",
    "D": "Payment event delivered twice: the effect happens once",
    "E": "Old certificate links still resolve after the move",
}


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ensure_source(cfg):
    db = mongo().registry
    if db.dogs.estimated_document_count() == 0 or db.lab_meta.count_documents({"_id": "featured"}) == 0:
        return generate.seed(cfg)
    return None


def featured():
    return mongo().registry.lab_meta.find_one({"_id": "featured"})


def _counts():
    db = mongo().registry
    return {c: db[c].estimated_document_count() for c in ("users", "dogs", "litters", "payments", "audit_log")}


def _write(trial, payload):
    RESULTS.mkdir(exist_ok=True)
    payload.update({"trial": trial, "title": TITLES[trial], "code_version": code_version(),
                    "seed": load()["data"]["seed"], "fictional": True})
    (RESULTS / ("trial_%s.json" % trial)).write_text(json.dumps(payload, indent=2, default=str) + "\n")
    return payload


def _rls(meta):
    owner = migrate.uid("owner", meta["owner_now"])
    db = mongo().registry
    own_src = db.dogs.count_documents({"ownerId": meta["owner_now"]})
    other_dog = db.dogs.find_one({"ownerId": {"$ne": meta["owner_now"]}, "_id": meta["sire"]}) or \
        db.dogs.find_one({"ownerId": {"$ne": meta["owner_now"]}})
    with pg() as conn:
        with conn.transaction():
            conn.execute("set local role authenticated")
            conn.execute("select set_config('request.jwt.claim.sub', %s, true)", [str(owner)])
            visible = conn.execute("select count(*) from dogs").fetchone()[0]
            other = conn.execute("select count(*) from dogs where id = %s",
                                 [migrate.uid("dog", other_dog["_id"])]).fetchone()[0]
            role = conn.execute("select current_user").fetchone()[0]
    return {"role": role, "policy": "owner_reads_own_dogs",
            "own_dogs_in_source": own_src, "own_dogs_visible": visible,
            "other_owner_dog": other_dog["regNo"], "other_owner_dog_visible": other,
            "status": "pass" if (visible == own_src and own_src > 0 and other == 0) else "fail"}


def _featured_snapshot(meta):
    db = mongo().registry
    dog = db.dogs.find_one({"_id": meta["dog"]})
    users = {u["_id"]: u for u in db.users.find({"_id": {"$in": [meta["owner_now"], meta["owner_before"], meta["breeder"]]}})}
    pay = db.payments.find_one({"reference": dog["transfers"][-1]["code"]})
    with pg() as conn:
        row = conn.execute("""select d.id, d.reg_no, d.name, s.name, m.name, o.full_name, d.certificate_path
                              from dogs d left join dogs s on s.id=d.sire_id left join dogs m on m.id=d.dam_id
                              join owners o on o.id=d.owner_id where d.legacy_id=%s""", [str(dog["_id"])]).fetchone()
        transfers = conn.execute("""select t.seq, f.full_name, f.kennel_name, o.full_name,
                                    to_char(t.transferred_at at time zone 'UTC','YYYY-MM-DD'), t.transfer_code
                                    from ownership_transfers t join owners f on f.id=t.from_owner
                                    join owners o on o.id=t.to_owner join dogs d on d.id=t.dog_id
                                    where d.legacy_id=%s order by seq""", [str(dog["_id"])]).fetchall()
        prow = conn.execute("select provider_ref, amount_minor, currency from payments where legacy_id=%s",
                            [str(pay["_id"])]).fetchone() if pay else None
    src_doc = {k: v for k, v in dog.items()}
    return {
        "source_document": json.loads(json.dumps(src_doc, default=str)),
        "target": {"dog_id": str(row[0]), "reg_no": row[1], "name": row[2], "sire": row[3], "dam": row[4],
                   "owner": row[5], "certificate_path": row[6],
                   "transfers": [{"seq": t[0], "from": t[1] or t[2], "to": t[3], "date": t[4], "code": t[5]}
                                 for t in transfers],
                   "payment": {"provider_ref": prow[0], "amount_minor": prow[1], "currency": prow[2]} if prow else None},
        "breeder_kennel": users[meta["breeder"]]["kennel"]["name"],
        "legacy_certificate_path": dog["documents"][0]["path"],
    }


def trial_A(cfg):
    require_up()
    seeded = ensure_source(cfg)
    src = checks.source_facts()
    reset_target()
    started = _now()
    run = migrate.run(cfg)
    rec = checks.reconcile(cfg, src)
    rls = _rls(featured())
    rows = sum(p["source_docs"] for p in run["passes"] if p["pass"] in ("owners", "litters", "dogs", "payments", "audit_events"))
    outcome = "as expected" if rec["gate"] == "PASS" and rls["status"] == "pass" else "unexpected"
    return _write("A", {"started_at": started, "finished_at": _now(), "seeded_now": bool(seeded),
                        "source_counts": _counts(), "migration": run,
                        "throughput_docs_per_second": round(rows / run["seconds"], 1) if run["seconds"] else None,
                        "reconciliation": rec, "rls": rls, "featured": _featured_snapshot(featured()),
                        "expected": "gate PASS, RLS: own dogs visible, another owner's dog invisible",
                        "outcome": outcome})


def trial_B(cfg):
    require_up()
    ensure_source(cfg)
    src = checks.source_facts()
    reset_target()
    started = _now()
    env = dict(os.environ, LAB_SLOW_PASS="audit_events", LAB_SLOW_MS="2")
    proc = subprocess.Popen([sys.executable, "-m", "registrylab", "_migrate-worker"], cwd=ROOT, env=env,
                            stdout=subprocess.PIPE, text=True, bufsize=1)
    killed_during = None
    worker_state = None
    for line in proc.stdout:
        if line.startswith("BATCH_WRITTEN audit_events 4 "):
            time.sleep(0.15)                    # 4th batch written, its commit not reached
            with pg() as conn:
                worker_state = [r[0] for r in conn.execute(
                    "select state from pg_stat_activity where datname = current_database() and pid <> pg_backend_pid() "
                    "and backend_type = 'client backend'").fetchall()]
            proc.send_signal(signal.SIGKILL)
            killed_during = line.split()[1:]
            break
    proc.wait()
    with pg() as conn:
        ck = conn.execute("select rows_done, batches from migration_checkpoints where pass='audit_events'").fetchone()
        audit_rows = conn.execute("select count(*) from audit_events").fetchone()[0]
    after_kill = {"signal": "SIGKILL", "return_code": proc.returncode, "killed_in": " ".join(killed_during or []),
                  "worker_connection_state_at_kill": worker_state,
                  "checkpoint_rows": ck[0] if ck else 0, "checkpoint_batches": ck[1] if ck else 0,
                  "audit_rows_in_target": audit_rows,
                  "half_batch_visible": audit_rows != (ck[0] if ck else 0)}
    resume = migrate.run(cfg)
    rec_resume = checks.reconcile(cfg, src)
    # Third run with every checkpoint deleted: the upserts alone must hold.
    with pg() as conn:
        conn.execute("delete from migration_checkpoints")
        conn.commit()
    rerun = migrate.run(cfg)
    rec_rerun = checks.reconcile(cfg, src)
    same = rec_resume["fingerprints"] == rec_rerun["fingerprints"]
    ok = (killed_during is not None and worker_state == ["idle in transaction"] and not after_kill["half_batch_visible"] and rec_resume["gate"] == "PASS"
          and rec_rerun["gate"] == "PASS" and same)
    return _write("B", {"started_at": started, "finished_at": _now(), "after_kill": after_kill,
                        "resume": resume, "reconciliation_after_resume": rec_resume,
                        "full_rerun_without_checkpoints": rerun, "reconciliation_after_rerun": rec_rerun,
                        "fingerprints_identical_after_rerun": same,
                        "expected": "killed batch rolled back whole; resume and full rerun both PASS with identical fingerprints",
                        "outcome": "as expected" if ok else "unexpected"})


def trial_C(cfg):
    require_up()
    ensure_source(cfg)
    src = checks.source_facts()
    reset_target()
    meta = featured()
    started = _now()
    run = migrate.run(cfg, migrate.Options(fault_owner_dog=meta["dog"]))
    rec = checks.reconcile(cfg, src)
    dog = mongo().registry.dogs.find_one({"_id": meta["dog"]})
    counts = next(c for c in rec["checks"] if c["id"] == "counts")
    owner_fail = next(c for c in rec["checks"] if c["id"] == "facts:current_owner")
    names = {u["_id"]: u["fullName"] for u in mongo().registry.users.find({"_id": {"$in": [meta["owner_now"], meta["owner_before"]]}})}
    pinned = any(d["key"].startswith(dog["regNo"]) and d["field"] == "current owner" for d in owner_fail["diff"])
    ok = rec["gate"] == "BLOCKED" and counts["status"] == "pass" and owner_fail["status"] == "fail" and pinned
    return _write("C", {"started_at": started, "finished_at": _now(), "injected": {
        "dog_reg_no": dog["regNo"], "dog_name": dog["name"], "true_owner": names[meta["owner_now"]],
        "owner_written": names[meta["owner_before"]]}, "migration": run, "reconciliation": rec,
        "counts_identical": counts["status"] == "pass",
        "expected": "counts identical, gate BLOCKED, discrepancy pinned to the owner link of the injected dog",
        "outcome": "as expected" if ok else "unexpected"})


def _event(customer, event_id, qty=5):
    return {"id": event_id, "type": "checkout.session.completed",
            "data": {"object": {"customer": customer, "metadata": {"product": "pedigree_pack", "quantity": qty}}}}


def handle_event(event):
    """Ledger first: the event id is recorded in the same transaction as its effect."""
    with pg() as conn:
        with conn.transaction():
            got = conn.execute("insert into stripe_events (event_id, type) values (%s, %s) on conflict do nothing "
                               "returning event_id", [event["id"], event["type"]]).fetchone()
            if got is None:
                return "duplicate ignored"
            obj = event["data"]["object"]
            conn.execute("update owners set pack_credits = pack_credits + %s where stripe_customer_id = %s",
                         [obj["metadata"]["quantity"], obj["customer"]])
            return "applied"


def handle_event_naive(event):
    with pg() as conn:
        obj = event["data"]["object"]
        conn.execute("update owners set pack_credits = pack_credits + %s where stripe_customer_id = %s",
                     [obj["metadata"]["quantity"], obj["customer"]])
        conn.commit()
        return "applied"


def _deliver_twice(handler, event):
    out = []
    barrier = threading.Barrier(2)

    def go():
        barrier.wait()
        out.append(handler(event))
    threads = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    return sorted(out)


def trial_D(cfg):
    require_up()
    ensure_source(cfg)
    reset_target()
    started = _now()
    migrate.run(cfg)
    meta = featured()
    users = mongo().registry.users
    cus = users.find_one({"_id": meta["owner_now"]})["stripeCustomerId"]
    ctrl = users.find_one({"_id": meta["owner_before"]})["stripeCustomerId"]
    q = lambda c: pg().execute("select pack_credits from owners where stripe_customer_id=%s", [c]).fetchone()[0]
    before, ctrl_before = q(cus), q(ctrl)
    replies = _deliver_twice(handle_event, _event(cus, "evt_test_lab_0001"))
    ctrl_replies = _deliver_twice(handle_event_naive, _event(ctrl, "evt_test_lab_0002"))
    after, ctrl_after = q(cus), q(ctrl)
    ledger = pg().execute("select count(*) from stripe_events where event_id='evt_test_lab_0001'").fetchone()[0]
    ok = after - before == 5 and ledger == 1 and ctrl_after - ctrl_before == 10
    return _write("D", {"started_at": started, "finished_at": _now(),
                        "event": _event("cus_test_…", "evt_test_lab_0001"),
                        "with_event_ledger": {"deliveries": 2, "replies": replies, "credits_added": after - before,
                                              "ledger_rows": ledger},
                        "control_without_ledger": {"deliveries": 2, "replies": ctrl_replies,
                                                   "credits_added": ctrl_after - ctrl_before},
                        "expected": "with the ledger +5 once; the control without it shows +10, so the test can fail",
                        "outcome": "as expected" if ok else "unexpected"})


class _CertHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_HEAD(self):
        self.do_GET(body=False)

    def do_GET(self, body=True):
        with pg() as conn:
            link = conn.execute("select new_path from legacy_links where legacy_path=%s", [self.path]).fetchone()
            if link:
                self.send_response(301)
                self.send_header("Location", link[0])
                self.end_headers()
                return
            row = conn.execute("select reg_no, name from dogs where certificate_path=%s", [self.path]).fetchone()
        if not row:
            self.send_response(404)
            self.end_headers()
            return
        html = ("<!doctype html><title>Certificate %s</title><h1>%s</h1><p>%s</p>" % (row[0], row[1], row[0])).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html)))
        self.end_headers()
        if body:
            self.wfile.write(html)


def trial_E(cfg):
    require_up()
    ensure_source(cfg)
    reset_target()
    started = _now()
    migrate.run(cfg)
    meta = featured()
    db = mongo().registry
    legacy = db.dogs.find_one({"_id": meta["dog"]})["documents"][0]["path"]
    server = ThreadingHTTPServer(("127.0.0.1", 0), _CertHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % port
    try:
        head = subprocess.run(["curl", "-sI", base + legacy], capture_output=True, text=True).stdout
        follow = subprocess.run(["curl", "-sIL", "-o", "/dev/null", "-w", "%{http_code} %{num_redirects} %{url_effective}",
                                 base + legacy], capture_output=True, text=True).stdout
        import random
        rng = random.Random(cfg["data"]["seed"] + 7)
        paths = [d["documents"][0]["path"] for d in db.dogs.find({}, {"documents": 1})]
        sample = rng.sample(paths, min(cfg["run"]["samples"], len(paths)))
        codes = []
        for p in sample:
            r = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", base + p],
                               capture_output=True, text=True).stdout
            r2 = subprocess.run(["curl", "-sL", "-o", "/dev/null", "-w", "%{http_code}", base + p],
                                capture_output=True, text=True).stdout
            codes.append((r, r2))
    finally:
        server.shutdown()
    with pg() as conn:
        mapped = conn.execute("select count(*) from legacy_links").fetchone()[0]
    first_status = head.splitlines()[0].strip() if head else ""
    location = next((l.split(":", 1)[1].strip() for l in head.splitlines() if l.lower().startswith("location:")), "")
    ok = (" 301" in first_status and follow.startswith("200 1") and mapped == len(paths)
          and all(c == ("301", "200") for c in codes))
    return _write("E", {"started_at": started, "finished_at": _now(),
                        "legacy_path": legacy, "first_response": first_status, "location": location,
                        "after_following": follow.replace(base, ""),
                        "old_links_in_source": len(paths), "old_links_mapped": mapped,
                        "http_sample": {"links": len(codes), "301_then_200": sum(1 for c in codes if c == ("301", "200"))},
                        "expected": "301 to the new path, then 200; every old link mapped",
                        "outcome": "as expected" if ok else "unexpected"})


def determinism(cfg):
    require_up()
    a = {k: checks.fingerprint(v) for k, v in (generate.seed(cfg) and checks.source_facts()).items()}
    b = {k: checks.fingerprint(v) for k, v in (generate.seed(cfg) and checks.source_facts()).items()}
    archived = None
    path = RESULTS / "trial_A.json"
    if path.exists():
        fps = json.loads(path.read_text())["reconciliation"]["fingerprints"]
        archived = all(fps[k]["source"] == a[k] for k in a)
    out = {"seed": cfg["data"]["seed"], "two_generations_identical": a == b,
           "matches_archived_trial_A": archived, "fingerprints": a, "checked_at": _now(),
           "code_version": code_version()}
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "determinism.json").write_text(json.dumps(out, indent=2) + "\n")
    return out


TRIALS = {"A": trial_A, "B": trial_B, "C": trial_C, "D": trial_D, "E": trial_E}
