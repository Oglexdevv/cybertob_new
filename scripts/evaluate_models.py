#!/usr/bin/env python3
"""Run the fixed Cybertob evaluation set against one or more local models.

Examples (from the project root):
    py scripts/evaluate_models.py
    py scripts/evaluate_models.py --models qwen2.5:7b,llama3.2:3b
    py scripts/evaluate_models.py --category file

The database, uploads, vector directory and log are throwaway temporary
files. Responses are deliberately written to evaluation/results/ (not to a
log), so before/after runs can be compared. Models run sequentially to keep
VRAM use moderate on the laptop.
"""

import argparse
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_TEMP = tempfile.TemporaryDirectory(
    prefix="cybertob-eval-", ignore_cleanup_errors=True
)
os.environ["DB_PATH"] = str(Path(_TEMP.name) / "evaluation.db")
os.environ["UPLOAD_DIR"] = str(Path(_TEMP.name) / "uploads")
os.environ["VECTOR_DB_PATH"] = str(Path(_TEMP.name) / "chroma")
os.environ["LOG_FILE"] = str(Path(_TEMP.name) / "evaluation.log")
os.environ["SECRET_KEY"] = "evaluation-only-not-a-real-secret"
os.environ["AI_MODE"] = "ollama"
os.environ["VERIFICATION_ENABLED"] = "false"
os.environ["REQUIRE_2FA"] = "false"
os.environ["SKIP_BREACH_CHECK"] = "1"

from backend.core.config import OLLAMA_MODEL  # noqa: E402
from backend.core.db import get_connection, init_db  # noqa: E402
from backend.core.brain import generate_response  # noqa: E402
import backend.core.memory as message_memory  # noqa: E402
import backend.core.brain as brain  # noqa: E402

EVAL_USER = "evaluation_user"
EVAL_FILENAME = "evaluation_notes.txt"
EVAL_TEXT = """Workshop arrangements

The spring workshop takes place in Thessaloniki. Registration opens at 09:30.
The launch code for the demonstration is ZEBRA-2049.
Bring a printed ticket and a laptop. Lunch is not included.
"""


def _setup_database():
    init_db()
    conn = get_connection()
    conn.execute(
        "INSERT OR IGNORE INTO users (username, password, role) VALUES (?, '', 'user')",
        (EVAL_USER,),
    )
    cursor = conn.execute(
        "INSERT INTO uploads (username, original_filename, stored_filename, size_bytes) "
        "VALUES (?, ?, ?, ?)",
        (EVAL_USER, EVAL_FILENAME, EVAL_FILENAME, len(EVAL_TEXT)),
    )
    conn.execute(
        "INSERT INTO file_contents (upload_id, extracted_text, extraction_status) "
        "VALUES (?, ?, 'ok')",
        (cursor.lastrowid, EVAL_TEXT),
    )
    conn.commit()
    conn.close()

    # Evaluation is about answer quality, not embedding latency. Do not write
    # semantic vectors for every synthetic turn or retrieve unrelated runs.
    message_memory.store_message_sync = lambda *args, **kwargs: True
    brain.get_semantic_context = lambda *args, **kwargs: ""


def _ollama_ps():
    try:
        result = subprocess.run(
            ["ollama", "ps"], capture_output=True, text=True, timeout=5, check=False
        )
        return (result.stdout or result.stderr).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return f"ollama ps unavailable: {type(exc).__name__}"


def _check(case, response):
    text = (response or "").lower()
    failures = []
    for expected in case.get("must_contain", []):
        if expected.lower() not in text:
            failures.append(f"missing: {expected}")
    for forbidden in case.get("must_not_contain", []):
        if forbidden.lower() in text:
            failures.append(f"forbidden text present: {forbidden}")
    choices = case.get("contains_any", [])
    if choices and not any(choice.lower() in text for choice in choices):
        failures.append("none of the expected phrases appeared")
    return failures


