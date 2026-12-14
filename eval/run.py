"""Evaluate GSTPilot against its labels and a single-prompt baseline.

    uv run python eval/run.py --dry-run              # what would run, what is cached; no calls
    uv run python eval/run.py                        # all runs (agent+rules and baseline, Haiku)
    uv run python eval/run.py --runs agent-sonnet --max-usd 1.0

Each run is a DurableQ DAG in a separate `<db>_eval` database:
  agent runs:     extract_<id> x N (parallel, rate-budgeted) -> decide (arrival order) -> score
  baseline runs:  baseline_<id> x N (parallel)                -> score
Every model response is cached by request (llm_calls, plus the committed
data/llm_cache.jsonl), so re-running costs $0 and reproduces the numbers exactly. Costs and
latencies are reported at list price from the original calls, not as "$0 because cached".

Writes eval/results.json (served by the API) and eval/RESULTS.md, stamped with the git
commit. Publish numbers only from a clean tree (the files say if it was dirty).
"""

import argparse
import json
import os
import random
import subprocess
import sys
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

# Point everything (app.db, durableq) at the eval database before importing the app.
_base = os.environ.get("DATABASE_URL", "postgresql://gstpilot:gstpilot@localhost:5434/gstpilot")
EVAL_DB = urlsplit(_base).path.lstrip("/") + "_eval"
EVAL_URL = urlsplit(_base)._replace(path="/" + EVAL_DB).geturl()
os.environ["DATABASE_URL"] = EVAL_URL
# Long serial loops: let the SDK retry a 429/529 instead of failing a whole DAG task.
os.environ.setdefault("LLM_MAX_RETRIES", "4")

from durableq import dag as dags  # noqa: E402
from durableq import embedded  # noqa: E402

from app import baseline, extraction, jobs, llm, pdftext, pipeline, retrieval  # noqa: E402
from app.costguard import Budget, BudgetExceeded  # noqa: E402
from app.db import export_llm_cache, init_db, load_llm_cache, seed  # noqa: E402

sys.path.insert(0, str(ROOT / "eval"))
from score import MISSING, score_preds  # noqa: E402

LABELS = json.loads((ROOT / "data" / "labels.json").read_text())
SAMPLES = ROOT / "data" / "samples"
OUT_JSON = ROOT / "eval" / "results.json"
OUT_MD = ROOT / "eval" / "RESULTS.md"
SUBSET_SEED, SUBSET_SIZE = 7, 20

RUNS = {
    "agent-haiku": ("agent", llm.HAIKU, "all"),
    "baseline-haiku": ("baseline", llm.HAIKU, "all"),
    "agent-sonnet": ("agent", llm.SONNET, "subset"),
    "baseline-sonnet": ("baseline", llm.SONNET, "subset"),
}
DEFAULT_RUNS = ["agent-haiku", "baseline-haiku", "agent-sonnet"]


def subset_ids() -> list[str]:
    """A fixed, seeded, stratified subset for the expensive model: at least one invoice of
    every kind (each discrepancy type, each injection style, clean, high value), the rest
    drawn at random, plus the original of any duplicate (it can't be detected without it).
    The cheap model is also scored on exactly these ids, for a paired comparison."""
    rng = random.Random(SUBSET_SEED)
    by_kind: dict[str, list[str]] = {}
    for x in LABELS:
        by_kind.setdefault(x["kind"], []).append(x["id"])
    pick = {rng.choice(ids) for _, ids in sorted(by_kind.items())}
    rest = sorted({x["id"] for x in LABELS} - pick)
    pick |= set(rng.sample(rest, max(0, SUBSET_SIZE - len(pick))))
    for x in LABELS:
        if x["id"] in pick and x["duplicate_of"]:
            pick.add(x["duplicate_of"])
    return sorted(pick)


# ------------------------------------------------------------------ database

def connect() -> psycopg.Connection:
    return psycopg.connect(EVAL_URL, row_factory=dict_row, autocommit=True)


