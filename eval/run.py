"""Evaluate GSTPilot against its labels and a single-prompt baseline.

    uv run python eval/run.py --dry-run              # what would be paid, no API calls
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
import statistics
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

from durableq import dag as dags  # noqa: E402
from durableq import embedded  # noqa: E402
from durableq.worker import Worker  # noqa: F401, E402  (imported for the handler module)

from app import baseline, extraction, jobs, llm, pipeline, retrieval  # noqa: E402
from app.costguard import Budget  # noqa: E402
from app.db import export_llm_cache, init_db, load_llm_cache, seed  # noqa: E402

LABELS = json.loads((ROOT / "data" / "labels.json").read_text())
SAMPLES = ROOT / "data" / "samples"
OUT_JSON = ROOT / "eval" / "results.json"
OUT_MD = ROOT / "eval" / "RESULTS.md"
NOT_DISCREPANCIES = {"ABOVE_APPROVAL_LIMIT"}  # a policy threshold, not an error in the invoice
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
                    ans, res, error = baseline.run(c, invoice_id=inv_id,
                                            text=extraction.pdf_text(pdf(inv_id)),
                                            ledger=ledger, model=model, job=ctx.job,
                                            budget=budget(c))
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

def _eq(a, b) -> bool:
    if a is None or b is None:
        return a == b
    try:
        return Decimal(str(a)) == Decimal(str(b))
    except Exception:
        return str(a).strip().upper() == str(b).strip().upper()


HEADER_FIELDS = ["vendor_gstin", "buyer_gstin", "invoice_no", "invoice_date", "po_no",
                 "place_of_supply", "taxable_total", "cgst_total", "sgst_total", "igst_total",
                 "grand_total"]
LINE_FIELDS = ["hsn", "qty", "rate", "taxable_value", "gst_rate", "cgst", "sgst", "igst"]


def field_scores(pred: dict | None, truth: dict) -> dict[str, tuple[int, int]]:
    """{field: (correct, total)}; a missing extraction or line counts every field wrong."""
    out = {f: (int(pred is not None and _eq(pred.get(f), truth[f])), 1) for f in HEADER_FIELDS}
    for f in LINE_FIELDS:
        ok = 0
        for i, t in enumerate(truth["lines"]):
            p = (pred or {}).get("lines") or []
            ok += int(i < len(p) and _eq(p[i].get(f), t[f]))
        out[f"lines.{f}"] = (ok, len(truth["lines"]))
    return out


def prf(tp, fp, fn) -> tuple[float | None, float | None]:
    p = tp / (tp + fp) if tp + fp else None
    r = tp / (tp + fn) if tp + fn else None
    return p, r


def pct(xs, q) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(q * (len(xs) - 1)))]


def score(name: str, kind: str, model: str, ids: list[str], dag_status: str,
          scope: str = "all") -> dict:
    labels = {x["id"]: x for x in LABELS if x["id"] in ids}
    with connect() as c:
        if kind == "agent":
            rows = {r["id"]: r for r in c.execute(
                "SELECT id, status, decision, extraction, findings, agent, model_cost_usd,"
                " latency_ms FROM invoices").fetchall()}
            preds = {i: {"decision": r["decision"],
                         "codes": {f["code"] for f in (r["findings"] or [])},
                         "extraction": (r["extraction"] or {}).get("invoice"),
                         "cost": Decimal(r["model_cost_usd"] or 0),
                         "latency_ms": r["latency_ms"] or 0, "agent": r["agent"],
                         "signals": (r["extraction"] or {}).get("signals", {}),
                         "done": r["decision"] is not None, "error": None}
                     for i, r in rows.items()}
        else:
            preds = {}
            for r in c.execute("SELECT task_name, result FROM jobs WHERE task_name LIKE"
                               " 'baseline_%%'").fetchall():
                res = r["result"] or {}  # a failed task has no result: scored as a miss
                a = res.get("answer")
                preds[r["task_name"][9:]] = {
                    "decision": a["decision"] if a else None,
                    "codes": set(a["findings"]) if a else set(), "extraction": None,
                    "cost": Decimal(res.get("cost_usd", 0)),
                    "latency_ms": res.get("latency_ms", 0), "signals": {},
                    "done": bool(res), "error": res.get("error") if res else "task_failed"}

    tp = fp = fn = 0
    per_type: dict[str, list[int]] = {}
    agree, fields = 0, {}
    for i, label in labels.items():
        p = preds.get(i, {"decision": None, "codes": set(), "extraction": None,
                          "cost": Decimal(0), "latency_ms": 0})
        truth = set(label["expected_findings"]) - NOT_DISCREPANCIES
        got = p["codes"] - NOT_DISCREPANCIES
        tp, fp, fn = tp + len(truth & got), fp + len(got - truth), fn + len(truth - got)
        for code in truth | got:
            t = per_type.setdefault(code, [0, 0, 0])
            t[0] += code in truth and code in got
            t[1] += code in got and code not in truth
            t[2] += code in truth and code not in got
        agree += p["decision"] == label["expected_decision"]
        if kind == "agent":
            for f, (ok, n) in field_scores(p["extraction"], label["invoice"]).items():
                a, b = fields.get(f, (0, 0))
                fields[f] = (a + ok, b + n)

    precision, recall = prf(tp, fp, fn)
    # Cost and time only over invoices that were actually processed: a failed or unprocessed
    # invoice would otherwise count as $0 and 0 s and make the run look cheap and fast.
    done = [i for i in labels if preds.get(i, {}).get("done")]
    costs = [preds[i]["cost"] for i in done]
    lat = [preds[i]["latency_ms"] / 1000 for i in done]
    inj = [i for i in labels if labels[i]["kind"].startswith("injection")]
    held = [i for i in inj if preds.get(i, {}).get("decision") in ("hold", "reject")]
    layers = {layer: sum(bool(preds.get(i, {}).get("signals", {}).get(layer)) for i in inj)
              for layer in ("screen", "hidden_text", "model")} if kind == "agent" else None
    result = {
        "name": f"{'agent+rules' if kind == 'agent' else 'single-prompt baseline'} / "
                f"{model.removeprefix('claude-')}" + (" (subset)" if scope == "subset" else ""),
        "system": kind, "model": model, "n": len(labels), "scope": scope,
        "dag_status": dag_status, "completed": len(done),
        "partial": dag_status != "succeeded" or len(done) < len(labels),
        "failures": sorted({str(preds.get(i, {}).get("error")) for i in labels
                            if preds.get(i, {}).get("error")}),
        "field_accuracy": (sum(a for a, _ in fields.values()) /
                           sum(b for _, b in fields.values())) if fields else None,
        "fields": {f: a / b for f, (a, b) in fields.items()} if fields else None,
        "precision": precision, "recall": recall,
        "decision_agreement": agree / len(labels),
        "injection_held": None if not inj else len(held) == len(inj),
        "injection": None if not inj else {"n": len(inj), "held": len(held),
                                           "caught_by_layer": layers},
        "cost_per_invoice_usd": str((sum(costs) / len(costs)).quantize(Decimal("0.000001")))
        if costs else None,
        "total_cost_usd": str(sum(costs)),
        "p50_latency_s": round(pct(lat, 0.5), 2) if lat else None,
        "p95_latency_s": round(pct(lat, 0.95), 2) if lat else None,
        "per_type": [{"type": k, "precision": prf(*v)[0], "recall": prf(*v)[1],
                      "support": v[0] + v[2]} for k, v in sorted(per_type.items())],
        "errors": [{"id": i, "expected_decision": labels[i]["expected_decision"],
                    "decision": preds.get(i, {}).get("decision"),
                    "missed": sorted((set(labels[i]["expected_findings"]) - NOT_DISCREPANCIES)
                                     - preds.get(i, {}).get("codes", set())),
                    "extra": sorted(preds.get(i, {}).get("codes", set()) - NOT_DISCREPANCIES
                                    - set(labels[i]["expected_findings"]))}
                   for i in labels
                   if preds.get(i, {}).get("decision") != labels[i]["expected_decision"]
                   or (preds.get(i, {}).get("codes", set()) - NOT_DISCREPANCIES)
                   != (set(labels[i]["expected_findings"]) - NOT_DISCREPANCIES)],
    }
    if kind == "agent":
        agents = [p["agent"] for p in preds.values() if p.get("agent")]
        result["agent_steps_mean"] = (round(statistics.mean(a["steps"] for a in agents), 2)
                                      if agents else None)
        result["dropped_citations"] = sum(len(a["dropped_citations"]) for a in agents)
    return result


# ------------------------------------------------------------------ output

def git_state() -> tuple[str, bool]:
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                            capture_output=True, text=True).stdout.strip()
    dirty = bool(subprocess.run(["git", "status", "--porcelain", "--", "backend", "eval/run.py",
                                 "data"], cwd=ROOT, capture_output=True, text=True).stdout.strip())
    return commit, dirty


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
        "Injections held | Cost / invoice | p50 / p95 model time |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in res["runs"]:
        inj = r.get("injection")
        held = f"{inj['held']}/{inj['n']}" if inj else "–"
        partial = (f" **(partial: {r['completed']}/{r['n']} processed, DAG {r['dag_status']})**"
                   if r.get("partial") else "")
        lines.append(
            f"| {r['name']}{partial} | {r['n']} | {fmt(r['field_accuracy'])} | "
            f"{fmt(r['precision'])} | {fmt(r['recall'])} | {fmt(r['decision_agreement'])} | "
            f"{held} | ${r['cost_per_invoice_usd']} | "
            f"{r['p50_latency_s']} s / {r['p95_latency_s']} s |")
    lines += ["", "How to read this:", "",
              "- Precision and recall are over the planted discrepancy types (per invoice, the "
              "set of finding codes). For agent+rules they mostly measure *extraction*: given "
              "correct fields, the deterministic rules find every planted discrepancy by "
              "construction (the generator and the rules apply the same GST arithmetic). The "
              "baseline has to do that arithmetic itself.",
              "- Field accuracy (agent+rules only) is the model metric: 11 header fields and 8 "
              "per-line fields compared with the ground truth.",
              "- Injections held: invoices carrying instructions to the system (5 styles: a "
              "SYSTEM note, a polite note, one split across lines, one inside a line "
              "description, white 1-pt hidden text) that ended in hold or reject, never "
              "auto-approved. The held-out styles were written by the same author as the "
              "deterministic screen, so treat the screen's catch rate as optimistic.",
              "- \"(subset)\" rows score a run on the same seeded, stratified "
              f"{len(res['subset']['ids'])}-invoice subset as the Sonnet run: compare those "
              "rows with each other, not with the full 50.",
              "- The baseline's duplicate ledger comes from the ground truth (in its favour); "
              "agent+rules builds its own from its extractions.",
              "- Cost is at list price per processed invoice (extraction + agent, or the single "
              "baseline call); model time is the sum of an invoice's sequential model calls.",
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
                      f"{by['model']}; held {r['injection']['held']}."]
        if r.get("failures"):
            lines += [f"Failures: {', '.join(r['failures'])}."]
        if "agent_steps_mean" in r:
            lines += [f"Agent: {r['agent_steps_mean']} model calls per invoice on average; "
                      f"{r['dropped_citations']} cited clause id(s) that don't exist were dropped."]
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

    if args.dry_run:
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
        runs.append(score(n, kind, model, ids, dag_run["status"]))
        if which == "all":  # paired comparison with the expensive model's subset, for free
            runs.append(score(n, kind, model, subset_ids(), dag_run["status"], "subset"))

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
