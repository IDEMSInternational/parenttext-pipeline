import csv
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import requests

from parenttext import rapidpro_api_tools as tools

HOST = "https://rapidpro.example.org"


def make_run(i, flow_uuid="flow-1", values=None):
    return {
        "uuid": f"run-{i}",
        "flow": {"uuid": flow_uuid, "name": f"Flow {flow_uuid}"},
        "contact": {"uuid": "contact-1", "name": "Private Name", "urn": "tel:+27000000000"},
        "start": None,
        "responded": True,
        "values": values if values is not None else {
            "choice": {"name": "Choice", "value": 'a, "quoted"\nvalue é', "category": "A",
                       "node": "node-1", "time": "2026-01-01T00:00:00Z"},
        },
        "created_on": "2026-01-01T00:00:00Z",
        "modified_on": "2026-01-02T00:00:00Z",
        "exited_on": None,
        "exit_type": None,
    }


class FakeResponse:
    def __init__(self, status_code, data=None, headers=None):
        self.status_code = status_code
        self.data = data
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self.data


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.urls = []

    def get(self, url, timeout):
        self.urls.append(url)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


@patch.object(tools.time, "sleep", lambda seconds: None)
class TestExportFlowRuns(TestCase):

    def setUp(self):
        self.output_dir = Path(tempfile.mkdtemp()) / "export"
        self.private_flows = {"flow-private": "survey - question - name"}
        self.pages = [
            {"results": [make_run(0), make_run(1)], "next": f"{HOST}/page-2"},
            {"results": [make_run(2), make_run(3, "flow-private",
                         {"variable": {"name": "Variable", "value": "Private Answer"}})],
             "next": None},
        ]

    def export(self, responses):
        return tools.export_flow_runs(
            FakeSession(responses), HOST, self.output_dir, None, self.private_flows
        )

    def test_must_retry_and_resume_without_duplicates(self):
        with self.assertRaises(requests.HTTPError):
            self.export([
                FakeResponse(429, headers={"Retry-After": "5"}),
                FakeResponse(502),
                FakeResponse(200, self.pages[0]),
                FakeResponse(403),
            ])
        # Simulate a crash part way through writing a row.
        with open(self.output_dir / "flow_runs.csv", "a", encoding="utf-8") as f:
            f.write("half a row")

        progress = self.export([requests.ConnectionError(), FakeResponse(200, self.pages[1])])

        runs = read_csv(self.output_dir / "flow_runs.csv")
        self.assertEqual([r["run_uuid"] for r in runs], ["run-0", "run-1", "run-2", "run-3"])
        self.assertIsNone(progress["next"])
        self.assertEqual(progress["runs"], 4)

    def test_must_keep_result_values_intact(self):
        self.export([FakeResponse(200, self.pages[0]), FakeResponse(200, self.pages[1])])
        results = read_csv(self.output_dir / "flow_run_results.csv")
        self.assertEqual(len(results), 3)
        self.assertEqual(results[0]["value"], 'a, "quoted"\nvalue é')

    def test_must_not_write_contact_details_or_private_results(self):
        self.export([FakeResponse(200, self.pages[0]), FakeResponse(200, self.pages[1])])
        written = "".join(p.read_text(encoding="utf-8") for p in self.output_dir.iterdir())
        for private in ("Private Name", "+27000000000", "Private Answer"):
            self.assertNotIn(private, written)
        self.assertIn("run-3", written)

    def test_must_refuse_to_overwrite_a_finished_export(self):
        self.export([FakeResponse(200, self.pages[0]), FakeResponse(200, self.pages[1])])
        with self.assertRaises(tools.FlowRunExportError):
            self.export([])

    def test_must_give_up_after_repeated_failures(self):
        with self.assertRaises(tools.FlowRunExportError):
            self.export([FakeResponse(503)] * tools.MAX_FETCH_ATTEMPTS)


class TestFindPrivateFlows(TestCase):

    def test_must_find_flows_saving_results_to_denylisted_fields(self):
        def flow(uuid, key, value):
            action = {"type": "set_contact_field", "field": {"key": key}, "value": value}
            return {"uuid": uuid, "name": f"flow {uuid}", "nodes": [{"actions": [action]}, {"exits": []}]}

        session = FakeSession([
            FakeResponse(200, {"results": [{"uuid": u} for u in "abc"], "next": None}),
            FakeResponse(200, {"flows": [
                flow("a", "child_name", "@results.variable"),
                flow("b", "child_name", ""),
                flow("c", "goal", "@results.variable"),
            ]}),
        ])
        private = tools.find_private_flows(session, HOST, {"child_name"})
        self.assertEqual(private, {"a": "flow a"})

    def test_must_skip_lookup_without_denylist(self):
        self.assertEqual(tools.find_private_flows(FakeSession([]), HOST, set()), {})