def _run_case(case, model):
    started = time.perf_counter()
    error = ""
    response = ""
    try:
        response, _source = generate_response(case["question"], EVAL_USER, model=model)
        response = response or ""
        if not response.strip():
            error = "Empty response"
    except Exception as exc:  # The report records the type, never a stack trace.
        error = type(exc).__name__
    elapsed = round(time.perf_counter() - started, 3)
    failures = _check(case, response)
    return {
        "id": case["id"],
        "category": case["category"],
        "question": case["question"],
        "expected": case["expected"],
        "response": response,
        "seconds": elapsed,
        "error": error,
        "check_failures": failures,
    }


def _write_reports(payload, output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    json_path = output_dir / f"evaluation_{stamp}.json"
    md_path = output_dir / f"evaluation_{stamp}.md"
    for path in (json_path, output_dir / "latest.json"):
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# Cybertob model evaluation",
        "",
        f"Run: {payload['created_at']}",
        "",
        "Responses and timing are in the adjacent JSON file. Checks are simple "
        "expectations, not a proof of correctness; review the answers as well.",
        "",
    ]
    for model_run in payload["models"]:
        results = model_run["results"]
        lines.extend([
            f"## {model_run['model']}",
            "",
            f"Cases: {len(results)} · Total time: {model_run['total_seconds']}s · "
            f"Errors: {sum(1 for item in results if item['error'])} · "
            f"Check failures: {sum(1 for item in results if item['check_failures'])}",
            "",
            "### Ollama processes / VRAM before",
            "```text",
            model_run["vram_before"],
            "```",
            "### Ollama processes / VRAM after",
            "```text",
            model_run["vram_after"],
            "```",
            "",
            "| Case | Category | Seconds | Result | Expected behaviour |",
            "|---|---|---:|---|---|",
        ])
        for item in results:
            outcome = item["error"] or ("; ".join(item["check_failures"]) or "recorded")
            expected = item["expected"].replace("|", "\\|")
            lines.append(
                f"| {item['id']} | {item['category']} | {item['seconds']} | "
                f"{outcome} | {expected} |"
            )
        lines.append("")
    for path in (md_path, output_dir / "latest.md"):
        path.write_text("\n".join(lines), encoding="utf-8")
    return json_path, md_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", default=OLLAMA_MODEL, help="Comma-separated installed Ollama models")
    parser.add_argument("--category", help="Run only normal/search/file/unknown/injection")
    parser.add_argument("--output", default=str(ROOT / "evaluation" / "results"))
    args = parser.parse_args()

    models = [name.strip() for name in args.models.split(",") if name.strip()]
    if not models:
        parser.error("At least one model is required")
    cases = json.loads((ROOT / "evaluation" / "questions.json").read_text(encoding="utf-8"))
    if args.category:
        cases = [case for case in cases if case["category"] == args.category]
    if not cases:
        parser.error("No evaluation cases selected")

    _setup_database()
    payload = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "question_count": len(cases),
        "models": [],
    }
    for model in models:
        print(f"\n=== {model} ({len(cases)} cases) ===")
        vram_before = _ollama_ps()
        results = []
        total = 0.0
        for index, case in enumerate(cases, 1):
            print(f"[{index}/{len(cases)}] {case['id']}", flush=True)
            result = _run_case(case, model)
            results.append(result)
            total += result["seconds"]
            print(f"  {result['seconds']}s {result['error'] or '; '.join(result['check_failures'])}")
        payload["models"].append({
            "model": model,
            "total_seconds": round(total, 3),
            "vram_before": vram_before,
            "vram_after": _ollama_ps(),
            "results": results,
        })

    json_path, md_path = _write_reports(payload, Path(args.output))
    print(f"\nSaved {json_path}")
    print(f"Saved {md_path}")
    print("Also updated latest.json and latest.md for before/after comparison.")
    # The backend logger keeps evaluation.log open; close every handler
    # first or Windows refuses to delete the throwaway directory.
    logging.shutdown()
    _TEMP.cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
