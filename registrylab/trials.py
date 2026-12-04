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
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from . import checks, generate, migrate
from .config import RESULTS, ROOT, code_version, load
from .services import mongo, pg, require_up, reset_target

UK = migrate.UK

TITLES = {
    "A": "Normal import: the record, its links and its history arrive intact",
    "B": "Killed mid-batch, then resumed: no duplicate, no lost event",
    "C": "A wrong owner. Matching counts. A blocked migration.",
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


PRIVATE = ("owners", "payments", "audit_events", "dogs", "litters", "ownership_transfers", "legacy_links",
           "stripe_events", "migration_checkpoints")


def _as(role, owner, sql, args=()):
    """One query under a database role, with the token subject set: the row
    count, or 'denied' when the role has no right on the table."""
    with pg() as conn:
        try:
            with conn.transaction():
                conn.execute("set local role %s" % role)
                conn.execute("select set_config('request.jwt.claim.sub', %s, true)", [str(owner)])
                return conn.execute(sql, list(args)).fetchone()[0]
        except Exception as e:
            if "permission denied" in str(e):
                return "denied"
            raise


def _rls(meta):
    owner = migrate.uid("owner", meta["owner_now"])
    db = mongo().registry
    own_src = db.payments.count_documents({"userId": meta["owner_now"]})
    other = db.payments.find_one({"userId": meta["owner_before"]})
    own = _as("authenticated", owner, "select count(*) from payments")
    other_n = _as("authenticated", owner, "select count(*) from payments where id = %s", [migrate.uid("payment", other["_id"])])
    closed = {role: {t: _as(role, owner, "select count(*) from %s" % t) for t in PRIVATE
                     if not (role == "authenticated" and t == "payments")} for role in ("anon", "authenticated")}
    all_closed = all(v == "denied" for r in closed.values() for v in r.values())
    with pg() as conn:
        rls_on = conn.execute("select count(*) from pg_class c join pg_namespace n on n.oid=c.relnamespace "
                              "where n.nspname='public' and c.relkind='r' and c.relrowsecurity").fetchone()[0]
        tables = conn.execute("select count(*) from pg_tables where schemaname='public'").fetchone()[0]
    return {"role": "authenticated", "policy": "owner_reads_own_payments",
            "own_payments_in_source": own_src, "own_payments_visible": own,
            "other_owner_payment": other["providerRef"][:12] + "…", "other_owner_payment_visible": other_n,
            "tables_with_rls": rls_on, "tables": tables, "closed_to_public_roles": closed,
            "status": "pass" if (own == own_src and own_src > 0 and other_n == 0 and all_closed
                                  and rls_on == tables) else "fail"}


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
                                    to_char(t.transferred_at at time zone 'Europe/London','YYYY-MM-DD'), t.transfer_code
                                    from ownership_transfers t join owners f on f.id=t.from_owner
                                    join owners o on o.id=t.to_owner join dogs d on d.id=t.dog_id
                                    where d.legacy_id=%s order by seq""", [str(dog["_id"])]).fetchall()
        prow = conn.execute("select provider_ref, amount_minor, currency from payments where legacy_id=%s",
                            [str(pay["_id"])]).fetchone() if pay else None
        audit = conn.execute("""select action, to_char(at at time zone 'Europe/London','YYYY-MM-DD') from audit_events
                                where entity='dog' and entity_legacy_id=%s order by at""", [str(dog["_id"])]).fetchall()
    src_doc = {k: v for k, v in dog.items()}
    return {
        "source_document": json.loads(json.dumps(src_doc, default=str)),
        "target": {"dog_id": str(row[0]), "reg_no": row[1], "name": row[2], "sire": row[3], "dam": row[4],
                   "owner": row[5], "certificate_path": row[6],
                   "transfers": [{"seq": t[0], "from": t[1] or t[2], "to": t[3], "date": t[4], "code": t[5]}
                                 for t in transfers],
                   "payment": {"provider_ref": prow[0], "amount_minor": prow[1], "currency": prow[2]} if prow else None,
                   "audit_events": [{"action": a[0], "date": a[1]} for a in audit]},
        "breeder_kennel": users[meta["breeder"]]["kennel"]["name"],
        "legacy_certificate_path": dog["documents"][0]["path"],
        "created_at_uk": dog["createdAt"].astimezone(UK).strftime("%Y-%m-%d"),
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
                        "expected": "gate PASS; RLS: own payments visible, another owner's payment invisible, "
                                    "every other table closed to anon and authenticated",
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
    edited = _rerun_after_edit(cfg)
    ok = (killed_during is not None and worker_state == ["idle in transaction"] and not after_kill["half_batch_visible"] and rec_resume["gate"] == "PASS"
          and rec_rerun["gate"] == "PASS" and same and edited["status"] == "pass")
    return _write("B", {"started_at": started, "finished_at": _now(), "after_kill": after_kill,
                        "resume": resume, "reconciliation_after_resume": rec_resume,
                        "full_rerun_without_checkpoints": rerun, "reconciliation_after_rerun": rec_rerun,
                        "fingerprints_identical_after_rerun": same,
                        "rerun_after_source_edit": edited,
                        "expected": "killed batch rolled back whole; resume and full rerun both PASS with identical "
                                    "fingerprints; a full rerun after source edits PASS",
                        "outcome": "as expected" if ok else "unexpected"})


def _rerun_after_edit(cfg):
    """Records edited in the source after the first copy (a catch-up pass):
    a payment's purpose and reference, an audit event, and a date of birth
    re-saved at UK midnight in summer time (23:00 UTC the day before). A full
    rerun without checkpoints must converge, and the UK date must hold."""
    db = mongo().registry
    pay = db.payments.find_one({"purpose": "litter_registration"})
    ev = db.audit_log.find_one({"action": "owner.signed_in"})
    dog = next(x for x in db.dogs.find({"transfers.0": {"$exists": True}}).sort("_id", 1)
               if x["dob"].month in (5, 6, 7, 8))
    uk_day = dog["dob"].astimezone(UK).strftime("%Y-%m-%d")
    try:
        db.payments.update_one({"_id": pay["_id"]}, {"$set": {"purpose": "litter_registration_corrected",
                                                             "reference": "corrected-" + pay["reference"]}})
        db.audit_log.update_one({"_id": ev["_id"]}, {"$set": {"action": "owner.signed_in_mobile"}})
        db.dogs.update_one({"_id": dog["_id"]}, {"$set": {"dob": dog["dob"] - timedelta(hours=1)}})
        with pg() as conn:
            conn.execute("delete from migration_checkpoints")
            conn.commit()
        run = migrate.run(cfg)
        rec = checks.reconcile(cfg)
        with pg() as conn:
            got = conn.execute("select p.purpose, p.reference, (select action from audit_events where legacy_id=%s), "
                               "(select to_char(born_on,'YYYY-MM-DD') from dogs where legacy_id=%s) "
                               "from payments p where p.legacy_id=%s", [str(ev["_id"]), str(dog["_id"]), str(pay["_id"])]).fetchone()
    finally:
        db.payments.replace_one({"_id": pay["_id"]}, pay)
        db.audit_log.replace_one({"_id": ev["_id"]}, ev)
        db.dogs.replace_one({"_id": dog["_id"]}, dog)
    ok = (rec["gate"] == "PASS" and got[0] == "litter_registration_corrected" and got[1].startswith("corrected-")
          and got[2] == "owner.signed_in_mobile" and got[3] == uk_day)
    return {"edited": ["payment purpose and reference", "audit event action",
                       "date of birth re-saved at UK midnight, summer time"],
            "dog": dog["regNo"], "dob_stored": (dog["dob"] - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "born_on_in_target": got[3], "uk_date": uk_day, "seconds": run["seconds"],
            "gate": rec["gate"], "blocked_by": rec["blocked_by"], "status": "pass" if ok else "fail"}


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
    second = _kennel_fault(cfg, src, meta)
    ok = (rec["gate"] == "BLOCKED" and counts["status"] == "pass" and owner_fail["status"] == "fail" and pinned
          and second["status"] == "pass")
    return _write("C", {"started_at": started, "finished_at": _now(), "injected": {
        "dog_reg_no": dog["regNo"], "dog_name": dog["name"], "true_owner": names[meta["owner_now"]],
        "owner_written": names[meta["owner_before"]]}, "migration": run, "reconciliation": rec,
        "counts_identical": counts["status"] == "pass", "second_mutation": second,
        "expected": "counts identical, gate BLOCKED, discrepancy pinned to the owner link of the injected dog; "
                    "a flipped kennel approval also blocks",
        "outcome": "as expected" if ok else "unexpected"})


def _kennel_fault(cfg, src, meta):
    """Second mutation, on a field the first version of this lab carried
    nowhere: the breeder's kennel approval is written inverted."""
    reset_target()
    migrate.run(cfg, migrate.Options(fault_kennel_owner=meta["breeder"]))
    rec = checks.reconcile(cfg, src)
    owners = next(c for c in rec["checks"] if c["id"] == "facts:owners")
    counts = next(c for c in rec["checks"] if c["id"] == "counts")
    breeder = mongo().registry.users.find_one({"_id": meta["breeder"]})
    pinned = [d for d in owners["diff"] if d["field"] == "kennel approved"]
    ok = rec["gate"] == "BLOCKED" and counts["status"] == "pass" and len(pinned) == 1
    return {"injected": "kennel approval of %s written inverted" % breeder["kennel"]["name"],
            "gate": rec["gate"], "blocked_by": rec["blocked_by"], "counts_identical": counts["status"] == "pass",
            "diff": pinned, "status": "pass" if ok else "fail"}


def _event(customer, event_id, qty=5):
    return {"id": event_id, "type": "checkout.session.completed",
            "data": {"object": {"customer": customer, "metadata": {"product": "pedigree_pack", "quantity": qty}}}}


class RetryLater(Exception):
    """The effect could not be applied: nothing is recorded, and the endpoint
    answers 503 so the payment provider delivers the event again later."""


def handle_event(event):
    """Ledger first: the event id is recorded in the same transaction as its
    effect. If the customer is not in the target yet (an event arriving during
    the copy), the transaction rolls back, ledger row included, and the
    caller answers with an error so the provider retries."""
    with pg() as conn:
        with conn.transaction():
            got = conn.execute("insert into stripe_events (event_id, type) values (%s, %s) on conflict do nothing "
                               "returning event_id", [event["id"], event["type"]]).fetchone()
            if got is None:
                return "duplicate ignored"
            obj = event["data"]["object"]
            cur = conn.execute("update owners set pack_credits = pack_credits + %s where stripe_customer_id = %s",
                               [obj["metadata"]["quantity"], obj["customer"]])
            if cur.rowcount != 1:
                raise RetryLater("customer %s not in the target yet" % obj["customer"])
            return "applied"


def deliver(event):
    """What the webhook endpoint answers: (HTTP status, reply)."""
    try:
        return 200, handle_event(event)
    except RetryLater:
        return 503, "not recorded, provider will retry"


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
    meta = featured()
    users = mongo().registry.users
    cus = users.find_one({"_id": meta["owner_now"]})["stripeCustomerId"]
    ctrl = users.find_one({"_id": meta["owner_before"]})["stripeCustomerId"]
    early_cus = users.find_one({"_id": meta["breeder"]})["stripeCustomerId"]
    q = lambda c: pg().execute("select pack_credits from owners where stripe_customer_id=%s", [c]).fetchone()[0]
    ledger_n = lambda e: pg().execute("select count(*) from stripe_events where event_id=%s", [e]).fetchone()[0]
    # An event that arrives before its customer has been copied to the target.
    early = _event(early_cus, "evt_test_lab_0003")
    during = deliver(early)
    during_ledger = ledger_n("evt_test_lab_0003")
    migrate.run(cfg)
    early_before = q(early_cus)
    retry = deliver(early)
    again = deliver(early)
    not_yet = {"first_delivery": {"status": during[0], "reply": during[1], "ledger_rows": during_ledger},
               "retry_after_copy": {"status": retry[0], "reply": retry[1]},
               "third_delivery": {"status": again[0], "reply": again[1]},
               "credits_added": q(early_cus) - early_before, "ledger_rows": ledger_n("evt_test_lab_0003")}
    not_yet["status"] = "pass" if (during[0] == 503 and during_ledger == 0 and retry == (200, "applied")
                                   and again == (200, "duplicate ignored") and not_yet["credits_added"] == 5
                                   and not_yet["ledger_rows"] == 1) else "fail"
    before, ctrl_before = q(cus), q(ctrl)
    replies = _deliver_twice(handle_event, _event(cus, "evt_test_lab_0001"))
    ctrl_replies = _deliver_twice(handle_event_naive, _event(ctrl, "evt_test_lab_0002"))
    after, ctrl_after = q(cus), q(ctrl)
    ledger = pg().execute("select count(*) from stripe_events where event_id='evt_test_lab_0001'").fetchone()[0]
    ok = after - before == 5 and ledger == 1 and ctrl_after - ctrl_before == 10 and not_yet["status"] == "pass"
    return _write("D", {"started_at": started, "finished_at": _now(), "customer_not_yet_copied": not_yet,
                        "event": _event("cus_test_…", "evt_test_lab_0001"),
                        "with_event_ledger": {"deliveries": 2, "replies": replies, "credits_added": after - before,
                                              "ledger_rows": ledger},
                        "control_without_ledger": {"deliveries": 2, "replies": ctrl_replies,
                                                   "credits_added": ctrl_after - ctrl_before},
                        "expected": "with the ledger +5 once; the control without it shows +10, so the test can fail; "
                                    "an event for a customer not yet copied is not recorded, answered 503, applied on retry",
                        "outcome": "as expected" if ok else "unexpected"})


class _CertHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_HEAD(self):
        self.do_GET(body=False)

    def do_GET(self, body=True):
        # Printed links carry query strings (?src=qr), a trailing slash or capitals.
        path = urlsplit(self.path).path.rstrip("/").lower()
        with pg() as conn:
            link = conn.execute("select new_path from legacy_links where legacy_path=%s", [path]).fetchone()
            if link:
                self.send_response(301)
                self.send_header("Location", link[0])
                self.end_headers()
                return
            row = conn.execute("select reg_no, name, legacy_id from dogs where certificate_path=%s", [path]).fetchone()
        if not row:
            self.send_response(404)
            self.end_headers()
            return
        html = ('<!doctype html><title>Certificate %s</title><h1>%s</h1><p data-dog="%s">%s</p>'
                % (row[0], row[1], row[2], row[0])).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html)))
        self.end_headers()
        if body:
            self.wfile.write(html)


