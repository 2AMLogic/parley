from pathlib import Path

import integrations.prolific.client as client_module

CLIENT_SOURCE = Path(client_module.__file__).read_text(encoding="utf-8")


def test_the_client_wraps_no_demographic_or_data_export_endpoint():
    for needle in ("demographic", "export", "download"):
        assert needle not in CLIENT_SOURCE.lower(), needle
