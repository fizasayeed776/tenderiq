from django.urls import re_path

from .consumers import ProposalConsumer

websocket_urlpatterns = [
    re_path(r"^ws/proposals/(?P<proposal_id>\d+)/$", ProposalConsumer.as_asgi()),
]
