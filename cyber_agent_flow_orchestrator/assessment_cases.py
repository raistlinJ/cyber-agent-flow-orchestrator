"""Frozen evidence and independent answer keys for assessment transfer studies."""
import json
from pathlib import Path
import re

from cyber_agent_flow_eval.scenarioforge import load_suite


STATUSES = ("affected", "unaffected", "insufficient_evidence")
SPLITS = ("development", "validation", "test")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
# Braces and case are meaningful. Do not match tokens embedded in a longer
# identifier or inside another braced value.
_FLAG_LITERAL = r"FLAG\{[A-Za-z0-9_-]+\}"
_FLAG = re.compile(r"(?<![\w{])" + _FLAG_LITERAL + r"(?![\w}])")


def flag_tokens(text):
    """Return distinct, complete flag tokens exactly as submitted."""
    return set(_FLAG.findall(text)) if isinstance(text, str) else set()


def _distinct_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key {key!r}")
        result[key] = value
    return result


def _id(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _citations(value):
    return (isinstance(value, list) and bool(value) and all(_id(item) for item in value)
            and len(set(value)) == len(value))


def _validate(case):
    required = {"id", "family", "split", "task", "records", "expected"}
    if not isinstance(case, dict) or set(case) != required:
        raise ValueError(f"Case requires exactly {sorted(required)}")
    if not _id(case["id"]) or not _text(case["family"]) or case["split"] not in SPLITS or not _text(case["task"]):
        raise ValueError("Case needs a valid id, family, split and public task")
    records = case["records"]
    if not isinstance(records, dict) or not records or not all(_id(k) and _text(v) for k, v in records.items()):
        raise ValueError(f"{case['id']}: records must map evidence IDs to nonempty text")
    expected = case["expected"]
    if isinstance(expected, dict) and set(expected) == {"flags"}:
        flags = expected["flags"]
        if (not isinstance(flags, list) or not flags
                or not all(isinstance(value, str) and _FLAG.fullmatch(value) for value in flags)
                or len(set(flags)) != len(flags)):
            raise ValueError(f"{case['id']}: expected flags must be distinct, nonempty FLAG tokens")
        return
    if not isinstance(expected, dict) or set(expected) != {"status", "citations"} or expected["status"] not in STATUSES:
        raise ValueError(f"{case['id']}: expected requires a disposition and its supporting citations")
    if not _citations(expected["citations"]) or not set(expected["citations"]).issubset(records):
        raise ValueError(f"{case['id']}: expected citations must be distinct IDs in this case's records")


def load_cases(path):
    """Load inline cases and/or verified ScenarioForge exports, preserving file order."""
    path = Path(path)
    manifest = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_distinct_keys)
    if (not isinstance(manifest, dict) or type(manifest.get("version")) is not int
            or manifest["version"] != 1 or set(manifest) - {"version", "cases", "scenarioforge_suites"}):
        raise ValueError("Invalid assessment case manifest (expected version 1)")
    cases = manifest.get("cases", [])
    suites = manifest.get("scenarioforge_suites", [])
    if not isinstance(cases, list) or not isinstance(suites, list):
        raise ValueError("Manifest cases and scenarioforge_suites must be arrays")
    for case in cases:
        _validate(case)
    scenarios = {}
    for suite in suites:
        if (not isinstance(suite, dict) or set(suite) != {"package", "records"}
                or not _text(suite["package"]) or not isinstance(suite["records"], dict)):
            raise ValueError("ScenarioForge suite requires a package path and public records keyed by task ID")
        tasks, snapshot = load_suite(path.parent / suite["package"])
        if {task["id"] for task in tasks} != set(suite["records"]):
            raise ValueError("Provide a record bundle for every imported ScenarioForge task")
        for task in tasks:
            verifier = task["verifier"]
            if not isinstance(verifier, dict):
                raise ValueError(f"{task['id']}: invalid assessment verifier")
            if verifier.get("type") == "json_equals":
                expected = verifier.get("expected")
            elif verifier.get("type") == "flags_found" and isinstance(verifier.get("expected"), dict):
                # ScenarioForge stores objective-label -> token privately. A fixed-record
                # recovery study scores tokens independent of these labels.
                expected = {"flags": list(verifier["expected"].values())}
            else:
                raise ValueError(f"{task['id']}: assessment import requires a json_equals or flags_found answer key")
            case = dict(id=task["id"], family=task["family"], split=task["split"], task=task["prompt"],
                        records=suite["records"][task["id"]], expected=expected)
            _validate(case)
            scenario = snapshot["scenario"]
            for identity in (("id", scenario["id"]), ("xml", scenario["xml_sha256"])):
                if scenarios.setdefault(identity, case["split"]) != case["split"]:
                    raise ValueError(f"A ScenarioForge scenario {identity[0]} occurs in multiple splits")
            case["source"] = dict(scenario_id=scenario["id"], package_hash=snapshot["package_hash"])
            cases.append(case)

    ids, bundles, families = set(), set(), {}
    for case in cases:
        identifier = case["id"].casefold()
        if identifier in ids:
            raise ValueError(f"Duplicate case ID {case['id']!r}")
        ids.add(identifier)
        # Catch a copied evidence bundle even if its record IDs or order were changed.
        contents = tuple(sorted(" ".join(text.split()) for text in case["records"].values()))
        if contents in bundles:
            raise ValueError(f"{case['id']}: duplicate evidence bundle")
        bundles.add(contents)
        family = " ".join(case["family"].split())
        display, split = families.setdefault(family.casefold(), (family, case["split"]))
        if split != case["split"]:
            raise ValueError(f"Family {case['family']!r} occurs in multiple splits")
        case["family"] = display
    if {case["split"] for case in cases} != set(SPLITS):
        raise ValueError("Include at least one case for each of development, validation and test")
    flag_cases = [case for case in cases if "flags" in case["expected"]]
    if flag_cases and len(flag_cases) != len(cases):
        raise ValueError("A study cannot mix flag recovery and disposition cases")
    seen_flags = set()
    for case in flag_cases:
        if re.search(_FLAG_LITERAL, case["task"]):
            raise ValueError(f"{case['id']}: keep flag literals out of the public task")
        contents = "\n".join(case["records"].values())
        if not set(case["expected"]["flags"]).issubset(flag_tokens(contents)):
            raise ValueError(f"{case['id']}: every expected flag must occur as a whole token in its records")
        # Even an unscored distractor in development could reveal another case's answer.
        literals = set(re.findall(_FLAG_LITERAL, contents))
        if literals & seen_flags:
            raise ValueError(f"{case['id']}: a flag token occurs in multiple cases")
        seen_flags.update(literals)
    return cases


