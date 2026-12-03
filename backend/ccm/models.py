from django.db import models
from django.utils import timezone


class EnrollmentRecord(models.Model):
    """
    Bulk Unenroll's snapshot of one target enrollment, taken before any unenroll attempt.
    A record on its own does not mean the student was unenrolled; see DeletionOutcome.
    """
    canvas_enrollment_id = models.BigIntegerField()
    login_id = models.CharField(max_length=255)
    name = models.CharField(max_length=255)
    course_id = models.BigIntegerField(db_index=True)
    section_id = models.BigIntegerField()
    enrollment_state = models.CharField(max_length=50)
    # Shared by every record of one request, so records can be paired with the
    # request's entry in the API request log.
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    def __str__(self) -> str:
        return f'{self.login_id} (course {self.course_id}, section {self.section_id})'


class DeletionOutcome(models.Model):
    """The result of the unenroll attempt for one enrollment record."""
    enrollment_record = models.OneToOneField(
        EnrollmentRecord, on_delete=models.CASCADE, related_name='deletion_outcome'
    )
    succeeded = models.BooleanField()
    failure_reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f'{"Succeeded" if self.succeeded else "Failed"}: {self.enrollment_record}'
