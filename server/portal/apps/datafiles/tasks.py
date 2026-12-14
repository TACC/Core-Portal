"""Deliver completion notifications for asynchronous Tapis file transfers."""

import logging
import os

from celery import shared_task
from django.contrib.auth import get_user_model

from portal.apps.datafiles.utils import notify
from portal.apps.search.tasks import tapis_indexer

logger = logging.getLogger(__name__)

INITIAL_POLL_INTERVAL_SECONDS = 30
MAX_POLL_INTERVAL_SECONDS = 300


def _retry_countdown(retries):
    return min(INITIAL_POLL_INTERVAL_SECONDS * (2 ** min(retries, 4)), MAX_POLL_INTERVAL_SECONDS)


@shared_task(bind=True, queue="default", max_retries=290)
def monitor_transfer(self, username, source_system, response):
    """Poll a Tapis transfer and notify the user of its outcome.

    If the transfer is still running or a status lookup fails, retry after
    30 seconds and double the delay on each retry up to five minutes.
    The 290 retries span roughly 24 hours of scheduled wait time. If they
    run out before the outcome is known, notify the user that completion
    could not be confirmed. On success, schedule destination indexing.
    """
    # Use a fresh client on each check so long transfers survive token refresh.
    from portal.apps.datafiles.views import get_tapis_client

    try:
        user = get_user_model().objects.get(username=username)
        client = get_tapis_client(user, source_system)
        transfer = client.files.getTransferTask(transferTaskId=response["uuid"])
        status = transfer.status
    except Exception as exc:
        if self.request.retries < self.max_retries:
            raise self.retry(exc=exc, countdown=_retry_countdown(self.request.retries))
        status = "UNKNOWN"

    if status not in ("COMPLETED", "FAILED", "CANCELLED", "UNKNOWN"):
        if self.request.retries < self.max_retries:
            raise self.retry(countdown=_retry_countdown(self.request.retries))
        status = "UNKNOWN"

    destination = os.path.dirname(response["path"]) or "/"
    if status == "COMPLETED":
        for path, recurse in ((destination, False), (response["path"], True)):
            try:
                tapis_indexer.apply_async(
                    kwargs={
                        "access_token": client.access_token.access_token,
                        "systemId": response["systemId"],
                        "filePath": path,
                        "recurse": recurse,
                    },
                    routing_key="indexing",
                )
            except Exception:
                # An indexing outage must not hide a completed transfer.
                logger.exception("Unable to schedule indexing for transfer %s", response["uuid"])

    message = f"File copied to {destination}"
    if status == "UNKNOWN":
        message = "Unable to confirm file copy completion. Check the destination before retrying."
    elif status != "COMPLETED":
        message = f"File copy to {destination} {status.lower()}"

    notify(
        operation="copy",
        username=username,
        status="SUCCESS" if status == "COMPLETED" else "WARNING" if status == "UNKNOWN" else "ERROR",
        message=message,
        extra={"transfer_complete": True, "response": {**response, "pending": False, "status": status}},
    )
