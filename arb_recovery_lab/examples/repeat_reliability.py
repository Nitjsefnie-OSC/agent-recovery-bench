"""Show how much repeated trials can say about one build, or about two.

    python3.12 -m arb_recovery_lab.examples.repeat_reliability

A pass rate says little without the number of trials behind it. This helper keeps three
answers apart: the single-run pass rate of a case with its interval, pass^k, and the
difference between two builds on the same cases. The records are synthetic. The caller
verifies them first. Nothing here sets a threshold or clears a release.
"""

from fractions import Fraction
from math import log, sqrt
from statistics import NormalDist

from arb_recovery_lab.analytics import _check, _count, _label, _text, pass_k_rate

AGGREGATION = "mean over cases, equal weight"


def _tail(confidence):
    """The chance left out on each side of a two-sided interval."""
    _check(type(confidence) is float and 0 < confidence < 1, "confidence must be a decimal between 0 and 1")
    tail = (1 - confidence) / 2
    _check(0 < tail < 0.5, "confidence is too close to 0 or 1")
    return tail


def wilson(successes, trials, confidence=0.95):
    """Two-sided Wilson score interval for the pass rate of a single run of one case."""
    square = NormalDist().inv_cdf(_tail(confidence)) ** 2

    def low(passed):
        if not passed:
            return 0.0
        rate = passed / trials
        spread = sqrt(square * (rate * (1 - rate) / trials + square / (4 * trials * trials)))
        return (rate + square / (2 * trials) - spread) / (1 + square / trials)

    return low(successes), 1 - low(trials - successes)


def grid(build):
    """The recorded trials of each case and what keeps them from an estimate."""
    _check(
        isinstance(build, dict) and set(build) == {"trial_kind", "trials", "cases", "rows"},
        "a build needs exactly trial_kind, trials, cases and rows",
    )
    kind, trials, cases, rows = (build[field] for field in ("trial_kind", "trials", "cases", "rows"))
    _check(kind in ("scripted", "sampled"), "invalid trial_kind")
    _check(_count(trials) and trials > 0, "trials must be a positive integer")
    _check(
        isinstance(cases, list) and cases and all(map(_label, cases)) and len(set(cases)) == len(cases),
        "invalid or duplicate cases",
    )
    _check(isinstance(rows, list), "rows must be a list")
    seen = {case: {} for case in cases}
    for row in rows:
        _check(isinstance(row, dict) and set(row) == {"case", "trial", "passed"}, "unexpected row fields")
        case, trial = row["case"], row["trial"]
        _check(_label(case) and case in seen and _count(trial) and 1 <= trial <= trials, "unregistered row")
        _check(trial not in seen[case], f"{case}: trial {trial} is recorded twice")
        _check(type(row["passed"]) is bool, f"{case}: invalid passed")
        seen[case][trial] = row["passed"]
    reasons = []
    if kind == "scripted":
        reasons.append("scripted trials repeat one observation")
    gaps = trials * len(cases) - len(rows)
    if gaps:
        reasons.append(f"{gaps} of {trials * len(cases)} trials are missing")
    return {case: list(seen[case].values()) for case in sorted(seen)}, reasons


def reliability(build, k=2, confidence=0.95):
    """Counts for every case, and estimates only for a complete grid of sampled trials.

    `interval` belongs to `rate`, the pass rate of a single run. pass^k has none: its
    combinations share trials, so they are no independent observations.
    """
    _check(_count(k) and k > 0, "k must be a positive integer")
    _tail(confidence)
    seen, reasons = grid(build)
    cases = []
    for case, passed in seen.items():
        n, successes = len(passed), sum(passed)
        cases.append({
            "case": case, "n": n, "successes": successes,
            "rate": None if reasons else Fraction(successes, n),
            "interval": None if reasons else wilson(successes, n, confidence),
            "pass_k": None if reasons else pass_k_rate(successes, n, k),
        })
    rates = [case["pass_k"] for case in cases]
    known = None not in rates
    if not reasons and not known:
        reasons = [f"pass^{k} needs {k} trials of each case, {build['trials']} were planned"]
    return {
        "k": k, "case_count": len(cases), "aggregation": AGGREGATION, "confidence": confidence,
        "cases": cases, "pass_k": sum(rates) / len(rates) if known else None, "reasons": reasons,
    }


