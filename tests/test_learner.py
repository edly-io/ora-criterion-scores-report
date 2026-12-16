"""
Tests for one learner's ORA results (``ora_criterion_scores.learner``).

The submission and workflow models, the staff and peer assessment APIs and the
modulestore are replaced with small fakes. ``get_cells`` runs for real.
"""

import sys
import uuid as uuid_lib
from datetime import datetime, timedelta, timezone
from types import ModuleType, SimpleNamespace

import pytest

from ora_criterion_scores import learner

BASE = datetime(2026, 10, 20, 10, 0, tzinfo=timezone.utc)
COURSE_KEY = "course-v1:EDL+CMA+2026"
BINARY = [{"label": "Not Demonstrated", "points": 0}, {"label": "Demonstrated", "points": 1}]
HUNDRED = [{"label": "Low", "points": 74}, {"label": "Pass", "points": 75}, {"label": "Max", "points": 100}]
LEARNER = SimpleNamespace(id=7, username="learner")
OTHER = SimpleNamespace(id=8, username="other")


def _criterion(name, options, order=0, label=None, prompt=""):
    criterion = {"name": name, "order_num": order, "options": options, "prompt": prompt}
    if label is not None:
        criterion["label"] = label
    return criterion


def _ora(location, name, criteria, steps=("staff-assessment",)):
    return SimpleNamespace(
        category="openassessment", location=location, display_name=name,
        rubric_criteria=criteria, assessment_steps=list(steps), get_children=lambda: [],
    )


def _course(*children):
    return SimpleNamespace(
        id=COURSE_KEY, category="course", location="course", display_name="Course",
        get_children=lambda: list(children),
    )


def _uuid(n):
    return uuid_lib.UUID(int=n)


def _sub(n, block_id, minutes=0, student="anon-7", course=COURSE_KEY):
    return {
        "uuid": _uuid(n), "submitted_at": BASE + timedelta(minutes=minutes),
        "student_item__item_id": block_id, "student_item__student_id": student,
        "student_item__course_id": course, "student_item__item_type": "openassessment",
    }


def _staff(points_by_criterion, minutes=60):
    return {
        "scored_at": BASE + timedelta(minutes=minutes),
        "parts": [
            {"criterion": {"name": name}, "option": {"label": str(points), "points": points}}
            for name, points in points_by_criterion.items()
        ],
    }


@pytest.fixture
def fakes(monkeypatch):
    """Install fake models and APIs. Tests fill ``fakes.subs``, ``fakes.workflows`` and ``fakes.staff``."""
    state = SimpleNamespace(subs=[], workflows={}, staff={}, peer={}, filters=[])

    class _Subs:
        def __init__(self, rows):
            self.rows = rows

        def values(self, *fields):
            return [{field: row[field] for field in fields} for row in self.rows]

    def sub_filter(**kwargs):
        state.filters.append(kwargs)
        return _Subs([row for row in state.subs if all(row[k] == v for k, v in kwargs.items())])

    class _Workflows(list):
        def values_list(self, *fields):
            return [tuple(row[f] for f in fields) for row in self]

    def wf_filter(submission_uuid__in):
        return _Workflows(
            {"submission_uuid": key, "status": status, "status_changed": changed}
            for key, (status, changed) in state.workflows.items() if key in submission_uuid__in
        )

    sub_models = ModuleType("submissions.models")
    sub_models.Submission = SimpleNamespace(objects=SimpleNamespace(filter=sub_filter))
    wf_models = ModuleType("openassessment.workflow.models")
    wf_models.AssessmentWorkflow = SimpleNamespace(objects=SimpleNamespace(filter=wf_filter))
    monkeypatch.setitem(sys.modules, "submissions.models", sub_models)
    monkeypatch.setitem(sys.modules, "openassessment.workflow.models", wf_models)
    monkeypatch.setattr(
        "openassessment.assessment.api.staff.get_latest_staff_assessment",
        lambda submission_uuid: state.staff.get(submission_uuid),
    )
    monkeypatch.setattr(
        "openassessment.assessment.api.peer.get_assessment_scores_with_grading_strategy",
        lambda submission_uuid, requirements: state.peer.get(submission_uuid, {}),
    )

    def no_course_wide_call(*args, **kwargs):
        raise AssertionError("the course-wide submissions call must not be used")

    monkeypatch.setattr("submissions.api.get_all_course_submission_information", no_course_wide_call)

    def no_modulestore():
        raise AssertionError("the passed course must be used")

    monkeypatch.setattr("xmodule.modulestore.django.modulestore", no_modulestore)
    return state


