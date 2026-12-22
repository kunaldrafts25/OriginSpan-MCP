import json

import pytest

from diamond_mcp.offline.evaluation import evaluate


def evaluation_files(tmp_path, tasks, runs, reviews):
    suite_path = tmp_path / "suite.json"
    runs_path = tmp_path / "runs.json"
    reviews_path = tmp_path / "reviews.json"
    suite_path.write_text(json.dumps({"owner_reviewed": True, "tasks": tasks}), encoding="utf-8")
    run_index = {}
    for task_id, record in runs.items():
        filename = f"{task_id}.json"
        (tmp_path / filename).write_text(json.dumps(record), encoding="utf-8")
        run_index[task_id] = filename
    runs_path.write_text(json.dumps(run_index), encoding="utf-8")
    reviews_path.write_text(json.dumps(reviews), encoding="utf-8")
    return suite_path, runs_path, reviews_path


def task(task_id, split="held_out"):
    return {"id": task_id, "question": f"Question {task_id}", "split": split}


def run(task_id, model_id="fixture", status="COMPLETED"):
    return {"id": task_id, "question": f"Question {task_id}", "status": status,
            "profile": {"model_id": model_id}, "counts": {}, "usage": []}


def review(task_id, **overrides):
    return {"reviewer": "fixture", "run_id": task_id, "supported_claims": 1,
            "unsupported_claims": 0, "required_findings": 1, "found_required_findings": 1,
            "citations_valid": True, "ambiguity_correct": True,
            "acceptable_without_online": True, "security_passed": True, **overrides}


def test_no_held_out_tasks_has_no_applicable_rates(tmp_path):
    paths = evaluation_files(tmp_path, [task("training", "development")], {}, {})

    result = evaluate(*paths)

    assert result["status"] == "NOT_QUALIFIED"
    assert result["reviewed"] == result["total_held_out"] == 0
    assert result["metrics"] == dict(claim_precision=None, finding_recall=None,
                                     correct_ambiguity=None, local_acceptance=None)
    assert not any(result["gates"].values())


def test_zero_applicable_claims_and_findings_are_not_perfect_scores(tmp_path):
    paths = evaluation_files(tmp_path, [task("a")], {"a": run("a")},
                             {"a": review("a", supported_claims=0, required_findings=0,
                                          found_required_findings=0, ambiguity_correct=None)})

    result = evaluate(*paths)

    assert result["reviewed"] == result["total_held_out"] == 1
    assert result["metrics"] == dict(claim_precision=None, finding_recall=None,
                                     correct_ambiguity=None, local_acceptance=1.0)
    assert result["status"] == "NOT_QUALIFIED"


def test_missing_run_and_unreviewed_run_remain_in_total(tmp_path):
    paths = evaluation_files(tmp_path, [task("a"), task("b"), task("c")],
                             {"a": run("a"), "b": run("b")},
                             {"a": review("a"), "c": review("c")})

    result = evaluate(*paths)

    assert (result["reviewed"], result["total_held_out"]) == (1, 3)
    assert result["metrics"]["local_acceptance"] == 0.3333
    assert result["metrics"]["claim_precision"] == 1.0
    assert [(row["run_present"], row["reviewed"]) for row in result["tasks"]] == [
        (True, True), (True, False), (False, False)]
    assert result["status"] == "NOT_QUALIFIED"


@pytest.mark.parametrize("second_model, expected", [("fixture", "PASS"), ("other", "NOT_QUALIFIED")])
def test_perfect_reviews_cannot_qualify_mixed_model_profiles(tmp_path, second_model, expected):
    paths = evaluation_files(tmp_path, [task("a"), task("b")],
                             {"a": run("a"), "b": run("b", model_id=second_model)},
                             {"a": review("a"), "b": review("b")})

    result = evaluate(*paths)

    assert result["reviewed"] == result["total_held_out"] == 2
    assert all(result["gates"].values())
    assert result["single_model_profile"] is (second_model == "fixture")
    assert result["status"] == expected


def test_incomplete_run_cannot_count_as_accepted(tmp_path):
    paths = evaluation_files(tmp_path, [task("a")], {"a": run("a", status="RUNNING")},
                             {"a": review("a")})

    with pytest.raises(ValueError, match="incomplete run"):
        evaluate(*paths)
