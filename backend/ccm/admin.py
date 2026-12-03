from django.contrib import admin

from backend.ccm.models import EnrollmentRecord


@admin.register(EnrollmentRecord)
class EnrollmentRecordAdmin(admin.ModelAdmin):
    """Read-only history of Bulk Unenroll's target enrollments, for CCM administrators."""
    list_display = ('id', 'created_at', 'course_id', 'section_id', 'login_id', 'name', 'enrollment_state')
    list_filter = ('course_id',)
    search_fields = ('=course_id', 'login_id')
    ordering = ('-created_at', 'id')

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False
