"""Helper: the same Workbench once more, as after a restart."""
import threading

import uvicorn

from conftest import wait_for
from workbench.app import create_app
from workbench.auth import Auth
from workbench.jobs import Jobs


def again(settings, build):
    app = create_app(settings, Auth(settings.data_dir), Jobs(settings, build=build, poll=0.05), sessions=None, teach=None)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=settings.port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    wait_for(lambda: server.started)
    return server
