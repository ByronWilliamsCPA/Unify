"""Tests for the docling-serve client, against a scripted server."""

from __future__ import annotations

import traceback
from email import policy
from email.parser import BytesParser

import httpx
import pytest

from foundry_unify.adapters import docling_client
from foundry_unify.adapters.docling_client import (
    DoclingClientConfig,
    DoclingServeClient,
    open_docling_client,
)
from foundry_unify.core.config import Settings
from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import APIError, ConversionTaskError
from foundry_unify.routing.conversion import ConversionOptions
from tests.support.fixtures import load_json

SUBMITTED = load_json("docling/real_async_submit.json")
POLLED = load_json("docling/real_async_poll_success.json")
RESULT = load_json("docling/real_async_result.json")
TASK_ID = SUBMITTED["task_id"]


class Clock:
    """Time that only moves when someone waits."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class Chunks(httpx.SyncByteStream):
    """A response body delivered in pieces, each taking some time."""

    def __init__(self, chunks, clock, seconds_each):
        self.chunks = chunks
        self.clock = clock
        self.seconds_each = seconds_each

    def __iter__(self):
        for chunk in self.chunks:
            self.clock.now += self.seconds_each
            yield chunk


class Counted(httpx.SyncByteStream):
    """A response body in pieces of 100 bytes, counting those taken."""

    def __init__(self, length):
        self.length = length
        self.taken = 0

    def __iter__(self):
        for _ in range(self.length // 100):
            self.taken += 100
            yield b" " * 100


def reply(status=200, body=None, **kwargs):
    if body is not None:
        kwargs["json"] = body
    return lambda: httpx.Response(status, **kwargs)


def task(status="success", **fields):
    return reply(body={**POLLED, "task_status": status, **fields})


class FakeServer:
    """Answers each route from a script; the last step of a script repeats."""

    def __init__(self):
        self.scripts = {
            "submit": [reply(body=SUBMITTED)],
            "poll": [reply(body=POLLED)],
            "result": [reply(body=RESULT)],
            "ready": [reply(body={"status": "ok"})],
            "health": [reply(body={"status": "ok"})],
        }
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        steps = self.scripts[route_of(request)]
        step = steps.pop(0) if len(steps) > 1 else steps[0]
        if isinstance(step, type):
            msg = "scripted failure"
            raise step(msg, request=request)
        return step()

    def count(self, route):
        return sum(route_of(request) == route for request in self.requests)


def route_of(request):
    path = request.url.path
    if path.endswith("/v1/convert/file/async"):
        return "submit"
    if "/v1/status/poll/" in path:
        return "poll"
    if "/v1/result/" in path:
        return "result"
    return path.rsplit("/", 1)[-1]


@pytest.fixture
def server():
    return FakeServer()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def make_client(server, clock):
    def make(**limits):
        config = {
            "timeout_seconds": 300.0,
            "request_timeout_seconds": 60.0,
            "poll_interval_seconds": 2.0,
            "max_attempts": 3,
            "max_response_bytes": 10_000_000,
            **limits,
        }
        http = httpx.Client(
            base_url="http://docling.test", transport=httpx.MockTransport(server)
        )
        return DoclingServeClient(
            http, DoclingClientConfig(**config), sleep=clock.sleep, clock=clock
        )

    return make


def convert(client, name="a.pdf", options=None):
    return client.convert(name, b"%PDF-bytes", options or ConversionOptions())


def failure_of(client):
    with pytest.raises(APIError) as raised:
        convert(client)
    return raised.value


def form_of(request):
    """Decode the multipart body exactly as it went over the wire."""
    header = b"Content-Type: " + request.headers["content-type"].encode()
    message = BytesParser(policy=policy.HTTP).parsebytes(
        header + b"\r\n\r\n" + request.content
    )
    return [
        (
            part.get_param("name", header="content-disposition"),
            part.get_filename(),
            part.get_payload(decode=True),
        )
        for part in message.iter_parts()
    ]


def fields_of(request):
    fields = {}
    for name, filename, value in form_of(request):
        if filename is None:
            fields.setdefault(name, []).append(value.decode())
    return fields


class TestConversion:
    def test_submits_polls_and_returns_the_recorded_result(self, server, make_client):
        response = convert(make_client())

        assert response.status == "success"
        assert response.document.json_content == RESULT["document"]["json_content"]
        assert [(r.method, r.url.path) for r in server.requests] == [
            ("POST", "/v1/convert/file/async"),
            ("GET", f"/v1/status/poll/{TASK_ID}"),
            ("GET", f"/v1/result/{TASK_ID}"),
        ]

    def test_form_carries_every_option_under_the_servers_names(
        self, server, make_client
    ):
        options = ConversionOptions(
            do_ocr=True,
            force_ocr=False,
            ocr_preset="tesseract",
            ocr_lang=("ara", "fas"),
            do_table_structure=False,
            table_mode="fast",
            do_code_enrichment=True,
            do_formula_enrichment=False,
        )

        convert(make_client(), options=options)

        assert fields_of(server.requests[0]) == {
            "to_formats": ["json"],
            "pipeline": ["standard"],
            "image_export_mode": ["placeholder"],
            "include_images": ["false"],
            "do_pdf_heading_hierarchy": ["true"],
            "document_timeout": ["270.000"],
            "ocr_preset": ["tesseract"],
            "ocr_lang": ["ara", "fas"],
            "do_ocr": ["true"],
            "force_ocr": ["false"],
            "do_table_structure": ["false"],
            "table_mode": ["fast"],
            "do_code_enrichment": ["true"],
            "do_formula_enrichment": ["false"],
        }

    def test_form_asks_for_the_vlm_pipeline_and_preset(self, server, make_client):
        options = ConversionOptions(pipeline="vlm", vlm_preset="model-x")

        convert(make_client(), options=options)

        fields = fields_of(server.requests[0])
        assert fields["pipeline"] == ["vlm"]
        assert fields["vlm_pipeline_preset"] == ["model-x"]

    def test_form_names_the_default_preset_when_none_is_configured(
        self, server, make_client
    ):
        convert(make_client(), options=ConversionOptions(pipeline="vlm"))

        assert fields_of(server.requests[0])["vlm_pipeline_preset"] == ["default"]

    def test_a_page_range_is_sent_as_two_fields(self, server, make_client):
        convert(make_client(), options=ConversionOptions(page_range=(51, 100)))

        assert fields_of(server.requests[0])["page_range"] == ["51", "100"]

    def test_no_page_range_field_without_a_range(self, server, make_client):
        convert(make_client())

        assert "page_range" not in fields_of(server.requests[0])

    def test_the_size_of_the_result_is_recorded(self, server, make_client):
        body = b'{"status": "failure", "document": {}, "wire_bytes": 1}'
        server.scripts["result"] = [reply(content=body)]

        assert convert(make_client()).wire_bytes == len(body)

    def test_exactly_one_file_is_sent_in_the_files_field(self, server, make_client):
        convert(make_client())

        files = [part for part in form_of(server.requests[0]) if part[1] is not None]
        assert files == [("files", "a.pdf", b"%PDF-bytes")]

    def test_no_language_field_without_a_language(self, server, make_client):
        convert(make_client())

        assert "ocr_lang" not in fields_of(server.requests[0])

    @pytest.mark.parametrize(
        ("given", "sent"),
        [
            ('../../etc/pass"wd\r\n.pdf', "pass_wd_.pdf"),
            ("dir\\scan 1.docx", "scan_1.docx"),
            ("отчет.PDF", "_.PDF"),
            (".hidden", "hidden"),
            ("", "document"),
            ("x" * 300 + ".pdf", "x" * 100 + ".pdf"),
        ],
    )
    def test_upload_name_is_plain_ascii_with_the_extension(
        self, server, make_client, given, sent
    ):
        convert(make_client(), name=given)

        assert form_of(server.requests[0])[-1][1] == sent

    def test_waits_between_polls_until_the_task_ends(self, server, clock, make_client):
        server.scripts["poll"] = [task("pending"), task("started"), task()]

        convert(make_client())

        assert clock.sleeps == [2.0, 2.0]

    @pytest.mark.parametrize("status", ["partial_success", "skipped"])
    def test_other_finished_states_fetch_the_result(self, server, make_client, status):
        server.scripts["poll"] = [task(status)]

        assert convert(make_client()).status == "success"

    @pytest.mark.parametrize("status", ["failure", "partial_success", "skipped"])
    def test_the_status_of_the_result_is_passed_on(self, server, make_client, status):
        body = {**RESULT, "status": status}
        if status == "failure":
            body["document"] = {"json_content": None}
        server.scripts["result"] = [reply(body=body)]

        assert convert(make_client()).status == status


def stopped(component_type="pipeline", category="timeout"):
    """An entry of the response's errors, as docling writes it on a limit."""
    return {
        "component_type": component_type,
        "module_name": "StandardPdfPipeline",
        "error_message": "document timeout exceeded",
        "category": category,
        "page_no": None,
    }


