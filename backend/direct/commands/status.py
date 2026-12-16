"""status: DB path, role counts and the latest runs."""

from __future__ import annotations

import json


def register(subparsers):
    p = subparsers.add_parser("status", help="show role counts and recent sweep runs")
    p.add_argument("--runs", type=int, default=3, help="how many recent runs to list (default 3)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=run)


def run(args) -> int:
    from direct import store
    from direct.cli import open_db_from_args

    conn = open_db_from_args(args)
    path = conn.execute("PRAGMA database_list").fetchone()["file"] or ":memory:"
    total = conn.execute("SELECT COUNT(*) AS n FROM roles").fetchone()["n"]
    open_n = conn.execute("SELECT COUNT(*) AS n FROM roles WHERE closed_at IS NULL").fetchone()["n"]
    info = {
        "db": path,
        "roles": {
            "total": total,
            "open": open_n,
            "by_verdict": store.count_roles(conn, "verdict"),
            "by_status": store.count_roles(conn, "status"),
        },
        "runs": [],
    }
    for run_row in store.latest_runs(conn, args.runs):
        cov = run_row["coverage"]
        info["runs"].append(
            {
                "id": run_row["id"],
                "started_at": run_row["started_at"],
                "mode": run_row.get("mode"),
                "pass_count": run_row["pass_count"],
                "targets": len(cov.get("targets", [])),
                "status_counts": cov.get("summary", {}).get("status_counts", {}),
                "degraded": cov.get("flags", {}).get("degraded", []),
                "candidate_is_example": cov.get("flags", {}).get("candidate_is_example"),
            }
        )
    conn.close()
    if args.json:
        print(json.dumps(info, indent=2, sort_keys=True))
        return 0
    print(f"db      : {info['db']}")
    print(f"roles   : {total} total, {open_n} open")
    for label in ("by_verdict", "by_status"):
        parts = ", ".join(f"{k}={v}" for k, v in sorted(info["roles"][label].items())) or "-"
        print(f"{label:<8}: {parts}")
    if not info["runs"]:
        print("runs    : none yet (python -m direct sweep)")
    for r in info["runs"]:
        counts = ", ".join(f"{k}={v}" for k, v in sorted(r["status_counts"].items())) or "-"
        print(f"run #{r['id']} {r['started_at']} mode={r['mode']} targets={r['targets']} PASS={r['pass_count']} [{counts}]")
        if r["degraded"]:
            print(f"        degraded: {'; '.join(r['degraded'])}")
    return 0
