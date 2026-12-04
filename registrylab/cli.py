"""./lab <command>   (run ./lab with no command for the list)"""
import argparse
import json
import sys

from .config import RESULTS, load
from .services import LabError, doctor, down, require_up, up

HELP = """commands:
  doctor              check that mongod, initdb, pg_ctl, postgres, curl and git are installed
  up                  start local MongoDB and Postgres (127.0.0.1 only, files in .run/)
  status              say what is running
  seed                regenerate the fictional source data from lab.toml (same seed, same data)
  trial A|B|C|D|E|all run one trial or all five; results go to results/trial_<X>.json
  results [A-E]       summary of the archived results, or the detail of one trial
  determinism         generate twice with the same seed and compare fingerprints
  down                stop both databases
"""


def _print_summary():
    rows = []
    for t in "ABCDE":
        p = RESULTS / ("trial_%s.json" % t)
        if not p.exists():
            rows.append((t, "not run yet", "", ""))
            continue
        r = json.loads(p.read_text())
        gate = (r.get("reconciliation") or r.get("reconciliation_after_rerun") or {}).get("gate", "")
        rows.append((t, r["outcome"], gate, r["title"]))
    for t, outcome, gate, title in rows:
        print("%s  %-12s %-8s %s" % (t, outcome, gate, title))


def _print_detail(t):
    p = RESULTS / ("trial_%s.json" % t)
    if not p.exists():
        print("No result for trial %s yet. Run: ./lab trial %s" % (t, t))
        return 1
    r = json.loads(p.read_text())
    print("Trial %s: %s" % (t, r["title"]))
    print("expected: %s" % r["expected"])
    print("outcome:  %s   (code %s, seed %s, finished %s)" % (r["outcome"], r["code_version"], r["seed"], r["finished_at"]))
    rec = r.get("reconciliation") or r.get("reconciliation_after_rerun")
    if rec:
        print("gate:     %s" % rec["gate"])
        for c in rec["checks"]:
            print("  [%s] %s" % ("ok " if c["status"] == "pass" else "FAIL", c["label"]))
            for d in c["diff"]:
                print("         %s  %s: source %s | target %s" % (d["key"], d["field"], d["source"], d["target"]))
    for key in ("rls", "after_kill", "rerun_after_source_edit", "injected", "second_mutation", "customer_not_yet_copied",
                "with_event_ledger", "control_without_ledger", "link_variants", "http_sample"):
        if key in r:
            print("%s: %s" % (key, json.dumps(r[key])))
    if "first_response" in r:
        print("old link: %s -> %s, then %s" % (r["legacy_path"], r["first_response"], r["after_following"]))
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["_migrate-worker"]:
        from .migrate import worker
        return worker(argv[1:])
    parser = argparse.ArgumentParser(prog="./lab", description="Fictional registry migration lab.",
                                     epilog=HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", metavar="command")
    for name in ("doctor", "up", "status", "seed", "determinism", "down"):
        sub.add_parser(name)
    tp = sub.add_parser("trial")
    norm = lambda v: "all" if v.lower() == "all" else v.upper()
    tp.add_argument("which", type=norm, choices=["A", "B", "C", "D", "E", "all"], help="A, B, C, D, E or all")
    rp = sub.add_parser("results")
    rp.add_argument("which", nargs="?", type=str.upper, choices=["A", "B", "C", "D", "E"])
    args = parser.parse_args(argv)
    if not args.cmd:
        parser.print_help()
        return 2
    cfg = load()
    try:
        if args.cmd == "doctor":
            missing = 0
            for tool, path in doctor():
                print("%-9s %s" % (tool, path))
                missing += path == "MISSING"
            return 1 if missing else 0
        if args.cmd == "up":
            mport, pport = up()
            print("MongoDB on 127.0.0.1:%d, Postgres on 127.0.0.1:%d. Stop with ./lab down." % (mport, pport))
            return 0
        if args.cmd == "status":
            from .services import mongo_alive, pg_alive
            print("MongoDB  %s" % ("running" if mongo_alive() else "stopped"))
            print("Postgres %s" % ("running" if pg_alive() else "stopped"))
            return 0
        if args.cmd == "down":
            stopped = down()
            print("Stopped: %s" % (", ".join(stopped) if stopped else "nothing was running"))
            return 0
        if args.cmd == "seed":
            require_up()
            from .generate import seed
            print(json.dumps(seed(cfg)))
            return 0
        if args.cmd == "determinism":
            from .trials import determinism
            out = determinism(cfg)
            print("two generations identical: %s; matches archived trial A: %s"
                  % (out["two_generations_identical"], out["matches_archived_trial_A"]))
            return 0 if out["two_generations_identical"] and out["matches_archived_trial_A"] is not False else 1
        if args.cmd == "trial":
            from .trials import TRIALS
            todo = "ABCDE" if args.which == "all" else args.which
            bad = 0
            for t in todo:
                r = TRIALS[t](cfg)
                print("%s  %-12s %s" % (t, r["outcome"], r["title"]))
                bad += r["outcome"] != "as expected"
            print("Details: ./lab results <letter>")
            return 1 if bad else 0
        if args.cmd == "results":
            if args.which:
                return _print_detail(args.which)
            _print_summary()
            return 0
    except LabError as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    return 0
