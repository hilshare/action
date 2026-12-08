"""submit.py against a fake service in this process. No network and no board."""

import base64
import contextlib
import gzip
import io
import json
import os
import signal
import struct
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.parse
import uuid
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import submit  # noqa: E402

JOB_ID = "0b0d9c8e-2f4a-4c1e-9a57-3f1f2d6c7b10"
JOB_TOKEN = "a" * 64
ACCEPTED = (201, {"job_id": JOB_ID, "job_token": JOB_TOKEN, "state": "queued", "position": 1, "poll_after_seconds": 10})
def accepted(job_id):
    return (201, {"job_id": job_id, "job_token": JOB_TOKEN, "state": "queued", "position": 1, "poll_after_seconds": 10})


def job_id_of(board):
    """A job ID for each board, so that a route finds the polls of its job."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, board))


def board_routes(board, *answers):
    """The submit of `board` gives its job, and the polls of that job give `answers`."""
    return {board: [accepted(job_id_of(board))], job_id_of(board): list(answers)}


QUEUED = (200, {"state": "queued", "position": 2, "poll_after_seconds": 20})
RUNNING = (200, {"state": "running", "position": None, "poll_after_seconds": 10})
PASS_JUNIT = '<?xml version="1.0"?><testsuites><testsuite><testcase name="crc32"/></testsuite></testsuites>'
FAIL_JUNIT = (
    '<?xml version="1.0"?><testsuites><testsuite><testcase name="crc32">'
    '<failure message="the app reported status=FAIL"/></testcase></testsuite></testsuites>'
)
PREFLIGHT_JUNIT = (
    '<?xml version="1.0"?><testsuites><testsuite><testcase name="hilshare-run">'
    '<error message="the TBF needs Tock 2.4; build it for 2.3" type="ConfigError"/>'
    "</testcase></testsuite></testsuites>"
)


def finished(exit_code, junit=PASS_JUNIT, log=b"text\r\n"):
    result = {
        "exit_code": exit_code,
        "installs": 1,
        "log_base64": base64.b64encode(log).decode(),
        "junit": junit,
        "summary": f"### HILShare — exit {exit_code}\n\nThe summary of the board.",
    }
    return (200, {"state": "finished", "position": None, "poll_after_seconds": None, "result": result})


def ended(state):
    return (200, {"state": state, "position": None, "poll_after_seconds": None, "result": None})


def refusal(status, error, message="a sentence"):
    return (status, {"error": error, "message": message})


STATUS = (
    200,
    {
        "version": 1,
        "boards": [
            {"board": "nucleo-f411re", "tbf_names": ["cortex-m4.0x08040080.0x20008000", "cortex-m4"]},
            {"board": "raspberry-pi-pico-2", "tbf_names": ["cortex-m4.0x10040080.0x20008000", "cortex-m4"]},
            {"board": "xiao-esp32c3", "tbf_names": ["rv32imc.0x42100080.0x3FCA0000"]},
            {"board": "nrf52840-dk", "tbf_names": ["cortex-m4.0x00040080.0x20010000", "cortex-m4"]},
            {"board": "nucleo-h753zi", "tbf_names": ["cortex-m7", "cortex-m4"]},
        ],
    },
)


def tab_with(*names):
    """A TAB with one member of three bytes for each name."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name in names:
            information = tarfile.TarInfo(name)
            information.size = 3
            archive.addfile(information, io.BytesIO(b"tbf"))
    return buffer.getvalue()


F411_PREFLIGHT = {
    "app_flash_start": 134479872,
    "app_flash_size": 262144,
    "app_ram_start": 536887296,
    "app_ram_size": 114688,
    "ram_block": "cortex-m-mpu",
    "kernel_ram_bytes": 1128,
    "tock_kernel_major": 2,
    "tock_kernel_minor": 3,
}
XIAO_PREFLIGHT = {
    "app_flash_start": 1108344832,
    "app_flash_size": 524288,
    "app_ram_start": 1070202880,
    "app_ram_size": 257536,
    "ram_block": "riscv-pmp-tor",
    "kernel_ram_bytes": 1088,
    "tock_kernel_major": 2,
    "tock_kernel_minor": 3,
}
PICO_PREFLIGHT = {
    "app_flash_start": 268697600,
    "app_flash_size": 524288,
    "app_ram_start": 536903680,
    "app_ram_size": 499712,
    "ram_block": "cortex-m-mpu-v8m",
    "kernel_ram_bytes": 1160,
    "tock_kernel_major": 2,
    "tock_kernel_minor": 3,
}


def status_with_preflight():
    """STATUS with the preflight limits of the Nucleo-F411RE and the XIAO."""
    status, answer = STATUS
    boards = [dict(entry) for entry in answer["boards"]]
    boards[0]["preflight"] = F411_PREFLIGHT
    boards[2]["preflight"] = XIAO_PREFLIGHT
    return (status, {**answer, "boards": boards})


def tbf(minimum_ram=4096, fixed_ram=None, kernel=(2, 3), code_bytes=64, sealed=True, fixed_flash=0xFFFFFFFF, enabled=True):
    """A TBF: a Program entry, a Fixed Addresses entry when `fixed_ram` is given, a Kernel
    Version entry when `kernel` is given, and `code_bytes` of code. `sealed=False` breaks the
    checksum."""
    entries = struct.pack("<HHIIIII", 9, 20, 1, 0, minimum_ram, 0, 0)
    if fixed_ram is not None:
        entries += struct.pack("<HHII", 5, 8, fixed_ram, fixed_flash)
    if kernel is not None:
        entries += struct.pack("<HHHH", 8, 4, *kernel)
    header_size = 16 + len(entries)
    header = struct.pack("<HHIII", 2, header_size, header_size + code_bytes, 1 if enabled else 0, 0) + entries
    checksum = 0
    for word in range(len(header) // 4):
        if word != 3:
            checksum ^= struct.unpack_from("<I", header, word * 4)[0]
    if not sealed:
        checksum ^= 1
    return header[:12] + struct.pack("<I", checksum) + header[16:] + bytes(code_bytes)


def tab_of(files):
    """A TAB with one member for each name and bytes of `files`."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, data in files.items():
            information = tarfile.TarInfo(name)
            information.size = len(data)
            archive.addfile(information, io.BytesIO(data))
    return buffer.getvalue()


class Clock:
    """monotonic() and sleep() with no real time."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []
        self.lock = threading.Lock()

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        with self.lock:
            self.sleeps.append(seconds)
            self.now += seconds


class FakeService(ThreadingHTTPServer):
    """Gives each request the next answer of `answers`, and records each request."""

    def __init__(self, answers, routes=None):
        super().__init__(("127.0.0.1", 0), Handler)
        self.answers = list(answers)
        self.routes = {key: list(value) for key, value in (routes or {}).items()}
        self.lock = threading.Lock()
        self.requests = []
        self.tokens_issued = 0
        self.status_answers = [STATUS]

    def next_answer(self, path):
        """The answer of the route of `path`, else the next answer of `answers`. The last answer
        of a route and of `status_answers` repeats."""
        if path == "/v1/status":
            with self.lock:
                return self.status_answers.pop(0) if len(self.status_answers) > 1 else self.status_answers[0]
        key = None
        if path.startswith("/v1/jobs?board="):
            key = urllib.parse.unquote(path[len("/v1/jobs?board="):])
        elif path.startswith("/v1/jobs/"):
            key = path[len("/v1/jobs/"):]
        with self.lock:
            route = self.routes.get(key)
            if route is not None:
                return route.pop(0) if len(route) > 1 else route[0]
            return self.answers.pop(0)

    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_arguments):
        pass

    def answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        if self.path.startswith("/token"):
            self.server.tokens_issued += 1
            status, body = 200, json.dumps({"value": f"token-{self.server.tokens_issued}"}).encode()
        else:
            self.server.requests.append((self.command, self.path, self.headers.get("Authorization")))
            if self.command == "DELETE":
                status, answer = self.server.delete_answer
            else:
                status, answer = self.server.next_answer(self.path)
            body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        self.send_response(status)
        if 300 <= status < 400:
            self.send_header("Location", "/elsewhere")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_DELETE = answer