class TestCutShort:
    @pytest.mark.parametrize("status", ["partial_success", "failure"])
    def test_a_conversion_stopped_by_the_time_limit_is_a_timeout(
        self, server, make_client, status
    ):
        body = {**RESULT, "status": status, "errors": [stopped()]}
        if status == "failure":
            body["document"] = {"json_content": None}
        server.scripts["result"] = [reply(body=body)]

        error = failure_of(make_client())

        assert error.error_code == ErrorCode.DOCLING_TIMEOUT
        assert server.count("submit") == 1

    @pytest.mark.parametrize(
        "issue",
        [
            stopped(component_type="doc_assembler"),
            stopped(category="backend_failure"),
            {"component_type": "pipeline", "error_message": "no category"},
        ],
    )
    def test_other_partial_results_are_passed_on(self, server, make_client, issue):
        body = {**RESULT, "status": "partial_success", "errors": [issue]}
        server.scripts["result"] = [reply(body=body)]

        assert convert(make_client()).status == "partial_success"


class TestDeadline:
    def test_endless_task_times_out_without_sleeping_past_the_deadline(
        self, server, clock, make_client
    ):
        server.scripts["poll"] = [task("pending")]

        error = failure_of(make_client(timeout_seconds=5.0))

        assert error.error_code == ErrorCode.DOCLING_TIMEOUT
        assert clock.sleeps == [2.0, 2.0, 1.0]

    def test_each_exchange_gets_no_more_than_the_time_left(self, server, make_client):
        convert(make_client(timeout_seconds=30.0))

        assert server.requests[0].extensions["timeout"]["read"] == 30.0

    def test_each_exchange_is_capped_by_the_request_timeout(self, server, make_client):
        convert(make_client(request_timeout_seconds=7.0))

        assert server.requests[0].extensions["timeout"]["read"] == 7.0

    def test_trickling_result_is_cut_off_at_the_deadline(
        self, server, clock, make_client
    ):
        body = Chunks([b" "] * 1000, clock, seconds_each=3.0)
        server.scripts["result"] = [lambda: httpx.Response(200, stream=body)]

        error = failure_of(make_client(timeout_seconds=5.0))

        assert error.error_code == ErrorCode.DOCLING_TIMEOUT
        assert clock.now == 6.0


