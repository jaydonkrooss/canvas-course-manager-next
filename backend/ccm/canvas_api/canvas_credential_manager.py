import logging
from django.conf import settings
from django.contrib.auth.models import User
from django.test import RequestFactory
from canvas_oauth.oauth import get_oauth_token
from rest_framework.request import Request
from canvas_oauth.exceptions import InvalidOAuthReturnError

from canvasapi import Canvas
from .exceptions import CanvasAccessTokenException 

logger = logging.getLogger(__name__)

class CanvasCredentialManager:

  def __init__(self):
    super().__init__()
    self.canvasURL = f"https://{settings.CANVAS_OAUTH_CANVAS_DOMAIN}"
  
  def get_canvasapi_instance(self, request: Request) -> Canvas:
    try:
      access_token = get_oauth_token(request)
    except InvalidOAuthReturnError as e:
      # This issue occurred during non-prod Canvas sync when the API key was deleted, but the token remained in CCM databases. Expired token will trigger the usecase.
      logger.error(f"InvalidOAuthReturnError for user: {request.user}. Remove invalid refresh_token and prompt for reauthentication.")
      raise CanvasAccessTokenException()
    return Canvas(self.canvasURL, access_token)

  def get_canvasapi_instance_for_user(self, user: User, canvas_callback_url: str) -> Canvas:
    """
    Get a Canvas API instance with a user's own token outside of a request, as a background task needs.
    canvas_callback_url is the OAuth callback URL of the request that queued the task; Canvas requires it
    when the token has to be refreshed.
    """
    request = RequestFactory().get(canvas_callback_url)
    request.user = user
    request.build_absolute_uri = lambda location=None: canvas_callback_url
    return self.get_canvasapi_instance(request)

  # This token only used when getting and creating user in canvas
  def get_canvasapi_admin_instance(self) -> Canvas:
    admin_token = settings.CANVAS_ADMIN_API_TOKEN
    return Canvas(self.canvasURL, admin_token)
  
  