def _done(n, minutes=90):
    return {str(_uuid(n)): ("done", BASE + timedelta(minutes=minutes))}


def _by_block(results):
    return {result["block_id"]: result for result in results}


def test_not_submitted_lists_criteria_with_the_staff_table_text(fakes):
    block = _ora("b1", "Listen", [
        _criterion("para", BINARY, order=1, label="Paraphrasing", prompt="Paraphrases concerns"),
        _criterion("notes", [], order=2),  # feedback only, left out
        _criterion("ask", BINARY, order=0),
    ])

    results = learner.get_learner_assessments(_course(block), LEARNER, {"b1"})

    assert results == [{
        "block_id": "b1", "state": "not_attempted", "submitted_at": None, "scored_at": None, "cancelled_at": None,
        "criteria": [
            {"title": "ask", "description": "", "demonstrated": None},
            {"title": "Paraphrases concerns", "description": "", "demonstrated": None},
        ],
    }]


def test_reads_only_this_learners_submissions(fakes):
    block = _ora("b1", "Listen", [_criterion("c1", BINARY)])
    fakes.subs = [_sub(1, "b1", student="anon-8"), _sub(2, "b1", course="course-v1:Other+X+1")]

    results = learner.get_learner_assessments(_course(block), LEARNER, {"b1"})

    assert results[0]["state"] == "not_attempted"
    assert fakes.filters == [{
        "student_item__student_id": "anon-7",
        "student_item__course_id": COURSE_KEY,
        "student_item__item_type": "openassessment",
    }]


def test_submitted_and_waiting_has_no_scores_even_with_peer_scores(fakes):
    block = _ora("b1", "Listen", [_criterion("c1", BINARY)], steps=("peer-assessment",))
    fakes.subs = [_sub(1, "b1", minutes=5)]
    fakes.workflows = {str(_uuid(1)): ("peer", BASE)}
    fakes.peer = {str(_uuid(1)): {"c1": 1}}

    result = learner.get_learner_assessments(_course(block), LEARNER, {"b1"})[0]

    assert result["state"] == "waiting"
    assert result["submitted_at"] == BASE + timedelta(minutes=5)
    assert result["scored_at"] is None
    assert result["criteria"] == [{"title": "c1", "description": "", "demonstrated": None}]


def test_done_with_staff_score_uses_threshold_at_75_and_74(fakes):
    block = _ora("b1", "Listen", [_criterion("pass", HUNDRED), _criterion("low", HUNDRED, order=1)])
    fakes.subs = [_sub(1, "b1")]
    fakes.workflows = _done(1)
    fakes.staff = {str(_uuid(1)): _staff({"pass": 75, "low": 74}, minutes=60)}

    result = learner.get_learner_assessments(_course(block), LEARNER, {"b1"}, current_threshold=75)[0]

    assert result["state"] == "scored"
    assert result["scored_at"] == BASE + timedelta(minutes=60)
    assert [c["demonstrated"] for c in result["criteria"]] == [True, False]


def test_done_by_peer_uses_workflow_date(fakes):
    block = _ora("b1", "Listen", [_criterion("c1", BINARY)], steps=("peer-assessment",))
    fakes.subs = [_sub(1, "b1")]
    fakes.workflows = _done(1, minutes=120)
    fakes.peer = {str(_uuid(1)): {"c1": 1}}

    result = learner.get_learner_assessments(_course(block), LEARNER, {"b1"})[0]

    assert result["state"] == "scored"
    assert result["scored_at"] == BASE + timedelta(minutes=120)
    assert result["criteria"][0]["demonstrated"] is True