class TestRetries:
    @pytest.mark.parametrize("status", [429, 502, 503])
    def test_overload_is_retried_after_the_time_the_server_asks_for(
        self, server, clock, make_client, status
    ):
        server.scripts["submit"] = [
            reply(status, headers={"Retry-After": "7"}),
            reply(body=SUBMITTED),
        ]

        convert(make_client())

        assert clock.sleeps == [7.0]

    def test_a_retry_after_date_falls_back_to_backoff(self, server, clock, make_client):
        date = "Fri, 25 Dec 2026 10:00:00 GMT"
        server.scripts["poll"] = [reply(503, headers={"Retry-After": date}), task()]

        convert(make_client())

        assert clock.sleeps == [0.5]

    def test_backoff_doubles_up_to_a_limit(self, server, clock, make_client):
        server.scripts["submit"] = [reply(503)]

        failure_of(make_client(max_attempts=8))

        assert clock.sleeps == [0.5, 1.0, 2.0, 4.0, 8.0, 10.0, 10.0]

    def test_a_wait_longer_than_the_time_left_gives_up_at_once(
        self, server, clock, make_client
    ):
        server.scripts["submit"] = [reply(503, headers={"Retry-After": "900"})]

        error = failure_of(make_client())

        assert error.error_code == ErrorCode.DOCLING_UNAVAILABLE
        assert clock.sleeps == []

    @pytest.mark.parametrize(
        ("route", "step", "attempts", "code"),
        [
            ("submit", httpx.ConnectError, 3, ErrorCode.DOCLING_UNAVAILABLE),
            ("submit", httpx.ConnectTimeout, 3, ErrorCode.DOCLING_UNAVAILABLE),
            ("submit", httpx.ReadTimeout, 2, ErrorCode.DOCLING_TIMEOUT),
            ("submit", httpx.RemoteProtocolError, 2, ErrorCode.DOCLING_UNAVAILABLE),
            ("submit", reply(500), 2, ErrorCode.DOCLING_UNAVAILABLE),
            ("submit", reply(504), 2, ErrorCode.DOCLING_UNAVAILABLE),
            ("poll", httpx.ReadTimeout, 3, ErrorCode.DOCLING_TIMEOUT),
            ("result", reply(500), 2, ErrorCode.DOCLING_UNAVAILABLE),
        ],
    )
    def test_persistent_failure_is_tried_a_bounded_number_of_times(
        self, server, make_client, route, step, attempts, code
    ):
        server.scripts[route] = [step]

        error = failure_of(make_client())

        assert error.error_code == code
        assert server.count(route) == attempts

    @pytest.mark.parametrize("route", ["poll", "result"])
    @pytest.mark.parametrize(
        "fault",
        [
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.ReadError,
            httpx.RemoteProtocolError,
            reply(429),
            reply(502),
            reply(503),
        ],
        ids=["connect", "connect-timeout", "read", "protocol", "429", "502", "503"],
    )
    def test_a_restart_during_a_conversion_is_waited_out(
        self, server, make_client, route, fault
    ):
        server.scripts[route] = [fault] * 8 + server.scripts[route]

        assert convert(make_client()).status == "success"
        assert server.count("submit") == 1

    @pytest.mark.parametrize("route", ["poll", "result"])
    @pytest.mark.parametrize("fault", [httpx.ConnectError, reply(502)])
    def test_a_long_outage_ends_the_job_well_before_the_time_limit(
        self, server, clock, make_client, route, fault
    ):
        server.scripts[route] = [fault]

        error = failure_of(make_client())

        assert error.error_code == ErrorCode.DOCLING_UNAVAILABLE
        assert 45.0 < clock.now <= 60.0

    def test_a_long_retry_after_on_a_poll_is_honoured(self, server, clock, make_client):
        server.scripts["poll"] = [reply(429, headers={"Retry-After": "90"}), task()]

        assert convert(make_client()).status == "success"
        assert clock.sleeps == [90.0]

    @pytest.mark.parametrize("fault", [reply(500), reply(504), httpx.ReadTimeout])
    def test_an_outage_does_not_use_up_the_tries_for_other_failures(
        self, server, make_client, fault
    ):
        server.scripts["poll"] = [httpx.ConnectError] * 2 + [fault, task()]

        assert convert(make_client()).status == "success"

    def test_waiting_out_an_outage_stops_at_the_time_limit(
        self, server, clock, make_client
    ):
        server.scripts["poll"] = [httpx.ConnectError]

        error = failure_of(make_client(timeout_seconds=5.0))

        assert error.error_code == ErrorCode.DOCLING_UNAVAILABLE
        assert clock.now < 5.0

    def test_one_attempt_means_no_retry(self, server, make_client):
        server.scripts["submit"] = [httpx.ReadTimeout]

        failure_of(make_client(max_attempts=1))

        assert server.count("submit") == 1

    def test_a_passing_fault_is_invisible_to_the_caller(self, server, make_client):
        server.scripts["result"] = [httpx.ReadError, reply(body=RESULT)]

        assert convert(make_client()).status == "success"
        assert server.count("submit") == 1


