"""What runs cost: a run record per run (runs.jsonl), token sums from transcripts, and `vigil cost`.

Tokens are exact: summed from the session's transcript and its subagents' transcripts, one count per API message.
They are the cost figure. A record from before 0.7.4 may carry usage_delta (the profile's rate-limit % after the run
minus before, an upper bound because other sessions share the windows); it is read past, not summed.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from vigil import state

SCHEMA = 2  # of `vigil cost --json`; 2 (0.7.4) dropped usage_delta and usage_delta_by_profile

TOKEN_KEYS = {
    "input": "input_tokens",
    "output": "output_tokens",
    "cache_read": "cache_read_input_tokens",
    "cache_write": "cache_creation_input_tokens",
}


def empty_tokens() -> dict:
    return {k: 0 for k in TOKEN_KEYS}


def transcript_tokens(main: Path) -> dict:
    """{"total": tokens, "by_model": {model: tokens}, "messages": n} over the transcript and its subagents."""
    files = [main]
    sub = main.with_suffix("") / "subagents"
    if sub.is_dir():
        files += sorted(sub.glob("*.jsonl"))
    last: dict[str, tuple[str, dict]] = {}  # message id -> (model, usage); a streamed message repeats, the last counts
    anon = 0
    for f in files:
        try:
            fh = open(f)
        except OSError:
            continue
        with fh:
            for line in fh:
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if e.get("type") != "assistant":
                    continue
                m = e.get("message") or {}
                usage = m.get("usage")
                if not isinstance(usage, dict):
                    continue
                key = m.get("id")
                if not key:
                    anon += 1
                    key = f"{f.name}:{anon}"
                last[f"{f.name}:{key}"] = (m.get("model") or "unknown", usage)
    total, by_model = empty_tokens(), {}
    for model, usage in last.values():
        bm = by_model.setdefault(model, empty_tokens())
        for k, src in TOKEN_KEYS.items():
            v = usage.get(src) or 0
            if isinstance(v, (int, float)):
                total[k] += int(v)
                bm[k] += int(v)
    return {"total": total, "by_model": by_model, "messages": len(last)}


def append_run(project: str, job: str, record: dict) -> None:
    path = state.job_dir(project, job) / "runs.jsonl"
    state.ensure_dir(path.parent)
    with state.private_open(path, "a") as f:
        f.write(json.dumps(record, sort_keys=True) + "\n")


def read_runs(since: dt.datetime, project: str | None = None) -> list[dict]:
    """The run records since a time, of installed jobs only: a directory without a spec.json is claimed by no job
    (state.unclaimed_dirs), and its runs are not counted as a job's."""
    root = state.state_root()
    if not root.is_dir():
        return []
    out = []
    pattern = f"{project}/*/runs.jsonl" if project else "*/*/runs.jsonl"
    for f in sorted(root.glob(pattern)):
        if not (f.parent / "spec.json").exists():
            continue
        for line in f.read_text().splitlines():
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(r, dict):
                continue
            start = state.parse_iso(r.get("start"))
            if start and start >= since:
                out.append(dict(r, project=f.parent.parent.name, job=f.parent.name))  # who ran is where the file is
    return out


def work_seconds(r: dict) -> float:
    """A run's work: an agent run's time to its first done (the linger after it is waiting, not work); a run without
    one (a script, a timeout, a record from before 0.5.0) counts its whole duration."""
    return float(r["work_s"] if r.get("work_s") is not None else r.get("duration_s") or 0)


def run_row(r: dict) -> dict:
    """One run as `vigil cost --runs` reports it: what ran, when, how it ended, its work and what it cost."""
    return {
        "project": r["project"], "job": r["job"], "kind": r.get("kind"),
        "start": r.get("start"), "end": r.get("end"), "trigger": r.get("trigger"), "result": r.get("result"),
        "duration_s": r.get("duration_s"), "work_s": round(work_seconds(r), 1), "turns": r.get("turns"),
        "profile": r.get("profile"), "model": r.get("model"), "session_id": r.get("session_id"),
        "tokens": (r.get("tokens") or {}).get("total"), "tokens_unknown": bool(r.get("tokens_error")),
    }


def summarize(runs: list[dict], since: dt.datetime, until: dt.datetime, with_runs: bool = False) -> dict:
    jobs: dict[str, dict] = {}
    total = {"runs": 0, "skipped": 0, "failed": 0, "stopped": 0, "duration_s": 0.0, "work_s": 0.0, "tokens": empty_tokens(),
             "tokens_unknown": 0}
    for r in runs:
        key = f"{r['project']}/{r['job']}"
        j = jobs.setdefault(key, {"project": r["project"], "job": r["job"], "kind": r.get("kind"), "runs": 0,
                                  "skipped": 0, "failed": 0, "stopped": 0, "duration_s": 0.0, "work_s": 0.0,
                                  "tokens": empty_tokens(), "tokens_unknown": 0, "by_model": {}})
        for agg in (j, total):
            if r.get("result") == "skipped":
                agg["skipped"] += 1
                continue
            agg["runs"] += 1
            if r.get("result") == "stopped":
                agg["stopped"] += 1  # vigil stop, or a reload: a decision, not a failure
            elif r.get("result") not in ("ok", None):
                agg["failed"] += 1
            agg["duration_s"] += float(r.get("duration_s") or 0)
            agg["work_s"] += work_seconds(r)
            if r.get("tokens_error"):
                agg["tokens_unknown"] += 1  # a session ran, but its transcript gave no count: the sums are a floor
            for k, v in ((r.get("tokens") or {}).get("total") or {}).items():
                agg["tokens"][k] = agg["tokens"].get(k, 0) + v
        if r.get("result") == "skipped":
            continue
        for model, toks in ((r.get("tokens") or {}).get("by_model") or {}).items():
            bm = j["by_model"].setdefault(model, empty_tokens())
            for k, v in toks.items():
                bm[k] = bm.get(k, 0) + v
    for agg in (*jobs.values(), total):
        agg["duration_s"] = round(agg["duration_s"], 1)
        agg["work_s"] = round(agg["work_s"], 1)
    out = {
        "schema": SCHEMA,
        "since": state.iso(since),
        "until": state.iso(until),
        "jobs": sorted(jobs.values(), key=lambda j: -sum(j["tokens"].values())),
        "total": total,
        "note": "tokens are exact, or a floor where tokens_unknown counts runs without a transcript count",
    }
    if with_runs:  # every run in the period, oldest first, with the same work rule as the sums
        out["runs"] = [run_row(r) for r in sorted(runs, key=lambda r: r.get("start") or "")
                       if r.get("result") != "skipped"]
    return out


def fmt_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.0f}k"
    return str(n)
