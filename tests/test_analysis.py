import math

import pandas as pd
import pytest

from livenerf.analysis import clustered_mean, paired_vs_baseline


def test_clustered_se_matches_naive_when_clusters_are_singletons():
    v = pd.Series([0.0, 1.0, 1.0, 0.0, 1.0])
    mean, se = clustered_mean(v, pd.Series(range(5)))
    naive = v.std(ddof=1) / math.sqrt(len(v))  # with the G/(G-1) correction: the textbook SE of the mean
    assert mean == pytest.approx(0.6)
    assert se == pytest.approx(naive)


def test_clustered_se_grows_with_correlated_clusters():
    v = pd.Series([1.0, 1.0, 1.0, 0.0, 0.0, 0.0])
    _, se_single = clustered_mean(v, pd.Series(range(6)))
    _, se_clustered = clustered_mean(v, pd.Series(["a", "a", "a", "b", "b", "b"]))
    assert se_clustered > se_single


def test_paired_difference():
    base = pd.DataFrame({"item_hash": ["x", "x", "y", "y"], "score": [1.0, 0.8, 0.4, 0.6], "cluster": ["c1", "c1", "c2", "c2"]})
    cur = pd.DataFrame({"item_hash": ["x", "y", "z"], "score": [0.7, 0.5, 1.0], "cluster": ["c1", "c2", "c3"]})
    out = paired_vs_baseline(None, cur, base)
    assert out["items"] == 2  # z has no baseline, so it is not paired
    assert out["delta"] == pytest.approx(((0.7 - 0.9) + (0.5 - 0.5)) / 2)


def test_decision_needs_two_consecutive_qualifying_weeks():
    from livenerf.analysis import decision

    def week(w, delta, se=0.005, errors=0, cli="2.1.280"):
        return {"window": w, "samples": 100, "errors": errors, "delta_vs_baseline": delta, "delta_se": se, "cli_versions": cli}

    rows = [week("w0", math.nan), week("w1", -0.05), week("w2", 0.0), week("w3", -0.05), week("w4", -0.04)]
    out = decision(pd.DataFrame(rows))
    assert [d["change_declared"] for d in out] == [False, False, False, True]
    # too small, too noisy, too many errors, a changed CLI, or a sign flip never count
    for bad in (week("w2", -0.02), week("w2", -0.05, se=0.03), week("w2", -0.05, errors=10), week("w2", -0.05, cli="2.2.0")):
        assert not decision(pd.DataFrame([week("w0", math.nan), week("w1", -0.05), bad]))[-1]["change_declared"]
    assert not decision(pd.DataFrame([week("w0", math.nan), week("w1", -0.05), week("w2", 0.05)]))[-1]["change_declared"]


def test_arms_are_separated():
    from livenerf.analysis import control, primary, synthetic

    df = pd.DataFrame({"model": ["claudecode/claude-opus-5-5"] * 3 + ["claudecode/claude-opus-5"],
                       "family": ["gpqa", "aime", "compute", "gpqa"]})
    assert list(primary(df)["family"]) == ["gpqa", "aime"]
    assert list(synthetic(df)["family"]) == ["compute"]
    assert list(control(df)["model"]) == ["claudecode/claude-opus-5"]


def test_primary_family_lists_agree():
    from livenerf.analysis import PRIMARY_FAMILIES
    from livenerf.benchmarks.data import FAMILIES

    assert set(PRIMARY_FAMILIES) == set(FAMILIES)


def test_realized_mde_shrinks_with_more_samples():
    from livenerf.analysis import realized_mde

    def base(n):
        t0 = pd.Timestamp("2026-09-24", tz="UTC")
        rows = [{"item_hash": f"i{i}", "score": float(k % 2), "error": None,
                 "run_created": t0 + pd.Timedelta(hours=k * 168 / n)} for i in range(20) for k in range(n)]
        return pd.DataFrame(rows)

    small, big = realized_mde(base(4)), realized_mde(base(16))
    assert small["items"] == 20 and big["mde_points"] < small["mde_points"]
    # p = 0.5 everywhere; 16 baseline samples on 7 UTC days, so a 10-day window holds 16 * 10/7:
    # SE = sqrt(20 * 0.25 * (7/160 + 1/16)) / 20
    assert big["se_points"] == pytest.approx(100 * math.sqrt(20 * 0.25 * (7 / 160 + 1 / 16)) / 20, rel=0.01)


def test_realized_mde_counts_run_days_not_span():
    # the real baseline shape: one run a day for 10 UTC days, the first late (22:10) and the last early
    # (00:18), so first-to-last is only ~8.1 days. A 10-day window holds 10 samples per item, not 12.4.
    from livenerf.analysis import realized_mde

    t0 = pd.Timestamp("2026-09-24 22:10", tz="UTC")
    times = [t0] + [pd.Timestamp("2026-09-25 00:18", tz="UTC") + pd.Timedelta(days=d) for d in range(9)]
    assert len({t.date() for t in times}) == 10 and (times[-1] - times[0]).total_seconds() / 86400 < 8.2
    rows = [{"item_hash": f"i{i}", "score": float((i + k) % 2), "error": None, "run_created": t}
            for i in range(20) for k, t in enumerate(times)]
    r = realized_mde(pd.DataFrame(rows))
    assert r["se_points"] == pytest.approx(100 * math.sqrt(20 * 0.25 * (1 / 10 + 1 / 10)) / 20)


