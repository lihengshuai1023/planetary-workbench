"""Offline WebKit regression for body switching, globe navigation and saved Callisto lists."""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from desktop_archive import WorkbenchService, run_window


def main():
    with (tempfile.TemporaryDirectory(prefix="planetary-views-") as tmp,
          patch.dict(os.environ, HOME=tmp, PROJ_NETWORK="OFF"),
          patch("urllib.request.urlopen", side_effect=AssertionError("offline"))):
        service = WorkbenchService(Path(tmp) / "state")
        try:
            service.basemaps.save_preferences(dict(source="2k", opacity=1.0, show_grid=True))
            moon = service.store.create_task(dict(name="月球极区"))
            with patch.object(service.callisto.transfers, "start", side_effect=AssertionError("禁止真实下载")) as start:
                result = run_window(service, {"moon": moon["id"]}, script_name="desktop_planets.js", timeout=45)
                start.assert_not_called()
            assert len(service.store.list_tasks()) == 1
            assert service.store.get_task(moon["id"]) == moon
            tasks = service.callisto.dispatch("GET", ["tasks"])
            assert len(tasks) == 1 and tasks[0]["body_id"] == "Callisto"
            details = service.callisto.detail(tasks[0]["id"])
            assert len(details["manifests"]) == 1 and not details["downloads"]
            assert details["manifests"][0]["file_count"] == 13
            print(result)
        finally:
            service.downloads.close()


if __name__ == "__main__":
    main()
