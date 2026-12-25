"""Publish only the selected business run. No raw forms, comments or full responses."""
import json
import os
from pathlib import Path
import re
import tempfile

from business.artifacts import utc_now
from business.cases import load_cases, select_cases


def build_manifest(target, cases, filters, run_id, job, build):
    summary = json.loads((target / "summary.json").read_text(encoding="utf8"))
    outcomes = {row["case_id"]: row["outcome"] for row in summary["cases"]}
    if (summary["mode"] != "live" or len(outcomes) != len(summary["cases"])
            or set(outcomes) != {case["case_id"] for case in cases}):
        raise ValueError("business_scope_mismatch")
    rows = []
    for c in cases:
        key = c["case_id"]
        row = {k: c[k] for k in ("case_id", "entry_url", "provider", "flow_kind")}
        partner = c.get("flow_adapter") == "partner_link"
        row.update(outcome=outcomes[key], partner=partner)
        path = target / key / "submission_lookup.json"
        if row["outcome"] == "skipped":
            version = target / key / "version-check.json"
            if version.exists():
                row["skip_reason"] = json.loads(version.read_text(encoding="utf8")).get("reason")
        if path.exists():
            lookup = json.loads(path.read_text(encoding="utf8"))
            if (partner or lookup.get("run_id") != run_id or lookup.get("environment") != "prod"
                    or any(lookup.get(k) != row[k] for k in ("case_id", "entry_url", "provider", "flow_kind"))):
                raise ValueError("business_lookup_mismatch")
            row["lookup"] = {k: lookup.get(k) for k in (
                "run_id", "case_id", "environment", "success", "submission_started_at_utc",
                "confirmation_observed_at_utc", "evidence",
            )}
        rows.append(row)
    return dict(schema_version=3, job=job, build_number=build, run_id=run_id, environment="prod",
                filters=filters, selected=len(cases), cases=rows, finished_at=utc_now())


def publish(target: Path, root: Path, run_id: str):
    if (not re.fullmatch(r"[1-9]\d*", run_id) or os.environ["JOB_NAME"] != "Business_leads_test"
            or run_id != os.environ["BUILD_NUMBER"]):
        raise ValueError("unexpected_business_job")
    filters = {k: os.environ.get("BIZ_" + k.upper(), "").strip() or "all"
               for k in ("provider", "case_id", "flow_kind", "domain")}
    cases = select_cases(load_cases(Path(os.getenv("BIZ_CASE_FILE") or "config/business_cases.json")), "prod",
                         active_only=True, **filters)
    data = build_manifest(target, cases, filters, run_id, os.environ["JOB_NAME"], os.environ["BUILD_NUMBER"])
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        path = Path(tmp) / "manifest.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
        path.chmod(0o600)
        # Never overwrite an earlier run or expose a partially written manifest.
        os.link(path, root / (run_id + ".json"))
