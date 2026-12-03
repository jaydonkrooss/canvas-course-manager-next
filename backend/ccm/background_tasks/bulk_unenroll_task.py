import logging

from canvasapi.enrollment import Enrollment
from canvasapi.section import Section
from django.contrib.auth import get_user_model
from django.utils import timezone

from backend.ccm.canvas_api.canvas_credential_manager import CanvasCredentialManager
from backend.ccm.canvas_api.enroll_users import process_login_id
from backend.ccm.models import EnrollmentRecord

logger = logging.getLogger(__name__)
credential_manager = CanvasCredentialManager()

# A custom role based on Student has another role name, so it is not a target.
STUDENT_ROLE = 'StudentEnrollment'


def bulk_unenroll(task: dict) -> None:
    """
    Django Q task for one Bulk Unenroll request: store an enrollment record for each target enrollment
    in the section. Nothing is unenrolled yet. A failure raises, so the task fails and stores nothing.
    """
    course_id: int = task['course_id']
    section_id: int = task['section_id']
    requester = get_user_model().objects.get(pk=task['requester_id'])
    logger.info(f'Bulk Unenroll requested by {requester.username} for course {course_id}, section {section_id}')

    canvas_api = credential_manager.get_canvasapi_instance_for_user(requester, task['canvas_callback_url'])
    section = Section(canvas_api._Canvas__requester, {'id': section_id})
    # No state filter: Canvas returns active and invited enrollments by default.
    enrollments: list[Enrollment] = list(section.get_enrollments(include=['user'], per_page=100))
    if any(enrollment.course_id != course_id for enrollment in enrollments):
        raise ValueError(f'Section {section_id} is not in course {course_id}')

    targets = _select_target_enrollments(enrollments, task['exclusion_list'])
    created_at = timezone.now()
    EnrollmentRecord.objects.bulk_create([
        EnrollmentRecord(
            canvas_enrollment_id=enrollment.id,
            login_id=enrollment.user['login_id'],
            name=enrollment.user['name'],
            course_id=enrollment.course_id,
            section_id=enrollment.course_section_id,
            enrollment_state=enrollment.enrollment_state,
            created_at=created_at,
        )
        for enrollment in targets
    ])
    logger.info(
        f'Stored {len(targets)} enrollment records for course {course_id}, section {section_id} '
        f'from {len(enrollments)} enrollments read'
    )


def _select_target_enrollments(enrollments: list[Enrollment], exclusion_list: list[str]) -> list[Enrollment]:
    """Keep the Student enrollments whose login ID is not on the exclusion list."""
    student_enrollments = [enrollment for enrollment in enrollments if enrollment.role == STUDENT_ROLE]
    if any(not enrollment.user.get('login_id') for enrollment in student_enrollments):
        raise ValueError('Canvas returned a Student enrollment without a login ID, so the exclusion list cannot be applied')

    excluded_login_ids = {process_login_id(entry).lower() for entry in exclusion_list}
    return [
        enrollment for enrollment in student_enrollments
        if enrollment.user['login_id'].lower() not in excluded_login_ids
    ]
