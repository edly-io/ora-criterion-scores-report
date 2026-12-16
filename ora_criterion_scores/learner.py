"""
One learner's ORA results, for the learner score report on the Progress page.

The endpoint that serves them lives in ``tutor-contrib-edl``. It calls
``get_learner_assessments`` after its own access and visibility checks. This plugin adds no URL for it, so its HTTP endpoints stay staff only.

The scores come from the same ``get_columns`` and ``get_cells`` as the staff
table. Only submissions whose ORA workflow is ``done`` are scored, so a learner
never sees a result before ORA itself shows the grade.
"""

from common.djangoapps.student.models import anonymous_id_for_user

from . import data, report

STATE_SCORED = "scored"
STATE_WAITING = "waiting"
STATE_NOT_ATTEMPTED = "not_attempted"
STATE_CANCELLED = "cancelled"

WORKFLOW_DONE = "done"
WORKFLOW_CANCELLED = "cancelled"


def get_learner_submissions(anon_id, course_key):
    """
    Return ``{block_id: {"uuid", "submitted_at"}}`` with the learner's latest live submission per ORA block.

    Reads the ``Submission`` table directly. ``submissions.api.get_submissions``
    is not used because it creates a ``StudentItem`` row when none exists, and a
    read must not write. The default manager leaves out submissions that staff
    deleted.
    """
    from submissions.models import Submission  # pylint: disable=import-outside-toplevel

    rows = Submission.objects.filter(
        student_item__student_id=anon_id,
        student_item__course_id=str(course_key),
        student_item__item_type="openassessment",
    ).values("uuid", "submitted_at", "student_item__item_id")
    latest = {}
    for row in rows:
        block_id = row["student_item__item_id"]
        if block_id not in latest or row["submitted_at"] > latest[block_id]["submitted_at"]:
            latest[block_id] = {"uuid": str(row["uuid"]), "submitted_at": row["submitted_at"]}
    return latest


def get_workflow_status(uuids):
    """Return ``{submission_uuid: (status, status_changed)}`` for the ORA workflows of ``uuids``."""
    from openassessment.workflow.models import AssessmentWorkflow  # pylint: disable=import-outside-toplevel

    uuids = [str(uuid) for uuid in uuids]
    if not uuids:
        return {}
    return {
        submission_uuid: (status, changed)
        for submission_uuid, status, changed in AssessmentWorkflow.objects.filter(
            submission_uuid__in=uuids
        ).values_list("submission_uuid", "status", "status_changed")
    }


def _latest_staff_assessment(submission_uuid):
    """Return the latest staff assessment of the submission as a dict, or ``None``."""
    from openassessment.assessment.api import staff as staff_api  # pylint: disable=import-outside-toplevel

    return staff_api.get_latest_staff_assessment(submission_uuid)


def _read_staff_assessment(submission_uuid, staff_assessments):
    """Return the latest staff assessment, reading it once and keeping it in ``staff_assessments``."""
    if submission_uuid not in staff_assessments:
        staff_assessments[submission_uuid] = _latest_staff_assessment(submission_uuid)
    return staff_assessments[submission_uuid]


def _submission_state(submission, workflow, staff_assessments):
    """
    Return ``(state, scored_at)`` for one submission and its workflow ``(status, status_changed)``.

    * Workflow ``done``: scored. The date is the latest staff assessment's
      ``scored_at``, or when the workflow became ``done``.
    * Workflow ``cancelled`` (staff cancelled the submission): cancelled. The date is when
      the workflow became cancelled.
    * Any other workflow status: waiting.
    * No workflow row (team ORA): scored when a staff assessment exists, else waiting.

    A staff assessment read here is stored in ``staff_assessments`` (by submission uuid).
    """
    if workflow is not None:
        status, changed = workflow
        if status == WORKFLOW_CANCELLED:
            return STATE_CANCELLED, changed
        if status != WORKFLOW_DONE:
            return STATE_WAITING, None
        staff = _read_staff_assessment(submission["uuid"], staff_assessments)
        return STATE_SCORED, (staff or {}).get("scored_at") or changed
    staff = _read_staff_assessment(submission["uuid"], staff_assessments)
    if staff:
        return STATE_SCORED, staff.get("scored_at")
    return STATE_WAITING, None


def get_learner_assessments(course, user, allowed_block_ids, current_threshold=None):
    """
    Return one dict per ORA block of ``course`` that is in ``allowed_block_ids``, in outline order.

    ``course`` is the course block loaded with all its descendants. Each dict is
    ``{"block_id", "state", "submitted_at", "scored_at", "cancelled_at", "criteria"}``, where
    ``state`` is ``scored``, ``waiting``, ``not_attempted`` or ``cancelled`` and each criterion is
    ``{"title", "description", "demonstrated"}``. ``title`` is the same text the
    staff table shows for the criterion (its prompt, or its name when there is
    no prompt) and ``description`` is empty. ``demonstrated`` is
    ``True``, ``False`` or ``None`` (no score, or the submission is not scored).

    Criteria without options (feedback only) are left out, as in the staff table.
    """
    course_key = course.id
    if current_threshold is None:
        current_threshold = data.threshold()
    allowed = {str(block_id) for block_id in allowed_block_ids}

    columns, blocks_by_id = data.get_columns(course_key, course=course)
    block_ids = [block_id for block_id in blocks_by_id if block_id in allowed]
    if not block_ids:
        return []
    columns = [column for column in columns if column["block_id"] in allowed]

    anon_id = anonymous_id_for_user(user, course_key)
    submissions = {
        block_id: submission
        for block_id, submission in get_learner_submissions(anon_id, course_key).items()
        if block_id in allowed
    }
    workflows = get_workflow_status([submission["uuid"] for submission in submissions.values()])

    states = {}
    scored = {}
    staff_assessments = {}
    for block_id, submission in submissions.items():
        state, scored_at = _submission_state(
            submission, workflows.get(submission["uuid"]), staff_assessments,
        )
        states[block_id] = (state, scored_at)
        if state == STATE_SCORED:
            scored[(anon_id, block_id)] = submission

    cells = {user.id: [None] * len(columns)}
    if scored:
        cells, _dates = data.get_cells(
            columns, blocks_by_id, [user], course_key, current_threshold, submissions=scored,
            staff_assessments=staff_assessments, cancelled=set(),
        )
    user_cells = cells[user.id]

    results = []
    for block_id in block_ids:
        criteria = []
        for index, column in enumerate(columns):
            if column["block_id"] != block_id:
                continue
            cell = user_cells[index]
            criteria.append({
                "title": column["criterion"],
                "description": "",
                "demonstrated": None if cell is None else cell["status"] == report.STATUS_DEMONSTRATED,
            })
        submission = submissions.get(block_id)
        state, scored_at = states.get(block_id, (STATE_NOT_ATTEMPTED, None))
        results.append({
            "block_id": block_id,
            "state": state,
            "submitted_at": submission["submitted_at"] if submission and state != STATE_NOT_ATTEMPTED else None,
            "scored_at": scored_at if state != STATE_CANCELLED else None,
            "cancelled_at": scored_at if state == STATE_CANCELLED else None,
            "criteria": criteria,
        })
    return results