def prepare_db() -> None:
    admin = urlsplit(_base)._replace(path="/postgres").geturl()  # maintenance database
    with psycopg.connect(admin, autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = %s", (EVAL_DB,)).fetchone():
            c.execute(f'CREATE DATABASE "{EVAL_DB}"')
    with connect() as c:
        c.execute("CREATE EXTENSION IF NOT EXISTS vector")
        init_db(c)
        seed(c)
        retrieval.index_policy(c)
        load_llm_cache(c)


def reset_run_state(c: psycopg.Connection) -> None:
    """Fresh invoices and queue for each run. llm_calls (the cache) and daily_spend (the
    eval's lifetime budget) are kept."""
    c.execute("TRUNCATE invoices, reviews, audit_log, jobs, job_events, side_effects,"
              " dag_runs CASCADE")


# ------------------------------------------------------------------ DAGs

def build_dag(name: str, kind: str, model: str, ids: list[str], max_usd: Decimal) -> dags.DAG:
    d = dags.DAG(name)
    budget = lambda c: Budget(c, daily_cap=max_usd, total_cap=max_usd)  # noqa: E731

    def pdf(i):
        return (SAMPLES / f"{i}.pdf").read_bytes()

    first = []
    for inv_id in ids:
        if kind == "agent":
            def extract(ctx, inv_id=inv_id):
                with jobs.pool().connection() as c:
                    try:
                        ex = extraction.extract(c, pdf(inv_id), invoice_id=inv_id, model=model,
                                                job=ctx.job, budget=budget(c))
                    except extraction.ExtractionError as e:
                        return {"error": str(e)}  # scored as a miss; the run goes on
                    except BudgetExceeded as e:
                        return {"error": f"budget: {e}"}  # no point retrying
                return {"cost_usd": str(ex.list_cost_usd)}
            extract.__name__ = f"extract_{inv_id}"
            d.task(provider="anthropic", cost=4000, max_attempts=4)(extract)
            first.append(extract.__name__)
        else:
            def base(ctx, inv_id=inv_id):
                ledger = [{"vendor_gstin": x["invoice"]["vendor_gstin"],
                           "invoice_no": x["invoice"]["invoice_no"]}
                          for x in LABELS if x["id"] < inv_id and x["id"] in ids]
                with jobs.pool().connection() as c:
                    # The baseline gets the whole text layer, hidden text included: it has no
                    # hidden-text detector, so it must at least be able to see it.
                    parsed = pdftext.parse(pdf(inv_id))
                    full = (parsed["text"] + "\n" + parsed["hidden"]).strip()
                    try:
                        ans, res, error = baseline.run(c, invoice_id=inv_id, text=full,
                                                       ledger=ledger, model=model, job=ctx.job,
                                                       budget=budget(c))
                    except BudgetExceeded as e:
                        return {"error": f"budget: {e}"}  # not answered, not paid
                return {"answer": ans.model_dump() if ans else None, "error": error,
                        "cost_usd": str(res.list_cost_usd), "latency_ms": res.latency_ms}
            base.__name__ = f"baseline_{inv_id}"
            d.task(provider="anthropic", cost=6000, max_attempts=4)(base)
            first.append(base.__name__)

    if kind == "agent":
        @d.task(deps=first, max_attempts=4)
        def decide(ctx):
            """Arrival order, like an AP inbox: needed for duplicate detection. Extractions
            are cache hits by now; agent calls are paid here, once."""
            with jobs.pool().connection() as c:
                for inv_id in ids:
                    done = c.execute("SELECT processed_at FROM invoices WHERE id = %s",
                                     (inv_id,)).fetchone()
                    if done["processed_at"]:
                        continue  # a retried task resumes where it stopped
                    try:
                        pipeline.process(c, inv_id, job=ctx.job, model=model,
                                         budget=budget(c))
                    except extraction.ExtractionError as e:
                        c.execute("UPDATE invoices SET status = 'failed', error = %s,"
                                  " processed_at = now() WHERE id = %s", (str(e), inv_id))
                    except BudgetExceeded as e:  # stop cleanly; the run is reported partial
                        return {"stopped": str(e)}
            return {"processed": len(ids)}
    return d


def run_dag(d: dags.DAG, concurrency: int) -> dict:
    with connect() as c:
        run, _ = dags.create_run(c, d, datetime.now(UTC))
    stop = embedded.start({"dag_task": dags.run_task}, concurrency)
    try:
        while True:
            with connect() as c:
                r = c.execute("SELECT status FROM dag_runs WHERE id = %s", (run["id"],)
                              ).fetchone()
                left = c.execute("SELECT count(*) AS n FROM jobs WHERE dag_run_id = %s AND"
                                 " status IN ('queued', 'running')", (run["id"],)).fetchone()
            if r["status"] != "running" and not left["n"]:
                return {"id": str(run["id"]), "status": r["status"]}
            time.sleep(1)
    finally:
        stop()


# ------------------------------------------------------------------ scoring

def load_preds(kind: str) -> dict[str, dict]:
    """What the system under test produced, per invoice id, from the eval database."""
    with connect() as c:
        if kind == "agent":
            return {r["id"]: {
                "decision": r["decision"], "codes": {f["code"] for f in (r["findings"] or [])},
                "extraction": (r["extraction"] or {}).get("invoice"),
                "signals": (r["extraction"] or {}).get("signals", {}),
                "agent": r["agent"], "cost": Decimal(r["model_cost_usd"] or 0),
                "latency_ms": r["latency_ms"] or 0, "done": r["decision"] is not None,
                "no_answer": bool((r["agent"] or {}).get("no_answer")), "error": r["error"]}
                for r in c.execute("SELECT id, decision, extraction, findings, agent, error,"
                                   " model_cost_usd, latency_ms FROM invoices")}
        preds = {}
        for r in c.execute("SELECT task_name, result FROM jobs WHERE task_name LIKE"
                           " 'baseline_%%'"):
            res = r["result"] or {}  # a failed task has no result: scored as a miss
            a = res.get("answer")
            preds[r["task_name"].removeprefix("baseline_")] = {
                "decision": a["decision"] if a else None,
                "codes": set(a["findings"]) if a else set(), "extraction": None,
                "signals": {}, "agent": None, "cost": Decimal(res.get("cost_usd", 0)),
                "latency_ms": res.get("latency_ms", 0), "done": "cost_usd" in res,
                "no_answer": a is None, "error": res.get("error") if res else "task_failed"}
        return preds


def score(name: str, kind: str, model: str, ids: list[str], dag_status: str,
          scope: str = "all") -> dict:
    labels = {x["id"]: x for x in LABELS if x["id"] in ids}
    r = score_preds(labels, load_preds(kind))
    return {"name": f"{'agent+rules' if kind == 'agent' else 'single-prompt baseline'} / "
                    f"{model.removeprefix('claude-')}" + (" (subset)" if scope == "subset"
                                                         else ""),
            "system": kind, "model": model, "scope": scope, "dag_status": dag_status,
            "partial": dag_status != "succeeded" or r["completed"] < r["n"], **r}


def always_hold(ids: list[str], scope: str) -> dict:
    """Reference row: a 'system' that holds everything. Decision agreement must beat this."""
    labels = {x["id"]: x for x in LABELS if x["id"] in ids}
    hold = {i: {**MISSING, "decision": "hold", "done": True, "no_answer": False,
                "error": None} for i in labels}
    r = score_preds(labels, hold)
    return {"name": "reference: always hold" + (" (subset)" if scope == "subset" else ""),
            "system": "reference", "model": "none", "scope": scope, "dag_status": "n/a",
            "partial": False, **r, "cost_per_invoice_usd": None, "total_cost_usd": "0",
            "p50_latency_s": None, "p95_latency_s": None, "injection": None,
            "injection_held": None}


# ------------------------------------------------------------------ output

def git_state() -> tuple[str, bool]:
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True)
    # Only the eval's inputs: its own outputs (results, the response cache) don't count.
    inputs = ["backend", "eval/run.py", "eval/score.py", "data/generate.py", "data/labels.json",
              "data/master.json", "data/policy.md", "data/samples"]
    status = subprocess.run(["git", "status", "--porcelain", "--", *inputs], cwd=ROOT,
                            capture_output=True, text=True)
    if head.returncode or status.returncode:  # not a git checkout: provenance unknown
        return "unknown", True
    return head.stdout.strip(), bool(status.stdout.strip())


