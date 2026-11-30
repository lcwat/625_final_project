"""Performance benchmark driver: run the scoring pipeline over a grid of
(reasoning effort, workers, number of transcripts) cells and record the numbers.

    python scripts/benchmark.py --effort low --workers 8 --sizes 20 40 80 100
    python scripts/benchmark.py --effort low medium --workers 1 2 4 8 16 --sizes 40
    python scripts/benchmark.py --effort low --workers 8 --sizes 40 --suffix rep2   # determinism repeat

Every cell:
  - uses the first N Summer transcripts in a fixed order (session, participant),
    so every cell of a grid scores the same transcripts;
  - gets its own run tag  bench-<effort>-w<workers>-n<N>[-<suffix>]  and is
    skipped if that tag is already complete (so the driver is resumable);
  - is preceded by one untimed warm-up call so the prompt cache is hot;
  - appends one row to model_output/benchmarks.csv.

After each cell model_output/benchmark_calls.csv is rebuilt: every per-call
run_stats row from every bench-* run, with the cell's config columns added.
"""
from __future__ import annotations

import argparse
import logging
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from recall_pipeline import config, runner  # noqa: E402
from recall_pipeline.data import load_transcripts  # noqa: E402
from recall_pipeline.db import Store  # noqa: E402
from recall_pipeline.export import build_frames  # noqa: E402

log = logging.getLogger("benchmark")

SLIDESHOW = "Summer"
BENCH_CSV = config.OUTPUT_DIR / "benchmarks.csv"
CALLS_CSV = config.OUTPUT_DIR / "benchmark_calls.csv"
WARM_RPM = 600  # the limiter must not be the bottleneck in a benchmark


def ordered_transcripts(n: int):
    ts = load_transcripts(slideshows=[SLIDESHOW])
    ts.sort(key=lambda t: (t.session, t.participant_id))
    if n > len(ts):
        sys.exit(f"only {len(ts)} {SLIDESHOW} transcripts available, asked for {n}")
    return ts[:n]


def set_effort(effort: str) -> None:
    """Providers read the effort from config at construction, so set it per cell."""
    config.AZURE_OPENAI_REASONING_EFFORT = effort
    config.OPENAI_REASONING_EFFORT = effort


def warm_cache(store: Store, effort: str, provider: str) -> None:
    tag = f"bench-warm-{effort}"
    store.add_jobs(ordered_transcripts(1), tag)
    if store.job_counts(tag).get("done"):
        # Re-score anyway: a warm call must be recent for the cache to be hot.
        with store.conn() as c:
            c.execute("UPDATE jobs SET status='pending' WHERE run_tag=?", (tag,))
    log.info("warm-up call (%s effort)", effort)
    runner.run(store, run_tag=tag, provider_name=provider, workers=1, rpm=WARM_RPM, use_cache=True)


def run_cell(store: Store, effort: str, workers: int, n: int, suffix: str | None, provider: str) -> dict | None:
    tag = f"bench-{effort}-w{workers}-n{n}" + (f"-{suffix}" if suffix else "")
    counts = store.job_counts(tag)
    if counts and counts.get("done", 0) == n and not counts.get("pending") and not counts.get("failed"):
        log.info("cell %s already complete, skipping", tag)
        return None
    ts = ordered_transcripts(n)
    store.add_jobs(ts, tag)
    set_effort(effort)
    warm_cache(store, effort, provider)

    log.info("=== cell %s: %d transcripts, %d workers, %s effort ===", tag, n, workers, effort)
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    t0 = time.monotonic()
    summary = runner.run(store, run_tag=tag, provider_name=provider, workers=workers, rpm=WARM_RPM, use_cache=True)
    wall = time.monotonic() - t0

    _, _, stats = build_frames(store, tag)
    lat = stats["latency_s"].dropna().tolist()
    row = {
        "run_tag": tag, "provider": provider, "model": stats["model"].iloc[0] if len(stats) else config.MODEL,
        "effort": effort, "slideshow": SLIDESHOW, "workers": workers, "n_transcripts": n,
        "started_at": started, "wall_clock_s": round(wall, 1),
        "transcripts_per_min": round(60 * summary["done"] / wall, 2) if wall else None,
        "done": summary["done"], "failed": summary["failed"],
        "median_latency_s": round(statistics.median(lat), 1) if lat else None,
        "p95_latency_s": round(sorted(lat)[int(0.95 * (len(lat) - 1))], 1) if lat else None,
        "mean_latency_s": round(statistics.mean(lat), 1) if lat else None,
        "prompt_tokens": int(stats["prompt_tokens"].sum()), "cached_tokens": int(stats["cached_tokens"].fillna(0).sum()),
        "output_tokens": int(stats["output_tokens"].sum()), "thinking_tokens": int(stats["thinking_tokens"].fillna(0).sum()),
        "retries": int((stats["attempts"] - 1).clip(lower=0).sum()), "flagged_calls": int((stats["flag_count"] > 0).sum()),
    }
    df = pd.DataFrame([row])
    df.to_csv(BENCH_CSV, mode="a", header=not BENCH_CSV.exists(), index=False)
    log.info("cell %s: %.1fs wall-clock, %.2f transcripts/min, median latency %ss, %d retries, %d failed",
             tag, wall, row["transcripts_per_min"] or 0, row["median_latency_s"], row["retries"], row["failed"])
    return row


def rebuild_calls_csv(store: Store) -> None:
    with store.conn() as c:
        tags = [r[0] for r in c.execute("SELECT DISTINCT run_tag FROM jobs WHERE run_tag LIKE 'bench-%' "
                                        "AND run_tag NOT LIKE 'bench-warm-%'").fetchall()]
    frames = []
    for tag in tags:
        _, _, stats = build_frames(store, tag)
        if stats.empty:
            continue
        parts = tag.split("-")  # bench, effort, wN, nN, [suffix]
        stats.insert(0, "run_tag", tag)
        stats.insert(1, "effort", parts[1])
        stats.insert(2, "workers", int(parts[2][1:]))
        stats.insert(3, "n_transcripts", int(parts[3][1:]))
        stats.insert(4, "replicate", parts[4] if len(parts) > 4 else "rep1")
        frames.append(stats)
    if frames:
        pd.concat(frames, ignore_index=True).to_csv(CALLS_CSV, index=False)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--effort", nargs="+", default=["low"], choices=["low", "medium", "high"])
    p.add_argument("--workers", nargs="+", type=int, default=[8])
    p.add_argument("--sizes", nargs="+", type=int, default=[40])
    p.add_argument("--suffix", help="extra tag suffix, e.g. rep2 for a determinism repeat")
    p.add_argument("--provider", default=config.PROVIDER)
    p.add_argument("--db", default=str(config.DB_PATH))
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")
    for noisy in ("httpx", "httpcore", "openai", "google_genai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    store = Store(Path(args.db))
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    cells = [(e, w, n) for e in args.effort for n in args.sizes for w in args.workers]
    log.info("%d cells: %s", len(cells), cells)
    for effort, workers, n in cells:
        run_cell(store, effort, workers, n, args.suffix, args.provider)
        rebuild_calls_csv(store)
    log.info("done. %s / %s", BENCH_CSV, CALLS_CSV)


if __name__ == "__main__":
    main()
