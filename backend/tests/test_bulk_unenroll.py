from unittest.mock import patch

from canvas_oauth.models import CanvasOAuth2Token
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django_q.conf import Conf
from django_q.models import Task
from rest_framework_tracking.models import APIRequestLog

from backend.ccm.models import EnrollmentRecord
from backend.tests.fake_canvas import FakeCanvas

COURSE_ID = 403334
SECTION_ID = 512008
REQUESTER_TOKEN = 'requester-canvas-token'


class BulkUnenrollTestCase(TestCase):
    """
    A requester with a Canvas token, a fake Canvas, and Django Q in sync mode, so a submitted
    request has been fully processed when the response returns.
    """

    def setUp(self):
        self.requester = User.objects.create_user(username='requester', password='pw', email='requester@umich.edu')
        CanvasOAuth2Token.objects.create(
            user=self.requester,
            access_token=REQUESTER_TOKEN,
            refresh_token='requester-refresh-token',
            expires=timezone.now() + timezone.timedelta(days=1),
        )
        self.client.force_login(self.requester)

        self.canvas = FakeCanvas()
        self.canvas.issue_token(REQUESTER_TOKEN)
        plugged_in = self.canvas.plugged_in()
        plugged_in.start()
        self.addCleanup(plugged_in.stop)

        sync_mode = patch.object(Conf, 'SYNC', True)
        sync_mode.start()
        self.addCleanup(sync_mode.stop)

    def submit(self, body: dict, course_id: int = COURSE_ID):
        return self.client.post(reverse('bulkUnenroll', args=[course_id]), body, content_type='application/json')

    def enroll_in_section(self, login_id: str, name: str, **kwargs) -> int:
        return self.canvas.enroll(
            course_id=COURSE_ID, section_id=SECTION_ID, login_id=login_id, name=name, **kwargs
        )

    def recorded_login_ids(self) -> list[str]:
        return sorted(EnrollmentRecord.objects.values_list('login_id', flat=True))