class TestRefusals:
    @pytest.mark.parametrize("status", [301, 400, 401, 403, 422])
    def test_refused_request_is_not_retried(self, server, make_client, status):
        server.scripts["submit"] = [reply(status, text="upstream says why " * 100)]

        error = failure_of(make_client())

        assert error.error_code == ErrorCode.DOCLING_REJECTED
        assert server.count("submit") == 1
        assert "upstream" not in error.message
        assert error.details["status_code"] == status
        assert len(error.details["response"]) == 500

    def test_missing_submit_route_is_a_refusal(self, server, make_client):
        server.scripts["submit"] = [reply(404)]

        assert failure_of(make_client()).error_code == ErrorCode.DOCLING_REJECTED


class TestLostAndFailedTasks:
    @pytest.mark.parametrize("route", ["poll", "result"])
    def test_task_lost_by_a_restart_is_submitted_again(
        self, server, make_client, route
    ):
        server.scripts[route] = [reply(404), *server.scripts[route]]

        assert convert(make_client()).status == "success"
        assert server.count("submit") == 2

    def test_task_lost_twice_gives_up(self, server, make_client):
        server.scripts["poll"] = [reply(404)]

        error = failure_of(make_client())

        assert error.error_code == ErrorCode.DOCLING_UNAVAILABLE
        assert server.count("submit") == 2

    @pytest.mark.parametrize(
        "failure", [None, {"category": "internal"}, {"category": "capacity"}, {}]
    )
    def test_failed_task_is_tried_once_more_then_blamed_on_the_service(
        self, server, make_client, failure
    ):
        server.scripts["poll"] = [
            task("failure", failure=failure, error_message="Internal processing error.")
        ]

        error = failure_of(make_client())

        assert error.error_code == ErrorCode.DOCLING_UNAVAILABLE
        assert server.count("submit") == 2
        assert server.count("result") == 0

    @pytest.mark.parametrize(
        ("route", "step"), [("poll", task("failure")), ("poll", reply(404))]
    )
    def test_task_that_did_not_run_is_told_apart_from_an_outage(
        self, server, make_client, route, step
    ):
        server.scripts[route] = [step]
        assert isinstance(failure_of(make_client()), ConversionTaskError)

        server.scripts["submit"] = [httpx.ConnectError]
        assert not isinstance(failure_of(make_client()), ConversionTaskError)

    def test_second_attempt_can_succeed(self, server, make_client):
        server.scripts["poll"] = [task("failure"), task()]

        assert convert(make_client()).status == "success"

    @pytest.mark.parametrize("category", ["policy", "backend_failure"])
    def test_failure_that_blames_the_file_is_returned_not_raised(
        self, server, make_client, category
    ):
        server.scripts["poll"] = [task("failure", failure={"category": category})]

        response = convert(make_client())

        assert response.status == "failure"
        assert response.document.json_content is None
        assert [issue.component_type for issue in response.errors] == ["user_input"]
        assert server.count("submit") == 1

    def test_server_side_timeout_is_not_repeated(self, server, make_client):
        server.scripts["poll"] = [task("failure", failure={"category": "timeout"})]

        error = failure_of(make_client())

        assert error.error_code == ErrorCode.DOCLING_TIMEOUT
        assert server.count("submit") == 1