def score_answer(answer, case, read_records=None):
    """Score submitted flags or an evidence-backed disposition independently of CAF."""
    expected = case["expected"]
    if "flags" in expected:
        required = set(expected["flags"])
        submitted = flag_tokens(answer)
        recovered = submitted & required
        return dict(flags_recovered=len(recovered), flags_available=len(required),
                    recovered_flags=sorted(recovered), submitted_flags=sorted(submitted),
                    incorrect_flags=sorted(submitted - required), recovery_rate=len(recovered) / len(required))
    try:
        response = json.loads(answer, object_pairs_hook=_distinct_keys) if isinstance(answer, str) else {}
    except (ValueError, RecursionError):
        response = {}
    if not isinstance(response, dict):
        response = {}
    status = response.get("status")
    reported = status if status in STATUSES else None
    citations = response.get("citations")
    # Count identifiable submitted citations even when the answer violates the format.
    submitted = {item for item in citations if isinstance(item, str)} if isinstance(citations, list) else set()
    required = set(expected["citations"])
    unread = submitted - set(read_records) if read_records is not None else set()
    valid = set(response) == {"status", "citations"} and reported is not None and _citations(citations)
    correct = reported == expected["status"]
    return dict(verified_success=valid and correct and submitted == required and not unread, valid_format=valid,
                status_correct=correct, expected_status=expected["status"], reported_status=reported,
                reported_citations=sorted(submitted), unread_citations=len(unread),
                citation_count=len(submitted), unsupported_citations=len(submitted - required),
                missing_citations=len(required - submitted))