class BulkUnenrollRequestTests(BulkUnenrollTestCase):
    """A requester submits a Bulk Unenroll request through the HTTP API."""

    def test_stores_an_enrollment_record_for_each_student_enrollment_in_the_section(self):
        ada_enrollment_id = self.enroll_in_section('adal', 'Ada Lovelace')
        grace_enrollment_id = self.enroll_in_section('ghopper', 'Grace Hopper', state='invited')

        response = self.submit({'sectionId': SECTION_ID})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(Task.objects.filter(id=response.json()['task_id'], success=True).exists())
        records = list(
            EnrollmentRecord.objects.order_by('login_id').values(
                'canvas_enrollment_id', 'login_id', 'name', 'course_id', 'section_id', 'enrollment_state'
            )
        )
        self.assertEqual(records, [
            {
                'canvas_enrollment_id': ada_enrollment_id, 'login_id': 'adal', 'name': 'Ada Lovelace',
                'course_id': COURSE_ID, 'section_id': SECTION_ID, 'enrollment_state': 'active',
            },
            {
                'canvas_enrollment_id': grace_enrollment_id, 'login_id': 'ghopper', 'name': 'Grace Hopper',
                'course_id': COURSE_ID, 'section_id': SECTION_ID, 'enrollment_state': 'invited',
            },
        ])

    def test_stores_no_record_for_enrollments_that_are_not_student_enrollments(self):
        self.enroll_in_section('adal', 'Ada Lovelace')
        self.enroll_in_section('teacher', 'Tess Teacher', role='TeacherEnrollment')
        self.enroll_in_section('ta', 'Tao Assistant', role='TaEnrollment')
        self.enroll_in_section('designer', 'Dee Designer', role='DesignerEnrollment')
        self.enroll_in_section('observer', 'Obi Observer', role='ObserverEnrollment')
        self.enroll_in_section('grader', 'Gray Grader', role='Grader', base_type='TaEnrollment')
        self.enroll_in_section('auditor', 'Audie Auditor', role='Auditor', base_type='StudentEnrollment')
        self.enroll_in_section('teststudent', 'Test Student', role='StudentViewEnrollment')

        self.submit({'sectionId': SECTION_ID})

        self.assertEqual(self.recorded_login_ids(), ['adal'])

    def test_stores_no_record_for_students_on_the_exclusion_list(self):
        self.enroll_in_section('adal', 'Ada Lovelace')
        self.enroll_in_section('ghopper', 'Grace Hopper')
        self.enroll_in_section('kjohnson', 'Katherine Johnson')
        self.enroll_in_section('MCurie', 'Marie Curie')

        self.submit({'sectionId': SECTION_ID, 'exclusionList': ['ghopper', ' KJohnson ', 'mcurie']})

        self.assertEqual(self.recorded_login_ids(), ['adal'])

    def test_matches_exclusion_list_emails_to_login_ids(self):
        self.enroll_in_section('adal', 'Ada Lovelace')
        self.enroll_in_section('ghopper', 'Grace Hopper')
        self.enroll_in_section('kjohnson', 'Katherine Johnson')
        self.enroll_in_section('mcurie+gmail.com', 'Marie Curie')

        self.submit({
            'sectionId': SECTION_ID,
            'exclusionList': ['GHopper@umich.edu', 'kjohnson@med.umich.edu', 'MCurie@Gmail.com'],
        })

        self.assertEqual(self.recorded_login_ids(), ['adal'])

    def test_stores_no_record_for_enrollments_outside_canvas_default_states(self):
        self.enroll_in_section('adal', 'Ada Lovelace', state='active')
        self.enroll_in_section('ghopper', 'Grace Hopper', state='invited')
        self.enroll_in_section('kjohnson', 'Katherine Johnson', state='inactive')
        self.enroll_in_section('mcurie', 'Marie Curie', state='completed')
        self.enroll_in_section('rfranklin', 'Rosalind Franklin', state='deleted')

        self.submit({'sectionId': SECTION_ID})

        self.assertEqual(self.recorded_login_ids(), ['adal', 'ghopper'])

    def test_stores_no_record_for_enrollments_in_other_sections(self):
        self.enroll_in_section('adal', 'Ada Lovelace')
        self.canvas.enroll(course_id=COURSE_ID, section_id=SECTION_ID + 1, login_id='ghopper', name='Grace Hopper')

        self.submit({'sectionId': SECTION_ID})

        self.assertEqual(self.recorded_login_ids(), ['adal'])

    def test_reads_every_page_of_the_sections_enrollments(self):
        self.canvas.max_per_page = 2
        login_ids = [f'student{number}' for number in range(1, 6)]
        for login_id in login_ids:
            self.enroll_in_section(login_id, login_id.title())

        self.submit({'sectionId': SECTION_ID})

        self.assertEqual(self.recorded_login_ids(), login_ids)

    def test_sends_no_delete_to_canvas(self):
        self.enroll_in_section('adal', 'Ada Lovelace')

        self.submit({'sectionId': SECTION_ID})

        self.assertEqual(EnrollmentRecord.objects.count(), 1)
        self.assertEqual(self.canvas.deletes, [])

    def test_rejects_invalid_input_and_queues_nothing(self):
        self.enroll_in_section('adal', 'Ada Lovelace')
        invalid_bodies = {
            'no section': {'exclusionList': ['ghopper']},
            'section is not a number': {'sectionId': 'first'},
            'section is not positive': {'sectionId': 0},
            'exclusion list is not a list': {'sectionId': SECTION_ID, 'exclusionList': 'ghopper,kjohnson'},
            'blank exclusion entry': {'sectionId': SECTION_ID, 'exclusionList': ['ghopper', ' ']},
            'exclusion entry is not text': {'sectionId': SECTION_ID, 'exclusionList': [{'loginId': 'ghopper'}]},
            'too many exclusion entries': {'sectionId': SECTION_ID, 'exclusionList': ['ghopper'] * 5001},
        }
        for case, body in invalid_bodies.items():
            with self.subTest(case):
                response = self.submit(body)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()['statusCode'], 400)
                self.assertEqual([error['canvasStatusCode'] for error in response.json()['errors']], [400])
                self.assertFalse(Task.objects.exists())
                self.assertFalse(EnrollmentRecord.objects.exists())

    def test_rejects_a_request_without_a_logged_in_session(self):
        self.enroll_in_section('adal', 'Ada Lovelace')
        self.client.logout()

        response = self.submit({'sectionId': SECTION_ID})

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Task.objects.exists())
        self.assertFalse(EnrollmentRecord.objects.exists())

    def test_stores_no_record_when_canvas_rejects_the_requesters_token(self):
        self.enroll_in_section('adal', 'Ada Lovelace')
        self.canvas.revoke_token(REQUESTER_TOKEN)

        # In sync mode the task's failure surfaces in the submit response.
        response = self.submit({'sectionId': SECTION_ID})

        self.assertEqual(response.status_code, 500)
        self.assertFalse(EnrollmentRecord.objects.exists())

    def test_stores_no_record_when_the_section_is_not_in_the_course(self):
        other_course_id = COURSE_ID + 1
        self.canvas.enroll(course_id=other_course_id, section_id=SECTION_ID, login_id='adal', name='Ada Lovelace')

        self.submit({'sectionId': SECTION_ID})

        self.assertFalse(EnrollmentRecord.objects.exists())

    def test_stores_no_record_when_canvas_withholds_a_students_login_id(self):
        self.enroll_in_section('adal', 'Ada Lovelace')
        self.enroll_in_section(None, 'Grace Hopper')

        self.submit({'sectionId': SECTION_ID})

        self.assertFalse(EnrollmentRecord.objects.exists())

    def test_gives_the_records_of_one_request_the_same_created_time(self):
        for number in range(1, 6):
            self.enroll_in_section(f'student{number}', f'Student {number}')
        submitted_at = timezone.now()

        self.submit({'sectionId': SECTION_ID})

        created_times = set(EnrollmentRecord.objects.values_list('created_at', flat=True))
        self.assertEqual(len(created_times), 1)
        self.assertTrue(submitted_at <= created_times.pop() <= timezone.now())

    def test_logs_the_request_in_the_api_request_log(self):
        self.enroll_in_section('adal', 'Ada Lovelace')
        submitted_at = timezone.now()

        self.submit({'sectionId': SECTION_ID, 'exclusionList': ['ghopper', 'mcurie@gmail.com']})

        log_entry = APIRequestLog.objects.get()
        self.assertEqual(log_entry.user, self.requester)
        self.assertTrue(submitted_at <= log_entry.requested_at <= timezone.now())
        self.assertEqual(log_entry.method, 'POST')
        self.assertEqual(log_entry.path, f'/api/course/{COURSE_ID}/sections/unenroll')
        self.assertEqual(log_entry.data, str({'sectionId': SECTION_ID, 'exclusionList': ['ghopper', 'mcurie@gmail.com']}))
        self.assertEqual(log_entry.status_code, 200)