def test_cancelled_submission_is_cancelled(fakes):
    block = _ora("b1", "Listen", [_criterion("c1", BINARY)])
    fakes.subs = [_sub(1, "b1")]
    fakes.workflows = {str(_uuid(1)): ("cancelled", BASE)}
    fakes.staff = {str(_uuid(1)): _staff({"c1": 0})}

    result = learner.get_learner_assessments(_course(block), LEARNER, {"b1"})[0]

    assert result["state"] == learner.STATE_CANCELLED == "cancelled"
    assert result["submitted_at"] == fakes.subs[0]["submitted_at"]
    assert result["scored_at"] is None
    assert result["cancelled_at"] == BASE
    assert result["criteria"][0]["title"]
    assert result["criteria"][0]["demonstrated"] is None


def test_submission_state_for_cancelled_workflow():
    submission = {"uuid": str(_uuid(1)), "submitted_at": BASE}

    # pylint: disable-next=protected-access
    assert learner._submission_state(submission, ("cancelled", BASE), {}) == ("cancelled", BASE)


def test_staff_assessment_is_read_once_per_submission(fakes):
    class CountingDict(dict):
        reads = 0

        def get(self, key, default=None):
            type(self).reads += 1
            return super().get(key, default)

    block = _ora("b1", "Listen", [_criterion("c1", BINARY)])
    fakes.subs = [_sub(1, "b1")]
    fakes.workflows = {str(_uuid(1)): ("done", BASE + timedelta(minutes=120))}
    fakes.staff = CountingDict({str(_uuid(1)): _staff({"c1": 1})})

    result = learner.get_learner_assessments(_course(block), LEARNER, {"b1"})[0]

    assert result["state"] == "scored"
    assert result["criteria"][0]["demonstrated"] is True
    assert CountingDict.reads == 1


def test_latest_of_two_submissions_is_used(fakes):
    block = _ora("b1", "Listen", [_criterion("c1", BINARY)])
    fakes.subs = [_sub(1, "b1", minutes=0), _sub(2, "b1", minutes=30)]
    fakes.workflows = {**_done(1), str(_uuid(2)): ("waiting", BASE)}
    fakes.staff = {str(_uuid(1)): _staff({"c1": 1})}

    result = learner.get_learner_assessments(_course(block), LEARNER, {"b1"})[0]

    assert result["state"] == "waiting"
    assert result["submitted_at"] == BASE + timedelta(minutes=30)
    assert result["criteria"][0]["demonstrated"] is None


def test_team_submission_without_workflow(fakes):
    scored = _ora("b1", "Team A", [_criterion("c1", BINARY)])
    waiting = _ora("b2", "Team B", [_criterion("c1", BINARY)])
    fakes.subs = [_sub(1, "b1"), _sub(2, "b2")]
    fakes.staff = {str(_uuid(1)): _staff({"c1": 1}, minutes=10)}

    results = _by_block(learner.get_learner_assessments(_course(scored, waiting), LEARNER, {"b1", "b2"}))

    assert results["b1"]["state"] == "scored"
    assert results["b1"]["scored_at"] == BASE + timedelta(minutes=10)
    assert results["b1"]["criteria"][0]["demonstrated"] is True
    assert results["b2"]["state"] == "waiting"


def test_blocks_outside_allowed_ids_are_left_out(fakes):
    shown = _ora("b1", "Shown", [_criterion("c1", BINARY)])
    hidden = _ora("b2", "Hidden", [_criterion("c1", BINARY)])
    fakes.subs = [_sub(1, "b2")]
    fakes.workflows = _done(1)
    fakes.staff = {str(_uuid(1)): _staff({"c1": 1})}

    results = learner.get_learner_assessments(_course(shown, hidden), LEARNER, {"b1"})

    assert [r["block_id"] for r in results] == ["b1"]
    assert results[0]["state"] == "not_attempted"


def test_no_allowed_blocks_returns_nothing(fakes):
    block = _ora("b1", "Listen", [_criterion("c1", BINARY)])

    assert not learner.get_learner_assessments(_course(block), LEARNER, set())
    assert not fakes.filters


def test_get_workflow_status_with_no_uuids_makes_no_query(monkeypatch):
    def fail(**kwargs):
        raise AssertionError("no query expected")

    wf_models = ModuleType("openassessment.workflow.models")
    wf_models.AssessmentWorkflow = SimpleNamespace(objects=SimpleNamespace(filter=fail))
    monkeypatch.setitem(sys.modules, "openassessment.workflow.models", wf_models)

    assert not learner.get_workflow_status([])
