"""Record requests at an isolated Radio service for the matched A0 tests.

Set A0_RADIO_CAPTURE_FILE for both the Radio process and pytest. Start Radio
with ``python <UI>/tests/e2e/a0_radio_capture.py <Radio checkout> --port 8010``
and use the same matched service URLs and engine token for UI and CLI.
Run ``python -m pytest tests/e2e/test_a0_t1_sources.py
tests/e2e/test_a0_radio40_mode1.py tests/e2e/test_a0_legacy_geo.py`` from UI. Set A0_EXPORT_CASE_DIR to a
fresh output directory to keep the exports and receipts together.
"""

import argparse
import gzip
import importlib
import json
import os
import sys
from pathlib import Path
from threading import Lock
from time import sleep

import pytest
from flask import request


def install_capture(app, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(exist_ok=False)
    lock = Lock()

    @app.after_request
    def record_accepted_job(response):
        routes = ("/jobs/coverage", "/jobs/rf-log", "/jobs/multibeam-cinr", "/jobs/footprint")
        if request.method == "POST" and request.path in routes and response.status_code == 202:
            job = {"route": request.path, "job_id": response.get_json()["id"], "request": request.get_json()}
            with lock, path.open("ab") as stream:
                stream.write((json.dumps(job, separators=(",", ":")) + "\n").encode("utf-8"))
        return response


class RadioCapture:
    def __init__(self, path):
        self.path = path

    def mark(self):
        return self.path.stat().st_size

    def jobs_since(self, offset, route):
        with self.path.open("rb") as stream:
            stream.seek(offset)
            # Other Radio jobs can still be writing on a live viewer. Keep only
            # complete capture records from the selected route.
            jobs = [json.loads(line) for line in stream if line.endswith(b"\n")]
        return [job for job in jobs if job["route"] == route]


@pytest.fixture
def radio_capture():
    path = os.environ.get("A0_RADIO_CAPTURE_FILE")
    assert path and Path(path).is_file(), "Start the matched Radio service with tests/e2e/a0_radio_capture.py"
    return RadioCapture(Path(path))


def artifact_dir(tmp_path, family, case):
    output = Path(os.environ.get("A0_EXPORT_CASE_DIR") or tmp_path) / family / case
    output.mkdir(parents=True, exist_ok=False)
    return output


def write_receipt(output, **receipt):
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("radio_checkout", type=Path)
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--gzip-results", action="store_true", help="Use gzip for larger job results on the test listener")
    args = parser.parse_args()
    checkout = args.radio_checkout.resolve()
    if not (checkout / "app.py").is_file():
        parser.error(f"Radio app.py is missing in {checkout}")
    capture_file = os.environ.get("A0_RADIO_CAPTURE_FILE")
    if not capture_file or not Path(capture_file).is_absolute():
        parser.error("Set A0_RADIO_CAPTURE_FILE to an absolute path for a fresh capture file")
    os.chdir(checkout)
    sys.path.insert(0, str(checkout))
    # Keep the Shared copy selected by the matched service runner's PYTHONPATH.
    importlib.import_module("astra_shared")
    radio = importlib.import_module("app")
    install_capture(radio.APP, Path(capture_file))
    if args.gzip_results:
        @radio.APP.after_request
        def compress_job_result(response):
            if (request.path.startswith("/jobs/") and request.path.endswith("/result")
                    and (response.content_length or 0) > 16_384 and request.accept_encodings.quality("gzip")):
                payload = gzip.compress(response.get_data(), compresslevel=6)

                def chunks():
                    for start in range(0, len(payload), 16_384):
                        yield payload[start:start + 16_384]
                        if os.name == "nt":
                            sleep(0.003)

                response.response = chunks()
                response.content_length = len(payload)
                response.headers["Content-Encoding"] = "gzip"
                response.vary.add("Accept-Encoding")
            return response
    radio.APP.run(host="127.0.0.1", port=args.port, use_reloader=False)


if __name__ == "__main__":
    main()
