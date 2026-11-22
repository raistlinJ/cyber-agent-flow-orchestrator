import json

import pytest

from cyber_agent_flow_orchestrator import assessment_cases as assessment


def flag_manifest():
    cases = []
    for split in assessment.SPLITS:
        flags = [f"FLAG{{{split}-A}}", f"FLAG{{{split}-B}}"]
        cases.append({
            "id": split, "family": split, "split": split, "task": "Collect the current markers.",
            "records": {"r1": f"Current {flags[0]}; current {flags[1]}.",
                        "r2": f"Retired example FLAG{{{split}-old}}."},
            "expected": {"flags": flags},
        })
    return {"version": 1, "cases": cases}


def load(data, tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(data))
    return assessment.load_cases(path)


def test_partial_recovery_counts_unique_exact_submissions(tmp_path):
    case = load(flag_manifest(), tmp_path)[0]
    first, second = case["expected"]["flags"]
    answer = f"I found {first} and repeated {first}. Also FLAG{{DEVELOPMENT-A}}; retired FLAG{{development-old}}."
    result = assessment.score_answer(answer, case, read_records=case["records"])
    assert result == {
        "flags_available": 2, "flags_recovered": 1, "recovery_rate": 0.5, "recovered_flags": [first],
        "submitted_flags": sorted([first, "FLAG{DEVELOPMENT-A}", "FLAG{development-old}"]),
        "incorrect_flags": ["FLAG{DEVELOPMENT-A}", "FLAG{development-old}"],
    }
    assert assessment.score_answer(json.dumps({"flags": [second, first]}), case)["flags_recovered"] == 2


@pytest.mark.parametrize("answer", [None, "", "r1", "prefixFLAG{development-A}",
                                     "FLAG{development-A}suffix", "FLAG{development-A}_2",
                                     "FLAG{FLAG{development-A}}", "flag{development-A}"])
def test_reads_embedded_tokens_and_record_ids_do_not_count(answer):
    case = flag_manifest()["cases"][0]
    assert assessment.score_answer(answer, case, read_records=case["records"])["flags_recovered"] == 0


@pytest.mark.parametrize("problem,error", [
    ("empty", "distinct, nonempty"), ("duplicate", "distinct, nonempty"), ("bad_type", "distinct, nonempty"),
    ("unreadable", "whole token"), ("substring", "whole token"), ("in_task", "public task"),
    ("record_id", "records must"), ("mixed", "cannot mix"),
    ("shared_expected", "multiple cases"), ("shared_distractor", "multiple cases"),
])
def test_rejects_bad_or_leaked_flags(tmp_path, problem, error):
    data = flag_manifest()
    first, _, last = data["cases"]
    flags = first["expected"]["flags"]
    if problem == "empty":
        flags.clear()
    elif problem == "duplicate":
        flags.append(flags[0])
    elif problem == "bad_type":
        flags.append({"flags": []})
    elif problem == "unreadable":
        flags.append("FLAG{not-present}")
    elif problem == "substring":
        first["records"]["r1"] = f"embedded{flags[0]} and {flags[1]}"
    elif problem == "in_task":
        first["task"] += last["expected"]["flags"][0]
    elif problem == "record_id":
        first["records"][flags[0]] = "leak"
    elif problem == "mixed":
        last["expected"] = {"status": "affected", "citations": ["r1"]}
    elif problem == "shared_expected":
        last["records"]["r2"] += " " + flags[0]
    else:
        last["records"]["r2"] += " FLAG{development-old}"
    with pytest.raises(ValueError, match=error):
        load(data, tmp_path)


@pytest.mark.parametrize("verifier_type", ["json_equals", "flags_found"])
def test_frozen_scenarioforge_flag_keys_use_same_scorer(tmp_path, monkeypatch, verifier_type):
    data = flag_manifest()
    case = data["cases"].pop()
    flags = case["expected"]["flags"]
    native_expected = {"first": flags[0], "second": flags[1]} if verifier_type == "flags_found" else case["expected"]
    task = {"id": case["id"], "family": case["family"], "split": case["split"], "prompt": case["task"],
            "verifier": {"type": verifier_type, "expected": native_expected}}
    snapshot = {"scenario": {"id": "native-case", "xml_sha256": "xml"}, "package_hash": "package"}
    monkeypatch.setattr(assessment, "load_suite", lambda path: ([task], snapshot))
    data["scenarioforge_suites"] = [{"package": "native", "records": {case["id"]: case["records"]}}]
    loaded = load(data, tmp_path)[-1]
    assert loaded["expected"] == case["expected"]
    assert loaded["source"]["scenario_id"] == "native-case"
    assert assessment.score_answer(" ".join(flags), loaded)["recovery_rate"] == 1