class SubmitTests(unittest.TestCase):
    def start(self, answers, delete_answer=(200, {"state": "cancelled"}), routes=None):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.app = self.directory / "my-app.tab"
        self.app.write_bytes(tab_with("cortex-m4.tbf", "rv32imc.0x42100080.0x3FCA0000.tbf"))
        self.service = FakeService(answers, routes)
        self.service.delete_answer = delete_answer
        thread = threading.Thread(
            target=self.service.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        self.addCleanup(self.service.server_close)
        self.addCleanup(self.service.shutdown)
        self.clock = Clock()
        environment = {
            "ACTIONS_ID_TOKEN_REQUEST_URL": f"{self.service.url()}/token?api-version=2.0",
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "request-token",
            "GITHUB_OUTPUT": str(self.directory / "output"),
            "GITHUB_STEP_SUMMARY": str(self.directory / "summary"),
            "RUNNER_TEMP": str(self.directory),
            "APP": str(self.app),
            "BOARD": "nucleo-f411re",
            "EXPECTED_EXIT": "0",
            "SERVICE_FAILURE": "fail",
            "GITHUB_EVENT_NAME": "push",
            "GITHUB_REPOSITORY": "owner/repository",
            "GITHUB_ACTOR": "someone",
        }
        for patcher in (
            mock.patch.dict(os.environ, environment),
            mock.patch.object(submit, "SERVICE_URL", self.service.url()),
            mock.patch.object(submit, "monotonic", self.clock.monotonic),
            mock.patch.object(submit, "sleep", self.clock.sleep),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_main(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = submit.act()
        self.stdout = stdout.getvalue()
        return code

    def outputs(self):
        """Each output of the step, from the `name<<delimiter` form."""
        outputs = {}
        lines = iter((self.directory / "output").read_text().splitlines())
        for line in lines:
            name, delimiter = line.split("<<", 1)
            value = []
            for value_line in lines:
                if value_line == delimiter:
                    break
                value.append(value_line)
            outputs[name] = "\n".join(value)
        return outputs

    def summary(self):
        return (self.directory / "summary").read_text()

    def test_a_pass_exits_zero_and_stores_the_files(self):
        self.start([ACCEPTED, finished(0)])
        self.assertEqual(self.run_main(), 0)
        outputs = self.outputs()
        self.assertEqual(outputs["exit-code"], "0")
        self.assertEqual(outputs["job-id"], JOB_ID)
        self.assertEqual(outputs["artifact-name"], "hilshare-my-app-nucleo-f411re")
        directory = Path(outputs["directory"])
        self.assertEqual((directory / "hilshare.log").read_bytes(), b"text\r\n")
        self.assertEqual((directory / "hilshare-results.xml").read_text(), PASS_JUNIT)
        summary = self.summary()
        self.assertTrue(summary.startswith("### HILShare (my-app): nucleo-f411re PASS (exit 0)\n"), summary)
        self.assertIn("The summary of the board.", summary)
        self.assertNotIn("### HILShare — exit 0", summary)
        self.assertNotIn("::error::", self.stdout)

    def test_each_request_carries_its_credential(self):
        self.start([ACCEPTED, finished(0)])
        self.run_main()
        self.assertEqual(
            self.service.requests,
            [
                ("GET", "/v1/status", None),
                ("POST", "/v1/jobs?board=nucleo-f411re", "Bearer token-1"),
                ("GET", f"/v1/jobs/{JOB_ID}", f"Bearer {JOB_TOKEN}"),
            ],
        )

    def test_the_exit_code_of_the_run_is_the_exit_code_of_the_step(self):
        for code in range(1, 12):
            with self.subTest(code=code):
                self.start([ACCEPTED, finished(code, FAIL_JUNIT)])
                self.assertEqual(self.run_main(), code)
                self.assertEqual(self.outputs()["exit-code"], str(code))

    def test_a_failed_check_gives_one_error_line(self):
        self.start([ACCEPTED, finished(1, FAIL_JUNIT)])
        self.run_main()
        self.assertIn("::error::check crc32 failed\n", self.stdout)

    def test_a_preflight_refusal_gives_its_sentence_with_an_empty_log(self):
        self.start([ACCEPTED, finished(2, PREFLIGHT_JUNIT, b"")])
        self.assertEqual(self.run_main(), 2)
        self.assertIn("::error::the TBF needs Tock 2.4; build it for 2.3\n", self.stdout)

    def test_an_expected_failure_passes_with_a_note_and_no_error_line(self):
        self.start([ACCEPTED, finished(1, FAIL_JUNIT)])
        os.environ["EXPECTED_EXIT"] = "1"
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.outputs()["exit-code"], "1")
        self.assertIn("This step expected exit 1 and got it, so the step is green.", self.summary())
        self.assertNotIn("::error::", self.stdout)

    def test_a_pass_that_expected_a_failure_is_exit_28(self):
        self.start([ACCEPTED, finished(0)])
        os.environ["EXPECTED_EXIT"] = "1"
        self.assertEqual(self.run_main(), submit.UNEXPECTED_PASS)
        self.assertEqual(self.outputs()["exit-code"], "0")

    def test_another_failure_than_the_expected_one_keeps_its_code(self):
        self.start([ACCEPTED, finished(9)])
        os.environ["EXPECTED_EXIT"] = "1"
        self.assertEqual(self.run_main(), 9)

    def test_each_refusal_has_its_exit_code(self):
        cases = {
            "queue_full": (503, submit.QUEUE_FULL),
            "board_offline": (503, submit.BOARD_NOT_AVAILABLE),
            "board_missing": (503, submit.BOARD_NOT_AVAILABLE),
            "board_paused": (503, submit.BOARD_NOT_AVAILABLE),
            "request_invalid": (400, submit.REFUSED),
            "tab_missing": (400, submit.REFUSED),
            "tab_too_large": (413, submit.REFUSED),
            "token_invalid": (401, submit.REFUSED),
            "token_reused": (401, submit.REFUSED),
            "board_unknown": (404, submit.REFUSED),
            "owner_denied": (403, submit.REFUSED),
            "owner_held": (403, submit.REFUSED),
            "storage_limit": (429, submit.REFUSED),
            "account_unknown": (403, submit.REFUSED),
            "account_too_young": (403, submit.REFUSED),
            "daily_limit": (429, submit.DAILY_LIMIT),
        }
        for error, (status, code) in cases.items():
            with self.subTest(error=error):
                self.start([refusal(status, error, "the sentence")] * 100)
                self.assertEqual(self.run_main(), code)
                self.assertEqual(self.outputs()["exit-code"], str(code))
                if code == submit.REFUSED and error not in ("owner_denied", "owner_held", "storage_limit"):
                    self.assertIn("the sentence", self.stdout)
                self.assertIn("### HILShare (my-app): couldn't run on nucleo-f411re", self.summary())

    def test_an_owner_refusal_gives_its_own_text_and_not_the_message(self):
        cases = {
            "owner_denied": "this account can't submit jobs to HILShare",
            "owner_held": "your jobs crashed the kernel 10 times today, so your account is on hold until I take a look",
            "storage_limit": "would go over the 25 MB limit. The files of a job go away 2 hours after it ends",
        }
        for error, text in cases.items():
            with self.subTest(error=error):
                self.start([refusal(403, error, "the message of the service")])
                self.assertEqual(self.run_main(), submit.REFUSED)
                self.assertIn(text, self.stdout)
                self.assertNotIn("the message of the service", self.stdout + self.summary())

    def test_a_short_outage_submits_again_with_a_new_token(self):
        self.start(
            [
                refusal(503, "board_offline"),
                refusal(503, "board_missing"),
                refusal(503, "queue_full"),
                ACCEPTED,
                finished(0),
            ]
        )
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.clock.sleeps[:3], [submit.SUBMIT_AGAIN_WAIT_SECONDS] * 3)
        self.assertEqual(self.service.requests[4][2], "Bearer token-4")

    def test_a_long_outage_stops_at_the_board_wait_limit(self):
        self.start([refusal(503, "board_offline")] * 100)
        self.assertEqual(self.run_main(), submit.BOARD_NOT_AVAILABLE)
        self.assertLess(self.clock.now, submit.BOARD_WAIT_LIMIT_SECONDS)

    def test_a_paused_board_does_not_wait(self):
        self.start([refusal(503, "board_paused")])
        self.assertEqual(self.run_main(), submit.BOARD_NOT_AVAILABLE)
        self.assertEqual(self.clock.sleeps, [])

    def test_owner_busy_submits_again_with_a_new_token(self):
        self.start([refusal(409, "owner_busy"), refusal(409, "owner_busy"), ACCEPTED, finished(0)])
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(
            [request[2] for request in self.service.requests[1:4]],
            ["Bearer token-1", "Bearer token-2", "Bearer token-3"],
        )
        self.assertEqual(self.clock.sleeps[:2], [submit.SUBMIT_AGAIN_WAIT_SECONDS] * 2)

    def test_owner_busy_stops_at_the_wait_limit(self):
        self.start([refusal(409, "owner_busy")] * 400)
        self.assertEqual(self.run_main(), submit.WAIT_LIMIT)
        self.assertLess(self.clock.now, submit.WAIT_LIMIT_SECONDS)

    def test_a_transient_failure_submits_again(self):
        for answer in (
            refusal(503, "key_set_unavailable"),
            refusal(503, "account_lookup_failed"),
            refusal(500, "internal_error"),
            (502, b"<html>cloudflare</html>"),
        ):
            with self.subTest(answer=answer):
                self.start([answer, ACCEPTED, finished(0)])
                self.assertEqual(self.run_main(), 0)

    def test_a_service_that_stays_down_is_exit_26(self):
        self.start([(502, b"<html>cloudflare</html>")] * 3)
        self.assertEqual(self.run_main(), submit.SERVICE_NOT_AVAILABLE)
        self.assertEqual(len(self.service.requests), 1 + submit.SUBMIT_ATTEMPTS)

    def test_the_poll_obeys_the_service_and_prints_each_change_once(self):
        self.start([ACCEPTED, QUEUED, QUEUED, RUNNING, finished(0)])
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.clock.sleeps, [10, 20, 20, 10])
        self.assertEqual(self.stdout.count("place 2"), 1)
        self.assertEqual(self.stdout.count("0b0d9c8e: on the board"), 1)

    def test_the_wait_limit_removes_a_queued_job(self):
        self.start([ACCEPTED] + [QUEUED] * 200)
        self.assertEqual(self.run_main(), submit.WAIT_LIMIT)
        self.assertEqual(self.service.requests[-1][0], "DELETE")

    def test_the_wait_limit_leaves_a_job_that_reached_the_board(self):
        self.start(
            [ACCEPTED] + [QUEUED] * 181 + [RUNNING, finished(0)],
            delete_answer=refusal(409, "job_running"),
        )
        self.assertEqual(self.run_main(), 0)

    def test_a_job_that_stays_on_the_board_stops_at_the_hard_limit(self):
        self.start([ACCEPTED] + [RUNNING] * 500)
        self.assertEqual(self.run_main(), submit.HOST_LOST)
        self.assertLess(self.clock.now, submit.WAIT_LIMIT_SECONDS + submit.RUNNING_LIMIT_SECONDS + 20)

    def test_a_result_that_is_not_valid_is_exit_26(self):
        status, answer = finished(0)
        del answer["result"]["log_base64"]
        self.start([ACCEPTED, (status, answer)])
        self.assertEqual(self.run_main(), submit.SERVICE_NOT_AVAILABLE)

    def test_a_lost_host_is_exit_23(self):
        self.start([ACCEPTED, ended("host_lost")])
        self.assertEqual(self.run_main(), submit.HOST_LOST)

    def test_a_job_with_no_result_is_exit_25(self):
        for state in ("expired", "cancelled"):
            with self.subTest(state=state):
                self.start([ACCEPTED, ended(state)])
                self.assertEqual(self.run_main(), submit.JOB_ENDED_WITH_NO_RESULT)

    def test_an_unknown_job_is_exit_25(self):
        self.start([ACCEPTED, refusal(404, "job_unknown")])
        self.assertEqual(self.run_main(), submit.JOB_ENDED_WITH_NO_RESULT)

    def test_a_failed_poll_tries_again(self):
        down = (502, b"<html>cloudflare</html>")
        self.start([ACCEPTED, down, down, RUNNING, finished(0)])
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.clock.sleeps[:3], [10, 15, 15])

    def test_a_poll_that_stays_down_is_exit_26(self):
        self.start([ACCEPTED] + [(502, b"<html>cloudflare</html>")] * submit.POLL_ATTEMPTS)
        self.assertEqual(self.run_main(), submit.SERVICE_NOT_AVAILABLE)

    def test_a_cancel_removes_the_job(self):
        self.start([ACCEPTED])
        submit.sleep = mock.Mock(side_effect=submit.Cancelled)
        self.assertEqual(self.run_main(), submit.JOB_ENDED_WITH_NO_RESULT)
        self.assertEqual(self.service.requests[-1][0], "DELETE")

    def test_no_oidc_token_is_exit_27(self):
        self.start([])
        del os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]
        self.assertEqual(self.run_main(), submit.WORKFLOW_INCORRECT)
        self.assertIn("id-token: write", self.stdout)

    def test_no_board_is_exit_27(self):
        self.start([])
        os.environ["BOARD"] = ""
        self.assertEqual(self.run_main(), submit.WORKFLOW_INCORRECT)

    def test_no_tab_is_exit_27(self):
        self.start([])
        self.app.unlink()
        self.assertEqual(self.run_main(), submit.WORKFLOW_INCORRECT)

    def test_an_expected_exit_outside_the_harness_codes_is_exit_27(self):
        for value in ("12", "20", "one", "", "-1"):
            with self.subTest(value=value):
                self.start([])
                os.environ["EXPECTED_EXIT"] = value
                self.assertEqual(self.run_main(), submit.WORKFLOW_INCORRECT)

    def test_a_log_cannot_send_workflow_commands(self):
        hostile = b"::add-mask::secret\n\x1b[31mred\x1b[0m\n\x1eHILSHARE_KERNEL_BOOT\r\n"
        self.start([ACCEPTED, finished(0, log=hostile)])
        self.run_main()
        lines = self.stdout.splitlines()
        start = next(index for index, line in enumerate(lines) if line.startswith("::stop-commands::"))
        guard = lines[start].split("::")[2]
        self.assertIn("::add-mask::secret", lines[start + 1 : lines.index(f"::{guard}::")])
        self.assertNotIn("\x1b", self.stdout)
        self.assertIn("␞HILSHARE_KERNEL_BOOT", self.stdout)

    def test_say_prints_one_line(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            submit.say("a\n::error::b")
        self.assertEqual(stdout.getvalue(), "hilshare: a ::error::b\n")

    def test_the_oidc_token_is_masked(self):
        self.start([])
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            token = submit.oidc_token()
        self.assertEqual(token, "token-1")
        self.assertIn("::add-mask::token-1\n", stdout.getvalue())

    def test_a_refusal_message_cannot_add_html_to_the_summary(self):
        self.start([refusal(400, "request_invalid", "<img src=x>")])
        self.assertEqual(self.run_main(), submit.REFUSED)
        self.assertIn("&lt;img src=x&gt;", self.summary())
        self.assertNotIn("<img", self.summary())

    def test_each_step_has_a_folder_of_its_own(self):
        self.start([])
        first, second = submit.step_directory(), submit.step_directory()
        self.assertNotEqual(first, second)
        self.assertTrue(first.is_dir() and second.is_dir())
        self.assertEqual(first.parent, self.directory / "hilshare")

    def test_a_workflow_command_value_is_escaped(self):
        self.assertEqual(submit.escape_data("50%\r\nnext"), "50%25%0D%0Anext")

    def test_junit_that_does_not_parse_gives_no_sentences(self):
        self.assertEqual(submit.junit_errors(""), [])

    def test_the_artifact_name_has_only_safe_characters(self):
        self.start([ACCEPTED, finished(0)])
        os.environ["APP"] = str(self.directory / "my app:v1.tab")
        Path(os.environ["APP"]).write_bytes(tab_with("cortex-m4.tbf"))
        self.run_main()
        self.assertEqual(self.outputs()["artifact-name"], "hilshare-my-app-v1-nucleo-f411re")


    def test_one_board_gives_exit_codes_with_one_key(self):
        self.start([ACCEPTED, finished(0)])
        self.assertEqual(self.run_main(), 0)
        outputs = self.outputs()
        self.assertEqual(outputs["exit-codes"], '{"nucleo-f411re":0}')
        self.assertEqual(outputs["artifact-name"], "hilshare-my-app-nucleo-f411re")

    def test_a_list_runs_the_boards_and_reports_in_list_order(self):
        self.start(
            [],
            routes={
                **board_routes("nucleo-f411re", finished(0, log=b"nucleo\n")),
                **board_routes("xiao-esp32c3", finished(0, log=b"xiao\n")),
            },
        )
        with mock.patch.dict(os.environ, {"BOARD": "nucleo-f411re, xiao-esp32c3"}):
            self.assertEqual(self.run_main(), 0)
        self.assertEqual(
            {request[1] for request in self.service.requests if request[0] == "POST"},
            {"/v1/jobs?board=nucleo-f411re", "/v1/jobs?board=xiao-esp32c3"},
        )
        outputs = self.outputs()
        self.assertEqual(outputs["exit-codes"], '{"nucleo-f411re":0,"xiao-esp32c3":0}')
        self.assertEqual(outputs["exit-code"], "0")
        self.assertEqual(outputs["job-id"], f"{job_id_of('nucleo-f411re')},{job_id_of('xiao-esp32c3')}")
        self.assertEqual(outputs["artifact-name"], "hilshare-my-app-nucleo-f411re-xiao-esp32c3")
        directory = Path(outputs["directory"])
        self.assertTrue((directory / "my-app-nucleo-f411re" / "hilshare.log").exists())
        self.assertTrue((directory / "my-app-xiao-esp32c3" / "hilshare.log").exists())
        self.assertIn("nucleo\n", self.stdout)
        self.assertIn("xiao\n", self.stdout)

    def test_the_boards_of_a_list_wait_in_the_service_at_one_time(self):
        self.start(
            [],
            routes={**board_routes("nucleo-f411re", finished(0)), **board_routes("xiao-esp32c3", finished(0))},
        )
        barrier = threading.Barrier(2, timeout=5)
        real_submit = submit.submit

        def submit_then_wait(*arguments):
            job = real_submit(*arguments)
            barrier.wait()
            return job

        with mock.patch.object(submit, "submit", submit_then_wait), mock.patch.dict(
            os.environ, {"BOARD": "nucleo-f411re, xiao-esp32c3"}
        ):
            self.assertEqual(self.run_main(), 0)

    def test_a_cancel_of_a_list_removes_each_queued_job(self):
        boards = ["nucleo-f411re", "xiao-esp32c3"]
        self.start([], routes={**board_routes(boards[0], QUEUED), **board_routes(boards[1], QUEUED)})
        self.addCleanup(signal.signal, signal.SIGINT, signal.getsignal(signal.SIGINT))
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        signal.signal(signal.SIGINT, submit.raise_cancelled)
        job_paths = {f"/v1/jobs/{job_id_of(board)}" for board in boards}
        sent = threading.Event()

        def sleep_then_interrupt(_seconds):
            polled = {request[1] for request in list(self.service.requests) if request[0] == "GET"}
            if job_paths <= polled and not sent.is_set():
                sent.set()
                os.kill(os.getpid(), signal.SIGINT)
            time.sleep(0.01)

        # The threads print after run_main() returns, until they end.
        with mock.patch.object(submit, "sleep", sleep_then_interrupt), mock.patch.dict(
            os.environ, {"BOARD": ", ".join(boards)}
        ), contextlib.redirect_stdout(io.StringIO()):
            code = self.run_main()
            for board in boards:
                self.service.routes[job_id_of(board)] = [ended("cancelled")]
            for thread in threading.enumerate():
                if thread.name.startswith("hilshare-"):
                    thread.join(5)
        self.assertEqual(code, submit.JOB_ENDED_WITH_NO_RESULT)
        deletes = {request[1] for request in self.service.requests if request[0] == "DELETE"}
        self.assertEqual(deletes, job_paths)
        self.assertEqual(self.outputs()["exit-codes"], '{"nucleo-f411re":25,"xiao-esp32c3":25}')

    def test_white_space_also_separates_boards(self):
        self.start([], routes={**board_routes("nucleo-f411re", finished(0)), **board_routes("xiao-esp32c3", finished(0))})
        with mock.patch.dict(os.environ, {"BOARD": "nucleo-f411re\nxiao-esp32c3"}):
            self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.outputs()["exit-codes"], '{"nucleo-f411re":0,"xiao-esp32c3":0}')

    def test_a_failed_board_does_not_stop_the_next_board(self):
        self.start(
            [],
            routes={**board_routes("nucleo-f411re", finished(1, FAIL_JUNIT)), **board_routes("xiao-esp32c3", finished(0))},
        )
        with mock.patch.dict(os.environ, {"BOARD": "nucleo-f411re, xiao-esp32c3"}):
            self.assertEqual(self.run_main(), 1)
        outputs = self.outputs()
        self.assertEqual(outputs["exit-codes"], '{"nucleo-f411re":1,"xiao-esp32c3":0}')
        self.assertEqual(outputs["exit-code"], "1")
        self.assertIn("::error::nucleo-f411re: check crc32 failed\n", self.stdout)

    def test_the_first_board_that_missed_gives_the_exit_code(self):
        self.start(
            [],
            routes={**board_routes("nucleo-f411re", finished(0)), **board_routes("raspberry-pi-pico-2", finished(9, FAIL_JUNIT))},
        )
        with mock.patch.dict(os.environ, {"BOARD": "nucleo-f411re, raspberry-pi-pico-2"}):
            self.assertEqual(self.run_main(), 9)
        self.assertEqual(self.outputs()["exit-code"], "9")

    def test_an_unexpected_pass_on_each_board_gives_28_and_the_exit_code_0(self):
        self.start(
            [],
            routes={**board_routes("nucleo-f411re", finished(0)), **board_routes("raspberry-pi-pico-2", finished(0))},
        )
        with mock.patch.dict(
            os.environ, {"BOARD": "nucleo-f411re, raspberry-pi-pico-2", "EXPECTED_EXIT": "1"}
        ):
            self.assertEqual(self.run_main(), submit.UNEXPECTED_PASS)
        outputs = self.outputs()
        self.assertEqual(outputs["exit-code"], "0")
        self.assertEqual(outputs["exit-codes"], '{"nucleo-f411re":0,"raspberry-pi-pico-2":0}')

    def test_a_refused_board_gives_its_code_and_the_next_board_runs(self):
        self.start([], routes={"nucleo-f411r": [refusal(404, "board_unknown")], **board_routes("nucleo-f411re", finished(0))})
        with mock.patch.dict(os.environ, {"BOARD": "nucleo-f411r, nucleo-f411re"}):
            self.assertEqual(self.run_main(), submit.REFUSED)
        outputs = self.outputs()
        self.assertEqual(outputs["exit-codes"], '{"nucleo-f411r":22,"nucleo-f411re":0}')
        self.assertEqual(outputs["exit-code"], "22")
        self.assertIn("<details open><summary><strong>nucleo-f411r</strong>: NOT RUN (exit 22)", self.summary())

    def test_a_board_named_two_times_is_a_workflow_error(self):
        self.start([])
        with mock.patch.dict(os.environ, {"BOARD": "nucleo-f411re nucleo-f411re"}):
            self.assertEqual(self.run_main(), submit.WORKFLOW_INCORRECT)
        self.assertEqual(self.service.requests, [])
        self.assertEqual(self.outputs()["exit-codes"], "{}")

    def test_all_runs_each_board_that_takes_a_tbf_of_the_tab(self):
        boards = ["nucleo-f411re", "raspberry-pi-pico-2", "nrf52840-dk", "nucleo-h753zi"]
        routes = {}
        for board in boards:
            routes.update(board_routes(board, finished(0)))
        self.start([], routes=routes)
        self.app.write_bytes(tab_with("cortex-m4.tbf", "metadata.toml"))
        with mock.patch.dict(os.environ, {"BOARD": "all"}):
            self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.service.requests[0], ("GET", "/v1/status", None))
        posts = [request for request in self.service.requests if request[0] == "POST"]
        self.assertEqual({request[1] for request in posts}, {f"/v1/jobs?board={board}" for board in boards})
        self.assertEqual(len({request[2] for request in posts}), 4)

    def test_all_with_the_fixed_f411_name_runs_only_the_f411(self):
        self.start([])
        tab = tab_with("cortex-m4.0x08040080.0x20008000.tbf", "metadata.toml")
        self.assertEqual(submit.board_list("all", tab, check_fit=False), ["nucleo-f411re"])

    def test_all_with_plain_cortex_m4_runs_the_four_arm_boards(self):
        self.start([])
        tab = tab_with("cortex-m4.tbf", "metadata.toml")
        self.assertEqual(
            submit.board_list("all", tab, check_fit=False),
            ["nucleo-f411re", "raspberry-pi-pico-2", "nrf52840-dk", "nucleo-h753zi"],
        )

    def test_all_with_no_board_for_the_tab_is_a_workflow_error(self):
        self.start([STATUS])
        self.app.write_bytes(tab_with("cortex-m0.tbf"))
        with mock.patch.dict(os.environ, {"BOARD": "all"}):
            self.assertEqual(self.run_main(), submit.WORKFLOW_INCORRECT)
        self.assertIn("none of the boards can run your app file. It has cortex-m0", self.stdout)

    def test_all_with_a_file_that_is_not_a_tar_archive_is_a_workflow_error(self):
        self.start([])
        self.app.write_bytes(b"tab")
        with mock.patch.dict(os.environ, {"BOARD": "all"}):
            self.assertEqual(self.run_main(), submit.WORKFLOW_INCORRECT)
        self.assertIn("your app file isn't a TAB", self.stdout)
        self.assertEqual(self.service.requests, [])

    def test_all_waits_for_the_status_data(self):
        self.start([], routes=board_routes("xiao-esp32c3", finished(0)))
        self.service.status_answers = [refusal(503, "status_not_ready"), STATUS]
        self.app.write_bytes(tab_with("rv32imc.0x42100080.0x3FCA0000.tbf"))
        with mock.patch.dict(os.environ, {"BOARD": "all"}):
            self.assertEqual(self.run_main(), 0)
        self.assertIn(submit.SUBMIT_RETRY_WAIT_SECONDS, self.clock.sleeps)
        self.assertEqual(self.outputs()["exit-codes"], '{"xiao-esp32c3":0}')

    def test_a_job_id_that_is_not_a_uuid_is_exit_26(self):
        for job_id in (f"{JOB_ID}\nexit-code=0", JOB_ID.upper(), 7, f"{JOB_ID}/../status"):
            with self.subTest(job_id=job_id):
                status, answer = ACCEPTED
                self.start([(status, {**answer, "job_id": job_id})])
                self.assertEqual(self.run_main(), submit.SERVICE_NOT_AVAILABLE)
                self.assertEqual(self.outputs()["exit-code"], str(submit.SERVICE_NOT_AVAILABLE))
                self.assertEqual(len(self.service.requests), 2)

    # The board list.

    def test_a_named_board_with_no_tbf_is_exit_27_with_no_submission(self):
        self.start([])
        self.app.write_bytes(tab_with("rv32imc.0x42100080.0x3FCA0000.tbf"))
        self.assertEqual(self.run_main(), submit.WORKFLOW_INCORRECT)
        self.assertIn("your app file has no build for nucleo-f411re", self.stdout)
        self.assertEqual(self.service.requests, [("GET", "/v1/status", None)])

    def test_a_board_that_the_service_does_not_know_is_submitted(self):
        self.start([], routes=board_routes("other-board", finished(0)))
        os.environ["BOARD"] = "other-board"
        self.assertEqual(self.run_main(), 0)

    # The checks on the runner.

    def test_a_tbf_above_its_ram_block_is_exit_2_with_no_submission(self):
        self.start([])
        self.service.status_answers = [status_with_preflight()]
        self.app.write_bytes(tab_of({"cortex-m4.tbf": tbf(minimum_ram=31_641, fixed_ram=0x2000_4000)}))
        self.assertEqual(self.run_main(), submit.DOES_NOT_FIT)
        self.assertIn(
            "nucleo-f411re: cortex-m4.tbf needs 31641 bytes of RAM, and an app linked at "
            "0x20004000 has 31640 bytes: link the app RAM at 0x20008000",
            self.stdout,
        )
        self.assertEqual(self.outputs()["exit-code"], "2")
        self.assertEqual(self.service.requests, [("GET", "/v1/status", None)])

    def test_a_tbf_above_the_app_flash_is_exit_2(self):
        self.start([])
        self.service.status_answers = [status_with_preflight()]
        self.app.write_bytes(tab_of({"cortex-m4.tbf": tbf(code_bytes=262_144)}))
        self.assertEqual(self.run_main(), submit.DOES_NOT_FIT)
        self.assertIn(
            "cortex-m4.tbf is 262192 bytes, and the app flash of the board is 262144 bytes", self.stdout
        )

    def test_a_later_kernel_minor_is_exit_2(self):
        self.start([])
        self.service.status_answers = [status_with_preflight()]
        self.app.write_bytes(tab_of({"cortex-m4.tbf": tbf(kernel=(2, 4))}))
        self.assertEqual(self.run_main(), submit.DOES_NOT_FIT)
        self.assertIn(
            "cortex-m4.tbf needs Tock kernel 2.4, and the kernel of the board is Tock 2.3: build "
            "the TAB with elf2tab --kernel-major 2 --kernel-minor 3",
            self.stdout,
        )

    def test_a_fixed_flash_address_that_the_board_does_not_use_is_exit_2(self):
        self.start([])
        self.service.status_answers = [status_with_preflight()]
        self.app.write_bytes(tab_of({"cortex-m4.tbf": tbf(fixed_ram=0x2000_4000, fixed_flash=0x0004_0040)}))
        self.assertEqual(self.run_main(), submit.DOES_NOT_FIT)
        self.assertIn(
            "cortex-m4.tbf is linked to run its code from 0x00040040, and the board installs it so "
            "that the code starts at 0x0804003c: link the app flash at 0x08040000",
            self.stdout,
        )

    def test_a_disabled_tbf_goes_to_the_pi(self):
        self.start([], routes=board_routes("nucleo-f411re", finished(2, PREFLIGHT_JUNIT)))
        self.service.status_answers = [status_with_preflight()]
        self.app.write_bytes(tab_of({"cortex-m4.tbf": tbf(minimum_ram=200_000, enabled=False)}))
        self.assertEqual(self.run_main(), 2)
        self.assertIn("POST", [method for method, _path, _credential in self.service.requests])

    def test_a_tbf_that_fits_is_submitted(self):
        self.start([], routes=board_routes("nucleo-f411re", finished(0)))
        self.service.status_answers = [status_with_preflight()]
        self.app.write_bytes(tab_of({"cortex-m4.tbf": tbf(minimum_ram=64_408, fixed_ram=0x2000_8000)}))
        self.assertEqual(self.run_main(), 0)

    def test_a_header_that_the_action_cannot_read_goes_to_the_pi(self):
        self.start([], routes=board_routes("nucleo-f411re", finished(2, PREFLIGHT_JUNIT)))
        self.service.status_answers = [status_with_preflight()]
        broken = tbf(minimum_ram=200_000, fixed_ram=0x2000_4000, sealed=False)
        self.app.write_bytes(tab_of({"cortex-m4.tbf": broken}))
        self.assertEqual(self.run_main(), 2)
        self.assertIn("POST", [method for method, _path, _credential in self.service.requests])

    def test_expected_exit_2_leaves_the_check_to_the_pi(self):
        self.start([], routes=board_routes("nucleo-f411re", finished(2, PREFLIGHT_JUNIT)))
        self.service.status_answers = [status_with_preflight()]
        os.environ["EXPECTED_EXIT"] = "2"
        self.app.write_bytes(tab_of({"cortex-m4.tbf": tbf(minimum_ram=200_000, fixed_ram=0x2000_4000)}))
        self.assertEqual(self.run_main(), 0)

    def test_a_board_with_no_preflight_object_is_submitted(self):
        self.start([], routes=board_routes("nucleo-f411re", finished(0)))
        self.app.write_bytes(tab_of({"cortex-m4.tbf": tbf(minimum_ram=200_000, fixed_ram=0x2000_4000)}))
        self.assertEqual(self.run_main(), 0)

    def test_a_list_names_each_board_that_does_not_fit(self):
        self.start([])
        self.service.status_answers = [status_with_preflight()]
        os.environ["BOARD"] = "nucleo-f411re, xiao-esp32c3"
        self.app.write_bytes(
            tab_of(
                {
                    "cortex-m4.tbf": tbf(minimum_ram=40_000, fixed_ram=0x2000_4000),
                    "rv32imc.0x42100080.0x3FCA0000.tbf": tbf(minimum_ram=300_000, fixed_ram=0x3FCA_0000),
                }
            )
        )
        self.assertEqual(self.run_main(), submit.DOES_NOT_FIT)
        self.assertIn("nucleo-f411re: cortex-m4.tbf needs 40000 bytes of RAM", self.stdout)
        self.assertIn(
            "xiao-esp32c3: rv32imc.0x42100080.0x3FCA0000.tbf needs 300000 bytes of RAM, an app "
            "linked at 0x3fca0000 has 256448 bytes, and no address on this board has a block",
            self.stdout,
        )
        self.assertEqual(self.service.requests, [("GET", "/v1/status", None)])

    # The start.

    def without_token(self):
        del os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]
        del os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]

    def test_a_pull_request_from_a_fork_gives_a_notice_and_exit_0(self):
        self.start([])
        self.without_token()
        event = self.directory / "event.json"
        event.write_text(json.dumps({"pull_request": {"head": {"repo": {"full_name": "fork/repository"}}}}))
        os.environ.update({"GITHUB_EVENT_NAME": "pull_request", "GITHUB_EVENT_PATH": str(event)})
        self.assertEqual(self.run_main(), 0)
        self.assertIn("::notice::The boards didn't run", self.stdout)
        outputs = self.outputs()
        self.assertEqual(outputs["exit-code"], "")
        self.assertEqual(outputs["exit-codes"], "{}")
        self.assertEqual(self.service.requests, [])

    def test_a_pull_request_from_a_deleted_fork_is_a_fork(self):
        self.start([])
        event = self.directory / "event.json"
        event.write_text(json.dumps({"pull_request": {"head": {"repo": None}}}))
        os.environ.update({"GITHUB_EVENT_NAME": "pull_request", "GITHUB_EVENT_PATH": str(event)})
        self.assertTrue(submit.is_fork_or_dependabot())

    def test_dependabot_gives_a_notice_and_exit_0(self):
        self.start([])
        self.without_token()
        os.environ["GITHUB_ACTOR"] = "dependabot[bot]"
        self.assertEqual(self.run_main(), 0)
        self.assertIn("::notice::The boards didn't run", self.stdout)

    # The wait message.

    def test_a_wait_prints_one_time_then_each_minute(self):
        self.start([refusal(409, "owner_busy")] * 13 + [ACCEPTED, finished(0)])
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.stdout.count("waiting: another job of your account"), 1)
        self.assertEqual(self.stdout.count("still waiting after 1 min"), 1)

    # The end lines and the log groups.

    def timed(self, exit_code, junit=PASS_JUNIT, log=b"text\n"):
        status, answer = finished(exit_code, junit, log)
        answer.update({"started_at": "2026-12-04T10:00:00Z", "ended_at": "2026-12-04T10:00:12Z"})
        return status, answer

    def test_each_board_prints_one_end_line_before_its_log(self):
        self.start(
            [],
            routes={**board_routes("nucleo-f411re", self.timed(0)), **board_routes("xiao-esp32c3", self.timed(0))},
        )
        os.environ["BOARD"] = "nucleo-f411re, xiao-esp32c3"
        self.assertEqual(self.run_main(), 0)
        line = "hilshare: nucleo-f411re: PASS (exit 0) in 12 s"
        self.assertEqual(self.stdout.count(line), 1)
        self.assertLess(self.stdout.index(line), self.stdout.index("::group::nucleo-f411re"))

    BOOT_LOG = b"# hilshare 0.16.0\n\x1eHILSHARE_KERNEL_BOOT version=0.4.1\nHILSHARE_RESULT=PASS\n"

    def test_a_board_that_passed_has_its_log_in_one_closed_group(self):
        self.start([ACCEPTED, finished(0, log=self.BOOT_LOG)])
        self.run_main()
        self.assertIn("::group::nucleo-f411re: PASS (exit 0) (the board log)", self.stdout)
        self.assertEqual(self.stdout.count("::endgroup::"), 1)

    def test_a_failed_board_groups_only_the_lines_before_the_boot_line(self):
        self.start([ACCEPTED, finished(1, FAIL_JUNIT, self.BOOT_LOG)])
        self.run_main()
        self.assertIn("::group::nucleo-f411re: the lines before the kernel boot", self.stdout)
        self.assertLess(self.stdout.index("::endgroup::"), self.stdout.index("␞HILSHARE_KERNEL_BOOT version=0.4.1"))

    def test_a_log_with_no_boot_line_prints_in_full(self):
        self.start([ACCEPTED, finished(10, log=b"text\n")])
        self.run_main()
        self.assertNotIn("::group::", self.stdout)

    # The annotations.

    def test_a_failed_check_gives_its_answer_and_time(self):
        junit = (
            '<?xml version="1.0"?><testsuites><testsuite><testcase name="crc32">'
            '<failure message="the app reported status=FAIL"/>'
            "<system-out>HILSHARE_CHECK name=crc32 status=FAIL answer=414fa338 expected=414fa339 cycles=1298 "
            "us=12.98 overhead_us=15.46 budget_us=15 stack_bytes=512</system-out>"
            "</testcase></testsuite></testsuites>"
        )
        self.start([ACCEPTED, finished(1, junit)])
        self.run_main()
        self.assertIn(
            "::error::check crc32 failed: answer=414fa338 expected=414fa339 us=12.98 budget_us=15", self.stdout
        )

    # The summary of a list.

    def two_boards(self, first, second):
        self.start([], routes={**board_routes("nucleo-f411re", first), **board_routes("xiao-esp32c3", second)})
        os.environ["BOARD"] = "nucleo-f411re, xiao-esp32c3"

    def test_a_list_gives_one_closed_block_for_each_board_that_passed(self):
        self.two_boards(finished(0), finished(0))
        self.assertEqual(self.run_main(), 0)
        summary = self.summary()
        self.assertEqual(summary.count("<details><summary><strong>"), 2)
        self.assertNotIn("<details open>", summary)
        self.assertEqual(summary.count("[Board status]"), 1)
        self.assertIn("### HILShare (my-app): all 2 boards passed", summary)

    def test_a_failed_board_has_an_open_block(self):
        self.two_boards(finished(1, FAIL_JUNIT), finished(0))
        self.assertEqual(self.run_main(), 1)
        self.assertIn("<details open><summary><strong>nucleo-f411re</strong>: FAIL (exit 1)", self.summary())

    def test_one_board_gives_the_table_and_a_closed_block(self):
        self.start([ACCEPTED, finished(0, self.junit_with(("crc32", "12.95")))])
        self.assertEqual(self.run_main(), 0)
        summary = self.summary()
        self.assertIn("| Check | nucleo\\-f411re |\n|---|---|\n| crc32 | 12.95 µs |\n", summary)
        self.assertIn("<details><summary><strong>nucleo-f411re</strong>: PASS (exit 0)</summary>", summary)
        self.assertLess(summary.index("| crc32 |"), summary.index("<details>"))

    def test_a_failed_board_alone_has_an_open_block(self):
        self.start([ACCEPTED, finished(1, FAIL_JUNIT)])
        self.assertEqual(self.run_main(), 1)
        self.assertIn("<details open><summary><strong>nucleo-f411re</strong>: FAIL (exit 1)", self.summary())

    def test_the_summary_ends_with_one_status_link(self):
        self.start([ACCEPTED, finished(0)])
        self.run_main()
        self.assertTrue(self.summary().endswith(f"[Board status]({self.service.url()})\n"), self.summary())

    def test_a_list_counts_the_boards_that_could_not_run(self):
        self.start(
            [],
            routes={**board_routes("nucleo-f411re", finished(0)), "xiao-esp32c3": [refusal(503, "board_offline")]},
        )
        os.environ.update({"BOARD": "nucleo-f411re, xiao-esp32c3", "SERVICE_FAILURE": "warn"})
        self.assertEqual(self.run_main(), 0)
        self.assertIn("### HILShare (my-app): 1 of 2 boards passed, 1 couldn't run\n", self.summary())

    @staticmethod
    def junit_with(*checks):
        """A JUnit file of (name, us) or (name, us, budget_us, failed) checks."""
        cases = ""
        for check in checks:
            name, us = check[:2]
            budget = f" budget_us={check[2]}" if len(check) > 2 else ""
            failure = '<failure message="over budget"/>' if len(check) > 3 and check[3] else ""
            cases += (
                f'<testcase name="{name}">{failure}<system-out>HILSHARE_CHECK name=x status=PASS '
                f"us={us}{budget}</system-out></testcase>"
            )
        return f'<?xml version="1.0"?><testsuites><testsuite>{cases}</testsuite></testsuites>'

    def test_a_list_gives_a_cross_board_table(self):
        self.two_boards(finished(0, self.junit_with(("crc32", "12.95"))), finished(0, self.junit_with(("crc32", "31.13"))))
        self.assertEqual(self.run_main(), 0)
        self.assertIn("| crc32 | 12.95 µs | 31.13 µs |", self.summary())

    def test_a_failed_check_shows_its_own_budget(self):
        table = submit.cross_board_table(["a"], {"a": self.junit_with(("crc32", "23.64", "10", True))})
        self.assertIn("| crc32 | **FAIL** 23.64 µs > 10 µs budget |", table)

    def test_a_name_on_two_lines_gives_two_rows(self):
        table = submit.cross_board_table(
            ["a"], {"a": self.junit_with(("crc32", "1.50", "1", True), ("crc32", "2.00"))}
        )
        self.assertIn("| crc32 | **FAIL** 1.50 µs > 1 µs budget |\n| crc32 (2) | 2.00 µs |", table)

    def test_a_cell_names_a_wrong_answer(self):
        self.assertEqual(submit.table_cell(("fail", "12.90", "40", True)), "**FAIL** wrong answer (12.90 µs)")
        self.assertEqual(submit.table_cell(("fail", None, None, True)), "**FAIL** wrong answer")

    def test_a_cell_names_a_missed_budget(self):
        self.assertEqual(submit.table_cell(("fail", "45.10", "40", False)), "**FAIL** 45.10 µs > 40 µs budget")

    def test_a_cell_names_both(self):
        self.assertEqual(
            submit.table_cell(("fail", "45.10", "40", True)), "**FAIL** wrong answer, 45.10 µs > 40 µs budget"
        )

    def test_a_cell_with_neither(self):
        self.assertEqual(submit.table_cell(("fail", "12.90", "40", False)), "**FAIL** 12.90 µs")
        self.assertEqual(submit.table_cell(("fail", None, None, False)), "**FAIL**")

    def test_check_results_reads_a_wrong_answer(self):
        junit = (
            '<?xml version="1.0"?><testsuites><testsuite><testcase name="crc32">'
            '<failure message="the app reported status=FAIL"/>'
            "<system-out>HILSHARE_CHECK name=crc32 status=FAIL answer=deadbeef expected=414fa339 us=12.90 "
            "budget_us=40</system-out></testcase></testsuite></testsuites>"
        )
        self.assertEqual(submit.check_results(junit), [(("crc32", 1), ("fail", "12.90", "40", True))])

    def test_the_heading_names_the_app(self):
        self.assertEqual(submit.heading("tab/my-app.tab"), "HILShare (my-app)")
        self.assertEqual(submit.heading(""), "HILShare")
        self.assertEqual(submit.heading("tab/a b*.tab"), "HILShare (a-b-)")

    def test_one_board_links_its_job(self):
        self.start([ACCEPTED, finished(0)])
        self.run_main()
        self.assertIn(f'Job <a href="{self.service.url()}/#job-{JOB_ID[:8]}">{JOB_ID[:8]}</a>.', self.summary())

    def test_each_board_links_its_job(self):
        self.two_boards(finished(0), finished(0))
        self.run_main()
        self.assertEqual(self.summary().count(f' · job <a href="{self.service.url()}/#job-'), 2)

    def test_a_check_missing_on_a_board_gives_a_dash(self):
        table = submit.cross_board_table(
            ["a", "b"], {"a": self.junit_with(("crc32", "1.00")), "b": self.junit_with(("sort", "2.00"))}
        )
        self.assertIn("| crc32 | 1.00 µs | - |", table)

    def test_a_us_that_is_not_a_number_gives_only_the_status(self):
        table = submit.cross_board_table(["a"], {"a": self.junit_with(("crc32", "abc"))})
        self.assertIn("| crc32 | pass |", table)

    def test_a_check_name_cannot_add_markdown_to_the_table(self):
        text = submit.table_text("[x](http://a) | `b`")
        for character in "[(|`":
            for index, found in enumerate(text):
                if found == character:
                    self.assertEqual(text[index - 1], "\\", text)

    def test_an_apostrophe_stays_an_entity(self):
        self.assertEqual(submit.table_text("it's"), "it&#x27;s")

    def test_a_check_name_cannot_add_html_to_the_table(self):
        junit = '<?xml version="1.0"?><testsuites><testsuite><testcase name="&lt;b&gt;|x"/></testsuite></testsuites>'
        self.assertIn("| &lt;b&gt;\\|x |", submit.cross_board_table(["a"], {"a": junit}))

    # The remaining runs.

    def accepted_with(self, count):
        status, answer = ACCEPTED
        return status, {**answer, "submissions_remaining": count}

    def test_the_step_gives_the_runs_left_today(self):
        self.start([self.accepted_with(52), finished(0)])
        self.assertEqual(self.run_main(), 0)
        self.assertIn("hilshare: 52 of 60 runs left today.", self.stdout)
        self.assertIn("52 of 60 runs left today.", self.summary())

    def test_ten_runs_left_gives_a_notice(self):
        self.start([self.accepted_with(10), finished(0)])
        self.run_main()
        self.assertIn("::notice::10 of 60 runs left today.", self.stdout)

    def test_an_answer_with_no_count_gives_no_line(self):
        self.start([ACCEPTED, finished(0)])
        self.run_main()
        self.assertNotIn("runs left today", self.summary())

    # The kernel-change line and the share line.

    def test_each_board_passed_gives_the_share_line(self):
        self.two_boards(finished(0), finished(0))
        self.run_main()
        summary = self.summary()
        self.assertIn("All 2 boards passed. If HILShare helped you", summary)
        self.assertIn("[Show and tell](https://github.com/hilshare/show-and-tell)", summary)
        self.assertEqual(summary.count("img.shields.io/badge/tested_on-HILShare"), 1)

    def test_the_share_line_comes_once_in_a_job(self):
        self.start([])
        self.assertIn("If HILShare helped you", submit.share_lines(2))
        self.assertEqual(submit.share_lines(2), "")

    def test_a_failed_board_gives_no_share_line(self):
        self.two_boards(finished(1, FAIL_JUNIT), finished(0))
        self.run_main()
        self.assertNotIn("If HILShare helped you", self.summary())

    def test_exit_1_soon_after_a_kernel_change_gives_the_kernel_line(self):
        self.start([ACCEPTED, finished(1, FAIL_JUNIT)])
        os.environ["BOARD"] = "nucleo-h753zi"
        self.app.write_bytes(tab_with("cortex-m7.tbf"))
        with mock.patch.object(submit, "today", return_value=date.fromisoformat(submit.KERNEL_CHANGE_DATE) + timedelta(days=5)):
            self.run_main()
        self.assertIn(
            f"the kernel of nucleo-h753zi to {submit.KERNEL_CHANGE_VERSION} on {submit.KERNEL_CHANGE_DATE}",
            self.summary(),
        )

    def test_the_kernel_line_joins_the_boards_with_commas_and_and(self):
        with mock.patch.object(submit, "today", return_value=date.fromisoformat(submit.KERNEL_CHANGE_DATE)):
            line = submit.kernel_change_line({"nucleo-f411re": 1, "xiao-esp32c3": 1, "nucleo-h753zi": 1})
        self.assertIn("the kernel of nucleo-f411re, xiao-esp32c3 and nucleo-h753zi to", line)
        self.assertEqual(submit.joined_with_and(["a", "b"]), "a and b")
        self.assertEqual(submit.joined_with_and(["a"]), "a")

    def test_exit_1_on_a_board_without_the_kernel_change_gives_no_kernel_line(self):
        self.start([ACCEPTED, finished(1, FAIL_JUNIT)])
        with (
            mock.patch.object(submit, "today", return_value=date.fromisoformat(submit.KERNEL_CHANGE_DATE) + timedelta(days=5)),
            mock.patch.object(submit, "KERNEL_CHANGE_BOARDS", ("nucleo-h753zi",)),
        ):
            self.run_main()
        self.assertNotIn("Heads up", self.summary())

    def test_exit_1_long_after_a_kernel_change_gives_no_kernel_line(self):
        self.start([ACCEPTED, finished(1, FAIL_JUNIT)])
        os.environ["BOARD"] = "nucleo-h753zi"
        self.app.write_bytes(tab_with("cortex-m7.tbf"))
        with mock.patch.object(submit, "today", return_value=date.fromisoformat(submit.KERNEL_CHANGE_DATE) + timedelta(days=submit.KERNEL_CHANGE_DAYS + 1)):
            self.run_main()
        self.assertNotIn("Heads up", self.summary())

    # The input service-failure.

    def test_warn_turns_an_offline_board_into_a_warning_at_once(self):
        self.start([refusal(503, "board_offline")] * 10)
        os.environ["SERVICE_FAILURE"] = "warn"
        self.assertEqual(self.run_main(), 0)
        self.assertIn("::warning::", self.stdout)
        self.assertNotIn(submit.SUBMIT_AGAIN_WAIT_SECONDS, self.clock.sleeps)
        self.assertEqual(self.outputs()["exit-code"], "21")

    def test_warn_keeps_a_failed_check_red_beside_an_offline_board(self):
        self.start(
            [],
            routes={**board_routes("nucleo-f411re", finished(1, FAIL_JUNIT)), "xiao-esp32c3": [refusal(503, "board_offline")]},
        )
        os.environ.update({"BOARD": "nucleo-f411re, xiao-esp32c3", "SERVICE_FAILURE": "warn"})
        self.assertEqual(self.run_main(), 1)
        self.assertIn("::warning::xiao-esp32c3: no result because of a problem on my side (exit 21)", self.stdout)
        self.assertEqual(self.outputs()["exit-codes"], '{"nucleo-f411re":1,"xiao-esp32c3":21}')

    def test_warn_turns_a_fault_of_the_host_into_a_warning(self):
        self.start([ACCEPTED, finished(4)])
        os.environ["SERVICE_FAILURE"] = "warn"
        self.assertEqual(self.run_main(), 0)
        self.assertIn("::warning::nucleo-f411re: no result because of a problem on my side (exit 4)", self.stdout)
        self.assertNotIn("::error::", self.stdout)
        self.assertEqual(self.outputs()["exit-code"], "4")

    def test_warn_on_the_daily_limit_names_no_problem_on_my_side(self):
        self.start([refusal(429, "daily_limit")])
        os.environ["SERVICE_FAILURE"] = "warn"
        self.assertEqual(self.run_main(), 0)
        self.assertIn("::warning::nucleo-f411re: no result (exit 29): your account used all 60 runs", self.stdout)
        self.assertNotIn("problem on my side", self.stdout)

    def test_fail_is_the_default(self):
        self.start([refusal(503, "board_paused")])
        del os.environ["SERVICE_FAILURE"]
        self.assertEqual(self.run_main(), submit.BOARD_NOT_AVAILABLE)
        self.assertNotIn("::warning::", self.stdout)

    def test_an_incorrect_service_failure_is_exit_27(self):
        self.start([])
        os.environ["SERVICE_FAILURE"] = "ignore"
        self.assertEqual(self.run_main(), submit.WORKFLOW_INCORRECT)
        self.assertEqual(self.service.requests, [])

    def test_an_output_value_cannot_add_an_output(self):
        self.start([])
        submit.write_output("job-id", "first\nexit-code=0")
        self.assertEqual(self.outputs(), {"job-id": "first\nexit-code=0"})
        self.assertTrue((self.directory / "output").read_text().startswith("job-id<<ghadelimiter_"))

    def test_an_output_value_with_its_delimiter_is_refused(self):
        self.start([])
        fixed = uuid.UUID(int=1)
        with mock.patch.object(submit.uuid, "uuid4", return_value=fixed):
            with self.assertRaises(ValueError):
                submit.write_output("job-id", f"ghadelimiter_{fixed.hex}")
        self.assertFalse((self.directory / "output").exists())

    def test_a_redirect_is_not_followed(self):
        self.start([(302, {"error": "moved"})] * submit.SUBMIT_ATTEMPTS)
        self.assertEqual(self.run_main(), submit.SERVICE_NOT_AVAILABLE)
        self.assertEqual(
            [request[1] for request in self.service.requests],
            ["/v1/status"] + ["/v1/jobs?board=nucleo-f411re"] * submit.SUBMIT_ATTEMPTS,
        )
        self.assertIn("a redirect, which this action does not follow", self.stdout)

    def test_an_answer_above_the_limit_is_exit_26(self):
        self.start([ACCEPTED] * submit.SUBMIT_ATTEMPTS)
        with mock.patch.object(submit, "ANSWER_LIMIT_BYTES", 64):
            self.assertEqual(self.run_main(), submit.SERVICE_NOT_AVAILABLE)
        self.assertEqual(len(self.service.requests), submit.SUBMIT_ATTEMPTS)
        self.assertIn("the answer is above 64 bytes", self.stdout)

    def test_a_tab_above_the_limit_is_exit_22_with_no_request(self):
        self.start([])
        self.app.write_bytes(bytes(submit.TAB_LIMIT_BYTES + 1))
        self.assertEqual(self.run_main(), submit.REFUSED)
        self.assertEqual(self.service.requests, [])
        self.assertIn(f"over {submit.TAB_LIMIT_BYTES} bytes", self.stdout)

    def test_a_tab_at_the_limit_is_sent(self):
        self.start([ACCEPTED, finished(0)])
        tab = tab_with("cortex-m4.tbf")
        self.app.write_bytes(tab + bytes(submit.TAB_LIMIT_BYTES - len(tab)))
        self.assertEqual(self.run_main(), 0)

    def test_all_with_a_compressed_tab_is_a_workflow_error(self):
        self.start([])
        self.app.write_bytes(gzip.compress(tab_with("cortex-m4.tbf")))
        with mock.patch.dict(os.environ, {"BOARD": "all"}):
            self.assertEqual(self.run_main(), submit.WORKFLOW_INCORRECT)
        self.assertIn("your app file isn't a TAB", self.stdout)
        self.assertEqual(self.service.requests, [])

    def test_a_summary_within_its_share_does_not_change(self):
        self.assertEqual(submit.within_share("| a |\n| b |", 11), "| a |\n| b |")

    def test_a_summary_above_its_share_keeps_whole_lines_and_a_note(self):
        lines = [f"| row {index:03} | é |" for index in range(200)]
        kept = submit.within_share("\n".join(lines), 1000)
        self.assertLessEqual(len(kept.encode("utf-8")), 1000)
        text, note = kept.split("\n\n", 1)
        self.assertEqual(text.splitlines(), lines[: len(text.splitlines())])
        self.assertGreater(len(text.splitlines()), 0)
        self.assertEqual(note, "The summary stops here, at its limit of 1000 bytes. The artifact has the full log and the JUnit file.")

    def test_a_list_divides_the_summary_between_the_boards(self):
        long_summary = "\n".join(f"| row {index:04} |" for index in range(1000))
        answers = {}
        for board in ("nucleo-f411re", "xiao-esp32c3"):
            status, answer = finished(0)
            answer["result"]["summary"] = long_summary
            answers[board] = (status, answer)
        self.start(
            [],
            routes={
                **board_routes("nucleo-f411re", answers["nucleo-f411re"]),
                **board_routes("xiao-esp32c3", answers["xiao-esp32c3"]),
            },
        )
        with mock.patch.object(submit, "SUMMARY_LIMIT_BYTES", 4000), mock.patch.object(
            submit, "TABLE_LIMIT_BYTES", 0
        ), mock.patch.dict(
            os.environ, {"BOARD": "nucleo-f411re, xiao-esp32c3"}
        ):
            self.assertEqual(self.run_main(), 0)
        summary = self.summary()
        self.assertEqual(summary.count("at its limit of 2000 bytes"), 2)
        self.assertLess(len(summary.encode("utf-8")), 4000 + 2 * 1000)