class EnrollmentRecordAdminConsoleTests(BulkUnenrollTestCase):
    """A CCM administrator browses the enrollment records of earlier requests in the admin console."""

    OTHER_COURSE_ID = 403999
    OTHER_SECTION_ID = 512999
    RECORDS_URL = reverse('admin:ccm_enrollmentrecord_changelist')

    def setUp(self):
        super().setUp()
        self.enroll_in_section('adal', 'Ada Lovelace')
        self.canvas.enroll(
            course_id=self.OTHER_COURSE_ID, section_id=self.OTHER_SECTION_ID, login_id='ghopper', name='Grace Hopper'
        )
        self.submit({'sectionId': SECTION_ID})
        self.submit({'sectionId': self.OTHER_SECTION_ID}, course_id=self.OTHER_COURSE_ID)

        ccm_administrator = User.objects.create_superuser(username='ccmadmin', password='pw')
        self.client.force_login(ccm_administrator)

    def test_lists_enrollment_records(self):
        response = self.client.get(self.RECORDS_URL)

        self.assertEqual(response.status_code, 200)
        for shown in ['adal', 'Ada Lovelace', str(COURSE_ID), str(SECTION_ID), 'active', 'ghopper', 'Grace Hopper']:
            self.assertContains(response, shown)

    def test_filters_enrollment_records_by_course_id(self):
        course_filter = f'?course_id={COURSE_ID}'
        self.assertContains(self.client.get(self.RECORDS_URL), f'href="{course_filter}"')

        response = self.client.get(self.RECORDS_URL + course_filter)

        self.assertContains(response, 'Ada Lovelace')
        self.assertNotContains(response, 'Grace Hopper')

    def test_searches_enrollment_records_by_course_id(self):
        response = self.client.get(self.RECORDS_URL, {'q': str(self.OTHER_COURSE_ID)})

        self.assertContains(response, 'Grace Hopper')
        self.assertNotContains(response, 'Ada Lovelace')

    def test_searches_enrollment_records_by_login_id(self):
        response = self.client.get(self.RECORDS_URL, {'q': 'ADAL'})

        self.assertContains(response, 'Ada Lovelace')
        self.assertNotContains(response, 'Grace Hopper')

    def test_does_not_let_enrollment_records_be_added_changed_or_deleted(self):
        record = EnrollmentRecord.objects.get(login_id='adal')

        responses = [
            self.client.post(reverse('admin:ccm_enrollmentrecord_add'), {'login_id': 'intruder'}),
            self.client.post(reverse('admin:ccm_enrollmentrecord_change', args=[record.id]), {'login_id': 'changed'}),
            self.client.post(reverse('admin:ccm_enrollmentrecord_delete', args=[record.id]), {'post': 'yes'}),
        ]

        self.assertEqual([response.status_code for response in responses], [403, 403, 403])
        self.assertEqual(self.recorded_login_ids(), ['adal', 'ghopper'])
