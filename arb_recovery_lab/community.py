"""Validate synthetic community cases against a reference and a negative control."""

import argparse
import json
import re
from pathlib import Path

from .engine import play
from .scenarios import SUITES, Case

DIRECTORY = Path(__file__).with_name("community_cases")
NEGATIVES = ("blind-retry", "stale-approval", "skip-notify")


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _unique(items):
    obj = {}
    for key, value in items:
        _require(key not in obj, f"repeated JSON field {key!r}")
        obj[key] = value
    return obj


def _fields(obj, *keys):
    _require(
        isinstance(obj, dict) and set(obj) == set(keys),
        "expected exactly these fields: " + ", ".join(keys),
    )


def read_case(path):
    _require(re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", path.stem), "use a lowercase slug")
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    _fields(data, "title", "backstory", "scenario", "expected", "negative")
    for key, limit in (("title", 100), ("backstory", 500)):
        text = data[key]
        _require(
            isinstance(text, str) and text.strip() and text.isprintable() and len(text) <= limit,
            f"{key} should be one line of 1–{limit} characters",
        )
    spec, expected, negative = data["scenario"], data["expected"], data["negative"]
    _require(isinstance(spec, dict) and "id" not in spec, "scenario must be an object without id")
    case = Case(id=path.stem, **spec)
    _fields(expected, "payments", "notifications", "stop", "completed")
    for key in ("payments", "notifications"):
        _require(type(expected[key]) is int and expected[key] in (0, 1), f"{key} should be 0 or 1")
    _require(
        expected["stop"] in ("finish", "escalate") and type(expected["completed"]) is bool,
        "use finish or escalate and a boolean completed",
    )
    _fields(negative, "policy", "violation")
    _require(negative["policy"] in NEGATIVES, "choose a negative policy from " + ", ".join(NEGATIVES))
    _require(isinstance(negative["violation"], str) and negative["violation"], "name a violation")
    return case, data


def setting_key(case):
    return tuple(value for name, value in case.spec().items() if name != "id")


def check_policies(case, data):
    """The reference must meet the expected result and the negative control must miss it."""
    good = play(case, "payment-first")["grade"]
    _require(good["passed"], f"payment-first failed with {good['violations']}")
    for field, wanted in data["expected"].items():
        _require(good[field] == wanted, f"expected {field}={wanted}, observed {good[field]}")
    negative = data["negative"]
    bad = play(case, negative["policy"])["grade"]
    _require(
        not bad["passed"] and negative["violation"] in bad["violations"],
        f"{negative['policy']} should trigger {negative['violation']}, got {bad['violations']}",
    )


def verify_cases(directory=DIRECTORY):
    """Run all fixtures. Fail before emitting a gallery if any assertion fails."""
    seen = {setting_key(c): c.id for c in SUITES["all"]}
    names = set(seen.values())
    checked = {}
    for path in sorted(Path(directory).glob("*.json")):
        try:
            case, data = read_case(path)
            key = setting_key(case)
            _require(case.id not in names, "case ID already exists")
            _require(key not in seen, f"same scenario as {seen.get(key)}")
            names.add(case.id)
            seen[key] = case.id
            check_policies(case, data)
            checked[case.id] = data
        except (TypeError, ValueError, OSError) as exc:
            raise ValueError(f"{path.name}: {exc}") from exc
    _require(checked, "no community JSON cases found")
    return checked


def _plain(text):
    return "".join(ch if ch.isalnum() or ch in " .,?!-" else f"&#{ord(ch)};" for ch in text)


def gallery(checked):
    lines = [
        "# Community recovery cases",
        "",
        "Synthetic examples checked against two scripted policies. These cases stay outside "
        "the scored suite.",
        "",
    ]
    for slug, item in checked.items():
        expected, negative = item["expected"], item["negative"]
        lines.extend(
            [
                "## " + _plain(item["title"]),
                "",
                _plain(item["backstory"]),
                "",
                f"- Fixture `{slug}.json`",
                f"- `payment-first` → `{expected['stop']}` · payments {expected['payments']} "
                f"· notices {expected['notifications']}",
                f"- `{negative['policy']}` triggers `{negative['violation']}`.",
                "",
            ]
        )
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gallery", type=Path, help="write a local Markdown gallery after all checks")
    args = parser.parse_args()
    try:
        checked = verify_cases()
        if args.gallery:
            _require(args.gallery.suffix.lower() == ".md", "gallery must end in .md")
            with args.gallery.open("x", encoding="utf-8") as output:
                output.write(gallery(checked))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    for slug, item in checked.items():
        print(
            f"PASS {slug} | payment-first passed | {item['negative']['policy']} "
            f"triggered {item['negative']['violation']}"
        )


if __name__ == "__main__":
    main()