class TestBadResponses:
    @pytest.mark.parametrize(
        ("route", "step"),
        [
            ("submit", reply(text="<html>proxy page</html>")),
            ("submit", reply(body={"detail": "no task here"})),
            ("poll", reply(text="")),
            ("poll", task("resting")),
            ("result", reply(text="{")),
            ("result", reply(body={"status": "success"})),
            ("result", reply(body={"kind": "TaskFailureResult", "failure": {}})),
            ("result", reply(body={**RESULT, "document": {"json_content": None}})),
        ],
    )
    def test_unusable_reply_is_reported(self, server, make_client, route, step):
        server.scripts[route] = [step]

        assert failure_of(make_client()).error_code == ErrorCode.DOCLING_BAD_RESPONSE

    @pytest.mark.parametrize("task_id", ["../../admin", "a?b=c", "", "x" * 200])
    def test_task_id_that_could_change_the_url_is_not_used(
        self, server, make_client, task_id
    ):
        server.scripts["submit"] = [reply(body={**SUBMITTED, "task_id": task_id})]

        error = failure_of(make_client())

        assert error.error_code == ErrorCode.DOCLING_BAD_RESPONSE
        assert len(server.requests) == 1

    def test_document_text_in_a_malformed_result_is_not_disclosed(
        self, server, make_client
    ):
        body = {"status": {"text": "PRIVATE"}, "document": {}}
        server.scripts["result"] = [reply(body=body)]

        error = failure_of(make_client())

        shown = "".join(traceback.format_exception(error))
        assert "PRIVATE" not in shown + repr(error.details)

    def test_oversized_result_is_refused_as_not_worth_retrying(
        self, server, make_client
    ):
        error = failure_of(make_client(max_response_bytes=1000))

        assert error.error_code == ErrorCode.ARTIFACT_TOO_LARGE
        assert server.count("result") == 1

    def test_undecodable_body_is_reported(self, server, clock, make_client):
        body = Chunks([b"not gzip"], clock, seconds_each=0.0)
        headers = {"Content-Encoding": "gzip"}
        server.scripts["result"] = [
            lambda: httpx.Response(200, stream=body, headers=headers)
        ]

        assert failure_of(make_client()).error_code == ErrorCode.DOCLING_BAD_RESPONSE