def _walk(base, path):
    """Follow one old link over HTTP: (first status, redirects, final status, final body)."""
    first = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", base + path],
                           capture_output=True, text=True).stdout
    out = subprocess.run(["curl", "-sL", "-w", "\n%{http_code} %{num_redirects}", base + path],
                         capture_output=True, text=True).stdout
    body, last = out.rsplit("\n", 1)
    final, redirects = last.split()
    return first, int(redirects), final, body


def trial_E(cfg):
    require_up()
    ensure_source(cfg)
    reset_target()
    started = _now()
    migrate.run(cfg)
    meta = featured()
    db = mongo().registry
    dog = db.dogs.find_one({"_id": meta["dog"]})
    legacy = dog["documents"][0]["path"]
    server = ThreadingHTTPServer(("127.0.0.1", 0), _CertHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % port
    right_dog = lambda body, d: ('data-dog="%s"' % d["_id"]) in body and d["regNo"] in body
    try:
        head = subprocess.run(["curl", "-sI", base + legacy], capture_output=True, text=True).stdout
        follow = subprocess.run(["curl", "-sIL", "-o", "/dev/null", "-w", "%{http_code} %{num_redirects} %{url_effective}",
                                 base + legacy], capture_output=True, text=True).stdout
        variants = []
        for label, v in (("as printed", legacy), ("with ?src=qr", legacy + "?src=qr"), ("trailing slash", legacy + "/"),
                         ("capitals", "/certificates/" + legacy.rsplit("/", 1)[1].upper())):
            first, redirects, final, body = _walk(base, v)
            variants.append({"variant": label, "path": v, "first": first, "final": final,
                             "right_dog": right_dog(body, dog)})
        import random
        rng = random.Random(cfg["data"]["seed"] + 7)
        docs = list(db.dogs.find({}, {"documents": 1, "regNo": 1}))
        sample = rng.sample(docs, min(cfg["run"]["samples"], len(docs)))
        walks = []
        for d in sample:
            first, redirects, final, body = _walk(base, d["documents"][0]["path"])
            walks.append((first, final, right_dog(body, d)))
    finally:
        server.shutdown()
    with pg() as conn:
        mapped = conn.execute("select count(*) from legacy_links").fetchone()[0]
    first_status = head.splitlines()[0].strip() if head else ""
    location = next((l.split(":", 1)[1].strip() for l in head.splitlines() if l.lower().startswith("location:")), "")
    good = sum(1 for w in walks if w == ("301", "200", True))
    ok = (" 301" in first_status and follow.startswith("200 1") and mapped == len(docs)
          and good == len(walks) and all(v["first"] == "301" and v["final"] == "200" and v["right_dog"] for v in variants))
    return _write("E", {"started_at": started, "finished_at": _now(),
                        "legacy_path": legacy, "first_response": first_status, "location": location,
                        "after_following": follow.replace(base, ""),
                        "old_links_in_source": len(docs), "old_links_mapped": mapped,
                        "link_variants": variants,
                        "http_sample": {"links": len(walks), "301_then_200_right_dog": good},
                        "expected": "every old link mapped; 301 to the new path, then 200 with the right dog, "
                                    "also with a query string, a trailing slash or capitals",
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