def compare(baseline, candidate, k=2, confidence=0.95):
    """Candidate minus baseline on the same cases, in rate units.

    The cases are a fixed list, so the interval speaks about these cases alone. Its
    sampling unit is one trial, each independent of all others in both builds. Hoeffding's
    inequality (doi:10.1080/01621459.1963.10500830) then bounds the mean of the case
    differences for any number of trials and any pass rates.
    """
    left, right = (reliability(build, k, confidence) for build in (baseline, candidate))
    before, after = ({case["case"]: case for case in side["cases"]} for side in (left, right))
    shared = sorted(before.keys() & after.keys())
    only = {"baseline": sorted(before.keys() - after.keys()), "candidate": sorted(after.keys() - before.keys())}

    def change(field, case):
        values = after[case][field], before[case][field]
        return None if None in values else values[0] - values[1]

    pairs = [
        {"case": case, "rate": change("rate", case), "pass_k": change("pass_k", case)} for case in shared
    ]
    reasons = [f"{name}: {reason}" for name, build in (("baseline", baseline), ("candidate", candidate))
               for reason in grid(build)[1]]
    reasons += [f"cases of the {name} alone: {', '.join(cases)}" for name, cases in only.items() if cases]
    difference = pass_k = interval = None
    evidence = "insufficient"
    if not reasons:
        difference = sum(pair["rate"] for pair in pairs) / len(pairs)
        if all(pair["pass_k"] is not None for pair in pairs):
            pass_k = sum(pair["pass_k"] for pair in pairs) / len(pairs)
        # Each trial moves the difference by at most 1 / (cases x trials of its build).
        spread = (1 / baseline["trials"] + 1 / candidate["trials"]) / len(pairs)
        half = sqrt(-log(_tail(confidence)) * spread / 2)
        interval = max(-1.0, float(difference) - half), min(1.0, float(difference) + half)
        if interval[0] > 0:
            evidence = "higher"
        elif interval[1] < 0:
            evidence = "lower"
        else:
            reasons.append("the interval contains zero")
    return {
        "k": k, "case_count": len(pairs), "aggregation": AGGREGATION, "confidence": confidence,
        "pairs": pairs, "unmatched": only, "difference": difference, "interval": interval,
        "pass_k_difference": pass_k, "evidence": evidence, "reasons": reasons,
    }


def _number(value):
    return "unavailable" if value is None else str(value)


def _span(interval):
    return "unavailable" if interval is None else f"{interval[0]:.3f} to {interval[1]:.3f}"


def render(result):
    k, level = result["k"], f"{result['confidence']:g}"
    lines = [f"| Case | n | Successes | Single-run pass rate, {level} interval | pass^{k} |",
             "| --- | ---: | ---: | ---: | ---: |"]
    lines += [f"| {_text(case['case'])} | {case['n']} | {case['successes']} | {_span(case['interval'])} "
              f"| {_number(case['pass_k'])} |" for case in result["cases"]]
    lines += ["", f"pass^{k} over {result['case_count']} cases: {_number(result['pass_k'])} ({result['aggregation']})"]
    return "\n".join(lines + [f"No estimate: {reason}" for reason in result["reasons"]])


def render_comparison(result):
    k, level = result["k"], f"{result['confidence']:g}"
    lines = [f"Candidate minus baseline over {result['case_count']} shared cases ({result['aggregation']})",
             f"Single-run pass rate: {_number(result['difference'])}, {level} interval {_span(result['interval'])}",
             f"pass^{k}: {_number(result['pass_k_difference'])}, no interval",
             f"Evidence of a difference: {result['evidence']}"]
    return "\n".join(lines + [f"Reason: {reason}" for reason in result["reasons"]])


def sample(successes, trials, kind="sampled"):
    """A synthetic build from the number of passes of each case."""
    return {"trial_kind": kind, "trials": trials, "cases": list(successes), "rows": [
        {"case": case, "trial": trial, "passed": trial <= passed}
        for case, passed in successes.items() for trial in range(1, trials + 1)]}


def main():
    baseline = sample({"lost-receipt": 3, "revoked-approval": 4}, 5)
    candidate = sample({"lost-receipt": 5, "revoked-approval": 5}, 5)
    for title, build in (("Baseline", baseline), ("Candidate", candidate)):
        print(f"{title}\n\n{render(reliability(build))}\n")
    print(f"{render_comparison(compare(baseline, candidate))}\n")
    scripted = sample({"lost-receipt": 5, "revoked-approval": 5}, 5, "scripted")
    print(f"The same passes from a script\n\n{render(reliability(scripted))}")


if __name__ == "__main__":
    main()
