"""Private end-to-end render benchmark (no Supabase, no web traffic).

Runs full jobs through ``app.run_owned_job`` -- the same path the queue worker
uses -- and prints time to first ready scene, total time, cost and status.

    python scripts/bench_job.py --seconds 120 "How does GPS work?" "Explain photosynthesis"
    python scripts/bench_job.py --concurrent ...   # all prompts at once
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app  # noqa: E402


def run(prompt: str, seconds: float, results: list) -> None:
    job_id = "bench" + uuid.uuid4().hex[:7]
    payload = {
        "prompt": prompt, "duration_seconds": seconds, "audience": "general learner",
        "sketch": False, "mode": "streaming", "source_text": "", "full_source_text": "",
        "style": "", "captions": None, "quality_mode": "balanced", "user_id": "",
        "source_document_id": None,
    }
    app._set_job(job_id, status="running", stage="starting", prompt=prompt, scenes=[],
                 target_duration_seconds=seconds)
    t0 = time.monotonic()
    first = [None]
    done = threading.Event()

    def watch() -> None:
        while not done.wait(0.25):
            job = app._get_job(job_id)
            if first[0] is None and any(s.get("video_url") or s.get("status") in {"ready", "completed", "done"}
                                        for s in job.get("scenes", [])):
                first[0] = time.monotonic() - t0

    threading.Thread(target=watch, daemon=True).start()
    try:
        if hasattr(app, "run_owned_job"):
            app.run_owned_job(job_id, payload, "bench")
        else:   # older builds: the worker called the runner directly
            app._run_streaming_video_job(job_id, payload)
    finally:
        done.set()
    job = app._get_job(job_id)
    row = {
        "job_id": job_id, "prompt": prompt, "status": job.get("status"),
        "first_scene_s": round(first[0], 1) if first[0] else None,
        "total_s": round(time.monotonic() - t0, 1),
        "video_s": job.get("actual_duration_seconds") or job.get("duration_seconds"),
        "cost_usd": job.get("llm_cost_usd"), "cost_inr": job.get("llm_cost_inr"),
        "scenes": len(job.get("scenes", [])),
        "error": (str(job.get("error") or "")[:300] or None),
    }
    results.append(row)
    print("BENCH_RESULT " + json.dumps(row), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=120)
    parser.add_argument("--concurrent", action="store_true")
    parser.add_argument("prompts", nargs="+")
    args = parser.parse_args()
    results: list = []
    if args.concurrent:
        threads = [threading.Thread(target=run, args=(p, args.seconds, results)) for p in args.prompts]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    else:
        for p in args.prompts:
            run(p, args.seconds, results)
    print("BENCH_SUMMARY " + json.dumps(results), flush=True)


if __name__ == "__main__":
    main()
    os._exit(0)   # background pools (narrator warm-up, TTS) must not keep the bench alive