def test_classifier_refusal_text_is_a_classifier_event():
    from livenerf.analysis import error_kind

    assert error_kind("claude -p failed (exit 1): Claude Code can't respond to this message with Opus 5. Details: `[bio]`") == "refusal"
    assert error_kind("[fallback] served by ['a', 'b']") == "fallback"
    assert error_kind("claude -p timed out after 900s") == "timeout"


def test_paired_tokens_is_a_per_item_ratio():
    from livenerf.analysis import paired_tokens_vs_baseline

    base = pd.DataFrame({"item_hash": ["x", "x", "y"], "output_tokens": [100.0, 100.0, 400.0], "cluster": ["x", "x", "y"]})
    cur = pd.DataFrame({"item_hash": ["x", "y"], "output_tokens": [50.0, 200.0], "cluster": ["x", "y"]})
    out = paired_tokens_vs_baseline(cur, base)
    assert out["items"] == 2 and out["change_pct"] == pytest.approx(-50.0)


def test_decision_requires_the_same_harness():
    from livenerf.analysis import decision

    rows = [{"window": f"w{i}", "delta_vs_baseline": d, "delta_se": 0.005, "samples": 100, "errors": 0,
             "cli_versions": "2.1.280", "harness_hashes": h}
            for i, (d, h) in enumerate([(math.nan, "aaa"), (-0.05, "aaa"), (-0.05, "aaa"), (-0.05, "bbb")])]
    out = decision(pd.DataFrame(rows))
    assert out[1]["change_declared"] and not out[2]["qualifies"]


def test_baseline_is_exactly_the_first_window_when_day_1_starts_late():
    """Issue #9: day 1 at 22:10 UTC, later runs just after midnight. The baseline must hold days 1-10
    only, and the second and third 10-day windows must both start at or after the cutoff."""
    from livenerf.analysis import baseline_end_for

    runs = [pd.Timestamp("2026-09-24 22:10", tz="UTC")] + \
        [pd.Timestamp("2026-09-25 00:20", tz="UTC") + pd.Timedelta(days=k) for k in range(29)]
    end = pd.Timestamp(baseline_end_for(pd.DataFrame({"run_created": runs})))
    assert end == pd.Timestamp("2026-10-04 00:00", tz="UTC")
    assert sum(r < end for r in runs) == 10
    origin = runs[0].floor("D")
    window_starts = [origin + pd.Timedelta(days=10 * k) for k in range(3)]
    assert window_starts[0] < end <= window_starts[1]


def test_speed_is_read_from_the_logs():
    """Issue #16, on a committed pilot log: Claude Code reported 1569 ms, 1636 ms and 1340 ms for 29 tokens."""
    from livenerf.analysis import load_samples
    from livenerf.common import REPO_ROOT

    df = load_samples(str(REPO_ROOT / "data" / "pilot" / "v1")).set_index("id")
    row = df.loc["compute-000"]
    assert (row["ttft_s"], row["answer_s"], row["api_s"]) == (1.569, 1.636, 1.340)
    assert row["tokens_per_s"] == pytest.approx(29 / 1.340)


def _series(days: int, tokens=lambda day, n: n, api_s=lambda day, n: 1.2 + n / 130) -> pd.DataFrame:
    """One run a day of 20 questions of 100 to 2,000 tokens. A call takes 1.2 s to start, then 130 tokens/s."""
    rows = []
    for day in range(days):
        for i in range(20):
            n = tokens(day, 100 * (i + 1))
            t = api_s(day, n)
            rows.append({"run_created": pd.Timestamp("2026-09-24 05:00", tz="UTC") + pd.Timedelta(days=day),
                         "item_hash": f"i{i}", "cluster": f"i{i}", "score": float((i + day) % 2), "error": None,
                         "error_kind": None, "output_tokens": n, "reasoning_tokens": 0, "ttft_s": 0.9 * t,
                         "answer_s": t + 0.1, "api_s": t, "tokens_per_s": n / t, "cli_version": "2.1.280",
                         "harness_content": "aaa"})
    return pd.DataFrame(rows)


def test_shorter_answers_are_not_read_as_slower_serving():
    from livenerf.analysis import summarize

    df = _series(20, tokens=lambda day, n: n if day < 10 else 0.7 * n)  # days 11-20 think 30% less
    base, window = summarize(df, freq="F").to_dict("records")
    assert window["tokens_per_s_median"] < base["tokens_per_s_median"]  # looks slower, only because of the start-up time
    assert window["answer_s_change_pct"] < -20
    assert window["equal_length_change_pct"] == pytest.approx(0, abs=1e-6)


def test_slower_serving_shows_at_equal_length():
    from livenerf.analysis import speed_table, summarize

    df = _series(20, api_s=lambda day, n: (1.2 + n / 130) * (1 if day < 10 else 1.25))
    summary = summarize(df, freq="F")
    assert summary["equal_length_change_pct"].iloc[1] == pytest.approx(25)
    base, window = speed_table(summary).splitlines()[2:]
    assert base.endswith("| baseline | baseline | baseline |") and "+25.0%" in window


def test_logs_without_timings_leave_the_primary_table_alone():
    from livenerf.analysis import SPEED_COLUMNS, decision, markdown_table, speed_table, summarize

    timed = _series(30)
    untimed = timed.assign(**dict.fromkeys((*SPEED_COLUMNS, "api_s"), math.nan))
    a, b = summarize(timed, freq="F"), summarize(untimed, freq="F")
    assert markdown_table(a) == markdown_table(b) and decision(a) == decision(b)
    assert speed_table(b).splitlines()[-1].endswith("| - | - | - | - | - | - |")
