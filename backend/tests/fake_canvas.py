"""
An in-memory Canvas for tests.

It plugs in behind CanvasCredentialManager: the credential manager and its token
lookup run for real, and the canvasapi client they build talks HTTP to this fake
instead of to Canvas. Tests set Canvas up through this class and read back what
Canvas received; they never reach into CCM's Canvas-calling code.
"""
import json
import re
from dataclasses import dataclass
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from canvasapi import Canvas
from requests import Response
from requests.adapters import BaseAdapter

API_PREFIX = '/api/v1'
# Canvas returns only these enrollment states unless the caller asks for others.
DEFAULT_ENROLLMENT_STATES = ('active', 'invited')


@dataclass(frozen=True)
class ReceivedDelete:
    course_id: int
    enrollment_id: int
    task: str | None


class FakeCanvas:

    def __init__(self):
        self.max_per_page = 100
        self.deletes: list[ReceivedDelete] = []
        self._tokens: set[str] = set()
        self._enrollments: list[dict] = []

    # Arranging Canvas

    def issue_token(self, access_token: str) -> None:
        self._tokens.add(access_token)

    def revoke_token(self, access_token: str) -> None:
        self._tokens.discard(access_token)

    def enroll(
        self, *, course_id: int, section_id: int, login_id: str | None, name: str,
        role: str = 'StudentEnrollment', base_type: str | None = None, state: str = 'active'
    ) -> int:
        """
        Add an enrollment and return its Canvas enrollment ID. A custom role is given by
        its name as role and the built-in type it is based on as base_type.
        """
        enrollment_id = 9000 + len(self._enrollments)
        user = {'id': 5000 + len(self._enrollments), 'name': name}
        if login_id is not None:
            user['login_id'] = login_id
        self._enrollments.append({
            'id': enrollment_id,
            'course_id': course_id,
            'course_section_id': section_id,
            'user_id': user['id'],
            'type': base_type or role,
            'role': role,
            'enrollment_state': state,
            'user': user,
        })
        return enrollment_id

    def plugged_in(self):
        """Make the credential manager build clients that talk to this fake."""
        return patch('backend.ccm.canvas_api.canvas_credential_manager.Canvas', new=self._client)

    # Serving the Canvas REST API

    def _client(self, base_url: str, access_token: str) -> Canvas:
        client = Canvas(base_url, access_token)
        client._Canvas__requester._session.mount(base_url, _FakeCanvasTransport(self))
        return client

    def _handle(self, method: str, url: str, headers, body) -> tuple[int, object, dict]:
        token = headers.get('Authorization', '').removeprefix('Bearer ')
        if token not in self._tokens:
            return (
                401, {'errors': [{'message': 'Invalid access token.'}]},
                {'WWW-Authenticate': 'Bearer realm="canvas-lms"'}
            )

        parts = urlsplit(url)
        path = parts.path.removeprefix(API_PREFIX)
        params = parse_qs(parts.query)

        if method == 'GET' and (match := re.fullmatch(r'/sections/(\d+)/enrollments', path)):
            return self._list_section_enrollments(int(match[1]), parts, params)
        if method == 'DELETE' and (match := re.fullmatch(r'/courses/(\d+)/enrollments/(\d+)', path)):
            params.update(parse_qs(body or ''))
            return self._delete_enrollment(int(match[1]), int(match[2]), params)
        return 404, {'errors': [{'message': 'The specified resource does not exist.'}]}, {}

    def _list_section_enrollments(self, section_id: int, url_parts, params: dict):
        states = params.get('state[]', DEFAULT_ENROLLMENT_STATES)
        matching = [
            enrollment for enrollment in self._enrollments
            if enrollment['course_section_id'] == section_id and enrollment['enrollment_state'] in states
        ]
        if 'user' not in params.get('include[]', []):
            matching = [{k: v for k, v in enrollment.items() if k != 'user'} for enrollment in matching]

        per_page = min(int(params.get('per_page', ['10'])[0]), self.max_per_page)
        page = int(params.get('page', ['1'])[0])
        start = (page - 1) * per_page
        headers = {}
        if start + per_page < len(matching):
            next_query = urlencode({**params, 'page': [str(page + 1)]}, doseq=True)
            next_url = f'{url_parts.scheme}://{url_parts.netloc}{url_parts.path}?{next_query}'
            headers['Link'] = f'<{next_url}>; rel="next"'
        return 200, matching[start:start + per_page], headers

    def _delete_enrollment(self, course_id: int, enrollment_id: int, params: dict):
        self.deletes.append(ReceivedDelete(course_id, enrollment_id, params.get('task', [None])[0]))
        for enrollment in self._enrollments:
            if enrollment['id'] == enrollment_id and enrollment['course_id'] == course_id:
                enrollment['enrollment_state'] = 'deleted'
                return 200, {k: v for k, v in enrollment.items() if k != 'user'}, {}
        return 404, {'errors': [{'message': 'The specified resource does not exist.'}]}, {}


class _FakeCanvasTransport(BaseAdapter):
    """Answers the canvasapi client's HTTP requests from a FakeCanvas."""

    def __init__(self, canvas: FakeCanvas):
        super().__init__()
        self.canvas = canvas

    def send(self, request, **kwargs) -> Response:
        status, payload, headers = self.canvas._handle(request.method, request.url, request.headers, request.body)
        response = Response()
        response.status_code = status
        response.headers.update({'Content-Type': 'application/json', **headers})
        response._content = json.dumps(payload).encode()
        response.url = request.url
        response.request = request
        return response

    def close(self):
        pass