class TestResultBudget:
    """A caller may allow less for a result than the client's own limit."""

    def test_a_result_over_the_budget_stops_arriving(self, server, make_client):
        stream = Counted(5000)
        server.scripts["result"] = [reply(stream=stream)]

        with pytest.raises(APIError) as raised:
            convert(make_client(), options=ConversionOptions(max_result_bytes=250))

        assert raised.value.error_code == ErrorCode.ARTIFACT_TOO_LARGE
        assert stream.taken == 300
        assert server.count("result") == 1

    def test_a_result_of_exactly_the_budget_is_taken(self, server, make_client):
        size = len(httpx.Response(200, json=RESULT).content)

        response = convert(
            make_client(), options=ConversionOptions(max_result_bytes=size)
        )

        assert response.wire_bytes == size

    def test_the_budget_cannot_raise_the_clients_limit(self, server, make_client):
        with pytest.raises(APIError) as raised:
            convert(
                make_client(max_response_bytes=1000),
                options=ConversionOptions(max_result_bytes=10**9),
            )

        assert raised.value.error_code == ErrorCode.ARTIFACT_TOO_LARGE

    def test_only_the_result_is_held_to_the_budget(self, server, make_client):
        with pytest.raises(APIError) as raised:
            convert(make_client(), options=ConversionOptions(max_result_bytes=0))

        assert raised.value.error_code == ErrorCode.ARTIFACT_TOO_LARGE
        assert [server.count(route) for route in ("submit", "poll", "result")] == [
            1,
            1,
            1,
        ]

    def test_an_error_reply_over_the_budget_is_still_retried(self, server, make_client):
        size = len(httpx.Response(200, json=RESULT).content)
        busy = reply(503, content=b"x" * (size + 1))
        server.scripts["result"] = [busy, reply(body=RESULT)]

        response = convert(
            make_client(), options=ConversionOptions(max_result_bytes=size)
        )

        assert response.status == "success"
        assert server.count("result") == 2