class TbfFilesTests(unittest.TestCase):
    def assert_workflow_incorrect(self, tab):
        with self.assertRaises(submit.Ended) as raised:
            submit.tbf_files(tab)
        self.assertEqual(raised.exception.code, submit.WORKFLOW_INCORRECT)

    def test_a_tbf_name_two_times_is_refused(self):
        self.assert_workflow_incorrect(tab_with("cortex-m4.tbf", "cortex-m4.tbf"))

    def test_a_symbolic_link_is_refused(self):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            information = tarfile.TarInfo("cortex-m4.tbf")
            information.type = tarfile.SYMTYPE
            information.linkname = "/etc/passwd"
            archive.addfile(information)
        self.assert_workflow_incorrect(buffer.getvalue())

    def test_a_member_above_the_limit_is_refused(self):
        self.assert_workflow_incorrect(tab_of({"cortex-m4.tbf": bytes(submit.TAB_LIMIT_BYTES + 1)}))


class RamRefusalTests(unittest.TestCase):
    """The cases of the tests of `check_ram` in src/preflight.rs of the harness."""

    def test_a_fixed_address_outside_the_app_ram_is_refused(self):
        for fixed in (0x2000_0000, 0x2002_0000):
            self.assertTrue(
                submit.ram_refusal(4096, fixed, F411_PREFLIGHT).startswith(
                    f"is linked to use RAM from {fixed:#010x}, and the app RAM of the board is "
                    "0x20004000 to 0x20020000"
                )
            )

    def test_a_fixed_address_that_starts_a_block_passes(self):
        for fixed, minimum_ram in ((0x2000_4000, 31_640), (0x2000_8000, 64_408), (0x2001_0000, 64_408), (0x2000_6000, 15_256)):
            self.assertIsNone(submit.ram_refusal(minimum_ram, fixed, F411_PREFLIGHT))

    def test_an_app_above_its_block_is_told_the_next_address(self):
        self.assertIn(
            "an app linked at 0x20004000 has 31640 bytes: link the app RAM at 0x20008000",
            submit.ram_refusal(31_641, 0x2000_4000, F411_PREFLIGHT),
        )

    def test_an_address_that_starts_no_block_is_told_the_first_address(self):
        self.assertIn(
            "an app linked at 0x20004100 has 0 bytes: link the app RAM at 0x20004000",
            submit.ram_refusal(4096, 0x2000_4100, F411_PREFLIGHT),
        )

    def test_an_app_above_the_largest_block_has_no_better_address(self):
        self.assertIn(
            "an app linked at 0x20008000 has 64408 bytes, and no address on this board has a block",
            submit.ram_refusal(64_409, 0x2000_8000, F411_PREFLIGHT),
        )

    def test_a_position_independent_app_has_the_largest_block_of_the_board(self):
        self.assertIsNone(submit.ram_refusal(64_408, None, F411_PREFLIGHT))
        self.assertEqual(
            submit.ram_refusal(64_409, None, F411_PREFLIGHT),
            "needs 64409 bytes of RAM, and an app on this board has at most 64408 bytes: make "
            "the stack, the heap or the static data smaller",
        )

    def test_a_tor_pmp_block_runs_from_its_start_to_the_end_of_the_app_ram(self):
        app_ram_end = XIAO_PREFLIGHT["app_ram_start"] + XIAO_PREFLIGHT["app_ram_size"]
        for start in (0x3FCA_0000, 0x3FCB_0004):
            limit = app_ram_end - start - XIAO_PREFLIGHT["kernel_ram_bytes"]
            self.assertIsNone(submit.ram_refusal(limit, start, XIAO_PREFLIGHT))
            text = submit.ram_refusal(limit + 1, start, XIAO_PREFLIGHT)
            self.assertIn(f"has {limit} bytes", text)
            if start == 0x3FCA_0000:
                self.assertIn("no address on this board has a block", text)
            else:
                self.assertIn("link the app RAM at 0x3fca0000", text)

    def test_a_tor_pmp_refuses_a_start_that_is_not_a_multiple_of_4(self):
        self.assertIn(
            "an app linked at 0x3fca0002 has 0 bytes: link the app RAM at 0x3fca0000",
            submit.ram_refusal(4096, 0x3FCA_0002, XIAO_PREFLIGHT),
        )

    def test_an_armv8_m_mpu_block_runs_from_its_start_to_the_end_of_the_app_ram(self):
        app_ram_end = PICO_PREFLIGHT["app_ram_start"] + PICO_PREFLIGHT["app_ram_size"]
        for start in (0x2000_8000, 0x2001_0020):
            size = app_ram_end - start
            limit = size - size % 32 - PICO_PREFLIGHT["kernel_ram_bytes"]
            self.assertIsNone(submit.ram_refusal(limit, start, PICO_PREFLIGHT))
            self.assertIn(f"has {limit} bytes", submit.ram_refusal(limit + 1, start, PICO_PREFLIGHT))


if __name__ == "__main__":
    unittest.main()