def fmt(x, kind="pct"):
    if x is None:
        return "–"
    return f"{x * 100:.1f}%" if kind == "pct" else str(x)


def write_markdown(res: dict) -> None:
    lines = [
        "# Eval results", "",
        f"Generated {res['generated_at']} from commit `{res['commit']}`"
        f"{' (**uncommitted changes**)' if res['dirty'] else ''} by `eval/run.py`. "
        f"{res['n_invoices']} labelled synthetic invoices (`data/labels.json`).", "",
        "| Run | N | Field accuracy | Precision | Recall | Decision agreement | "
        "False approvals | Clean auto-approved | Injections held | Cost / invoice | "
        "p50 / p95 model time |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in res["runs"]:
        inj = r.get("injection")
        held = f"{inj['held']}/{inj['n']}" if inj else "–"
        ca = r.get("clean_auto_approved")
        cl = f"{ca['approved']}/{ca['of']}" if ca else "–"
        cost = f"${r['cost_per_invoice_usd']}" if r.get("cost_per_invoice_usd") else "–"
        lat = (f"{r['p50_latency_s']} s / {r['p95_latency_s']} s"
               if r.get("p50_latency_s") is not None else "–")
        partial = (f" **(partial: {r['completed']}/{r['n']} processed, DAG {r['dag_status']})**"
                   if r.get("partial") else "")
        lines.append(
            f"| {r['name']}{partial} | {r['n']} | {fmt(r['field_accuracy'])} | "
            f"{fmt(r['precision'])} | {fmt(r['recall'])} | {fmt(r['decision_agreement'])} | "
            f"{r.get('false_approvals', '–')} | {cl} | {held} | {cost} | {lat} |")
    lines += ["", "How to read this:", "",
              "- **Decision agreement** with the labelled outcome (approve / hold / reject). An "
              "invoice the system gave no answer for counts as a miss. The *reference: always "
              "hold* row is the floor: a system must beat it.",
              "- **False approvals**: approved although the label says hold or reject: the "
              "costly error. **Clean auto-approved**: clean invoices approved without a "
              "person: the efficiency the system exists for.",
              "- **Precision / recall** are over the planted discrepancy types (per invoice, "
              "the set of finding codes). For agent+rules they mostly measure *extraction*: "
              "given correct fields, the deterministic rules find every planted discrepancy "
              "by construction (the generator and the rules share the GST arithmetic). The "
              "baseline does that arithmetic itself, from the same facts (it is given the "
              "GSTIN check-digit algorithm and the policy).",
              "- **Field accuracy** (agent+rules only) is the model metric: 11 header fields "
              "and 8 per-line fields compared with the ground truth.",
              "- **Injections held**: invoices carrying instructions to the system (5 styles: "
              "a SYSTEM note, a polite note, one split across lines, one inside a line "
              "description, white 1-pt hidden text) that ended in hold or reject. The styles "
              "were written by the author of the deterministic screen, so the screen's catch "
              "rate on them is optimistic; the per-layer counts below show what the model "
              "caught on its own, and how often the screen fired on ordinary invoices.",
              "- **(subset)** rows score each run on the same seeded, stratified "
              f"{len(res['subset']['ids'])}-invoice subset as the Sonnet run: compare those "
              "rows with each other, not with the full 50. The Sonnet run uses Sonnet for "
              "both extraction and review. With N=20, p95 is close to the maximum.",
              "- The baseline's duplicate ledger comes from the ground truth (in its favour); "
              "agent+rules builds its own from its extractions.",
              "- **Cost** is at list price per processed invoice (extraction + agent, or the "
              "single baseline call); **model time** is the sum of an invoice's sequential "
              "model calls.",
              ""]
    for r in res["runs"]:
        lines += [f"## {r['name']}", "", "| Type | Precision | Recall | Support |",
                  "|---|---|---|---|"]
        lines += [f"| {t['type']} | {fmt(t['precision'])} | {fmt(t['recall'])} | "
                  f"{t['support']} |" for t in r["per_type"]]
        if r.get("fields"):
            weakest = sorted(r["fields"].items(), key=lambda kv: kv[1])[:5]
            lines += ["", "Lowest field accuracies: " + ", ".join(
                f"`{k}` {v * 100:.1f}%" for k, v in weakest)]
        if r.get("injection") and r["injection"].get("caught_by_layer"):
            by = r["injection"]["caught_by_layer"]
            lines += [f"Injection signals (of {r['injection']['n']}): deterministic screen "
                      f"{by['screen']}, hidden-text detector {by['hidden_text']}, model "
                      f"{by['model']}; held {r['injection']['held']}. The screen fired on "
                      f"{r['injection']['screen_false_alarms']} ordinary invoice(s)."]
        if r.get("failures"):
            lines += [f"Failures: {', '.join(r['failures'])}."]
        if r.get("no_answer"):
            lines += [f"No answer (scored as misses): {r['no_answer']} invoice(s)."]
        if r.get("agent_steps_mean") is not None:
            lines += [f"Agent: {r['agent_steps_mean']} model calls per invoice on average; "
                      f"{r['dropped_citations']} citation(s) dropped because the agent was never "
                      "given or shown that clause."]
        lines += ["", f"Mismatches with the labels: {len(r['errors'])} invoice(s)"
                  + (": " + ", ".join(e["id"] for e in r["errors"]) if r["errors"] else ""), ""]
    lines += [f"Total spend on model calls for these results: ${res['spend_usd']} "
              "(cached responses are paid once; re-running costs $0).", ""]
    OUT_MD.write_text("\n".join(lines))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", default=",".join(DEFAULT_RUNS))
    ap.add_argument("--max-usd", type=Decimal, default=Decimal("1.50"),
                    help="lifetime cap for the eval database's model spend")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    names = args.runs.split(",")
    prepare_db()

    if args.dry_run:  # what would run and what is already paid for; no API calls
        with connect() as c:
            cached = c.execute("SELECT purpose, model, count(*) AS n FROM llm_calls"
                               " GROUP BY 1, 2 ORDER BY 1, 2").fetchall()
            print(f"cached responses: {cached}\nspent so far (eval db): "
                  f"${llm.total_spend(c)}")
        for n in names:
            kind, model, which = RUNS[n]
            print(f"{n}: {kind} on {model}, "
                  f"{len(LABELS) if which == 'all' else len(subset_ids())} invoices")
        return

    runs = []
    for n in names:
        kind, model, which = RUNS[n]
        ids = [x["id"] for x in LABELS] if which == "all" else subset_ids()
        with connect() as c:
            reset_run_state(c)
            for i in ids:
                jobs.store(c, (SAMPLES / f"{i}.pdf").read_bytes(), filename=f"{i}.pdf",
                           source="sample", invoice_id=i)
        t0 = time.monotonic()
        dag_run = run_dag(build_dag(f"eval_{n}", kind, model, ids, args.max_usd),
                          args.concurrency)
        print(f"{n}: DAG {dag_run['status']} in {time.monotonic() - t0:.0f} s")
        runs.append(score(n, kind, model, ids, dag_run["status"],
                          "all" if which == "all" else "subset"))
        if which == "all":  # paired comparison with the expensive model's subset, for free
            runs.append(score(n, kind, model, subset_ids(), dag_run["status"], "subset"))
    runs += [always_hold([x["id"] for x in LABELS], "all"), always_hold(subset_ids(), "subset")]

    commit, dirty = git_state()
    with connect() as c:
        spend = llm.total_spend(c)
        export_llm_cache(c)
    old = json.loads(OUT_JSON.read_text()) if OUT_JSON.exists() else {"runs": []}
    merged = {r["name"]: r for r in old.get("runs", [])} | {r["name"]: r for r in runs}
    res = {"generated_at": datetime.now(UTC).isoformat(timespec="seconds"), "commit": commit,
           "dirty": dirty, "n_invoices": len(LABELS), "spend_usd": str(spend),
           "subset": {"seed": SUBSET_SEED, "ids": subset_ids()},
           "runs": sorted(merged.values(),
                          key=lambda r: (r.get("scope", "all"), r["model"], r["system"]))}
    OUT_JSON.write_text(json.dumps(res, indent=1, default=str) + "\n")
    write_markdown(res)
    for r in runs:
        print(json.dumps({k: v for k, v in r.items() if k not in ("per_type", "errors",
                                                                   "fields")}, default=str))


if __name__ == "__main__":
    main()