class TestClosed:
    def test_a_client_closed_by_shutdown_is_not_a_defect(self, server, make_client):
        client = make_client()
        client.close()

        assert failure_of(client).error_code == ErrorCode.SHUTTING_DOWN
        assert server.requests == []

    def test_closing_during_a_conversion_stops_it_as_shutting_down(
        self, server, clock, make_client, monkeypatch
    ):
        server.scripts["poll"] = [task("started")]
        # Shutdown arrives while the client waits between two polls.
        monkeypatch.setattr(clock, "sleep", lambda _: client.close())
        client = make_client()

        assert failure_of(client).error_code == ErrorCode.SHUTTING_DOWN


class TestCheck:
    def test_ready_service_passes(self, server, make_client):
        make_client().check()

        assert [r.url.path for r in server.requests] == ["/ready"]

    def test_server_without_a_readiness_route_is_asked_for_health(
        self, server, make_client
    ):
        server.scripts["ready"] = [reply(404)]

        make_client().check()

        assert [r.url.path for r in server.requests] == ["/ready", "/health"]

    @pytest.mark.parametrize("step", [reply(503), httpx.ConnectError])
    def test_unready_or_unreachable_service_fails(self, server, make_client, step):
        server.scripts["ready"] = [step]

        with pytest.raises(APIError) as raised:
            make_client().check()

        assert raised.value.error_code == ErrorCode.DOCLING_UNAVAILABLE
        assert len(server.requests) == 1

    def test_probe_does_not_wait_as_long_as_a_conversion(self, server, make_client):
        make_client().check()

        assert server.requests[0].extensions["timeout"]["read"] == 5.0


class TestOpenClient:
    @pytest.fixture
    def built(self, monkeypatch, server):
        """Capture how the HTTP client is built, and answer it from the script."""
        seen = {}
        real_client = httpx.Client

        def build(**kwargs):
            seen.update(kwargs)
            seen["client"] = real_client(
                transport=httpx.MockTransport(server), **kwargs
            )
            return seen["client"]

        monkeypatch.setattr(docling_client.httpx, "Client", build)
        return seen

    def open(self, **settings):
        url = "http://docling.test/prefix/"
        return open_docling_client(
            Settings(_env_file=None, docling_serve_url=url, **settings)
        )

    def test_every_request_carries_the_key_and_the_configured_prefix(
        self, built, server
    ):
        convert(self.open(docling_api_key="s3cret"))

        assert {r.headers["x-api-key"] for r in server.requests} == {"s3cret"}
        assert all(r.url.path.startswith("/prefix/v1/") for r in server.requests)

    def test_no_key_header_without_a_key(self, built, server):
        convert(self.open(docling_api_key=None))

        assert "x-api-key" not in server.requests[0].headers

    def test_proxies_from_the_environment_and_redirects_are_off(self, built):
        self.open()

        assert built["trust_env"] is False
        assert built["follow_redirects"] is False

    def test_limits_come_from_the_settings(self, built, server):
        convert(
            self.open(docling_timeout_seconds=100, docling_request_timeout_seconds=9)
        )

        assert fields_of(server.requests[0])["document_timeout"][0].startswith("90.0")
        assert server.requests[0].extensions["timeout"]["read"] == 9

    def test_close_releases_the_connections(self, built):
        self.open().close()

        assert built["client"].is_closed
