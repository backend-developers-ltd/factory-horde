from facilitator.celery import app

from . import sync


@app.task
def sync_chain() -> None:
    sync.sync_chain()
