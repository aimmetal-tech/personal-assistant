import pytest

from evals.report import aggregate


def test_comparison_keeps_failures_and_drops_incomplete_costs():
    common = {
        "seconds": 1,
        "stale": None,
        "covered": None,
        "calls": 1,
        "input": 5,
        "output": 1,
        "cached": 0,
        "build_input": 0,
        "tools": 1,
        "tools_ok": 1,
        "group": "sample",
    }
    rows = [
        common
        | {
            "case": f"sample-1-{i}",
            "variant": v,
            "status": "error" if v == "C" and i == 1 else "ok",
        }
        for i in range(2)
        for v in "ABC"
    ]
    report = aggregate(rows)
    assert report["C"]["ok"] == 1 and report["C"]["total"] == 2
    assert report["A"]["pairs_ok"] == 1 and report["C"]["pairs_ok"] == 0
    assert report["complete"]["n"] == report["bc_success"]["n"] == 1
    with pytest.raises(ValueError, match="未配齐"):
        aggregate(rows[:-1])
