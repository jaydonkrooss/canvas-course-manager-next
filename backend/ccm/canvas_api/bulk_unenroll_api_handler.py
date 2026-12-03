import logging
from datetime import datetime
from http import HTTPStatus

from django.urls import reverse
from django_q.tasks import async_task
from rest_framework import authentication, permissions
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_tracking.mixins import LoggingMixin

from backend.ccm.canvas_api.canvasapi_serializer import BulkUnenrollRequestSerializer
from backend.ccm.canvas_api.exceptions import CanvasErrorHandler

logger = logging.getLogger(__name__)


class BulkUnenrollView(LoggingMixin, APIView):
    """
    Accepts a Bulk Unenroll request for one section of the course and queues the Django Q task that processes it.
    The API request log entry for this endpoint is CCM's record of who submitted the request, when, and with
    which section and exclusion list.
    """
    logging_methods = ['POST']
    authentication_classes = [authentication.SessionAuthentication]
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = BulkUnenrollRequestSerializer  # Ensures Swagger UI recognizes it

    def post(self, request: Request, course_id: int) -> Response:
        canvas_error = CanvasErrorHandler()
        serializer = BulkUnenrollRequestSerializer(data=request.data)
        if not serializer.is_valid():
            canvas_error.handle_serializer_errors(serializer.errors, str(request.data), HTTPStatus.BAD_REQUEST.value)
            error_response = canvas_error.to_dict()
            return Response(error_response, status=error_response.get('statusCode'))

        section_id: int = serializer.validated_data['sectionId']
        timestamp = datetime.now().strftime('%Y/%m/%d-%H:%M:%S-%f')
        task_payload = {
            'course_id': course_id,
            'section_id': section_id,
            'exclusion_list': serializer.validated_data['exclusionList'],
            'requester_id': request.user.id,
            'canvas_callback_url': request.build_absolute_uri(reverse('canvas-oauth-callback')),
        }
        try:
            task_id = async_task(
                'backend.ccm.background_tasks.bulk_unenroll_task.bulk_unenroll',
                task=task_payload,
                task_name=f'c{course_id}-s{section_id}-unenroll-{timestamp}',
            )
        except Exception as e:
            canvas_error.django_q_task_error(e, str(request.data))
            error_response = canvas_error.to_dict()
            return Response(error_response, status=error_response.get('statusCode'))
        logger.info(f'Queued Bulk Unenroll task {task_id} for course {course_id}, section {section_id}')
        return Response({'task_id': task_id}, status=HTTPStatus.OK)
