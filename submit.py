#!/usr/bin/env python3
"""Submits a TAB to the HILShare service, follows the job and reports the run.

README.md has the exit codes.
"""

import base64
import html
import io
import json
import math
import os
import re
import secrets
import signal
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ElementTree
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from pathlib import Path
from time import monotonic, sleep

SERVICE_URL = "https://hilshare.dev"
OIDC_AUDIENCE = "hilshare"
# Cloudflare can refuse the default User-Agent of urllib.
USER_AGENT = "hilshare-action/1"
README_URL = "https://github.com/hilshare/action#exit-codes"
SHOW_AND_TELL_URL = "https://github.com/orgs/hilshare/discussions/categories/show-and-tell"
BADGE_MARKDOWN = (
    "[![Tested on HILShare](https://img.shields.io/badge/tested_on-HILShare-2457c5)]"
    "(https://hilshare.dev)"
)
# The submissions of an owner in a UTC day. The service gives the rest in each 201 answer.
DAILY_LIMIT_RUNS = 60
# At this count or fewer, the step gives a notice.
LOW_RUNS_COUNT = 10
WAIT_MESSAGE_INTERVAL_SECONDS = 60
# The last kernel change of the boards. Each kernel release note changes these three values.
KERNEL_CHANGE_VERSION = "0.4.1"
KERNEL_CHANGE_DATE = "2026-12-03"
KERNEL_CHANGE_URL = "https://github.com/hilshare/action/releases/tag/v1.4.1"
KERNEL_CHANGE_DAYS = 14

# From the start of the step, in the queue and on owner_busy.
WAIT_LIMIT_SECONDS = 3600
# An outage of a host and a full queue often end soon, so a refusal waits this long.
BOARD_WAIT_LIMIT_SECONDS = 600
SUBMIT_AGAIN_WAIT_SECONDS = 10
SUBMIT_ATTEMPTS = 3
SUBMIT_RETRY_WAIT_SECONDS = 30
SUBMIT_TIMEOUT_SECONDS = 60
# The service expires a queued job after 180 s with no status request.
POLL_ATTEMPTS = 6
POLL_RETRY_WAIT_SECONDS = 15
POLL_TIMEOUT_SECONDS = 30
# The service ends a running job within 660 s: 600 s and one cron minute.
RUNNING_LIMIT_SECONDS = 720
# The runner sends SIGTERM 7.5 s after SIGINT.
CANCEL_TIMEOUT_SECONDS = 5
# The largest answer is a finished job: a log of 1048576 bytes in base64 and a JUnit file and a
# summary of 1048576 bytes each. JSON escapes can make a control byte six bytes.
ANSWER_LIMIT_BYTES = 16777216
# The service refuses a larger TAB.
TAB_LIMIT_BYTES = 1048576
# GitHub refuses a step summary above 1 MiB. The lines outside the summaries of the boards are
# below 1 KB for each board.
SUMMARY_LIMIT_BYTES = 1000000
# The cross-board table takes this part of SUMMARY_LIMIT_BYTES. The boards share the rest.
TABLE_LIMIT_BYTES = 200000
# The main thread checks the threads of a list at this interval. A signal reaches only the main
# thread, and a signal in Thread.join() can mark a thread that runs as stopped (bpo-45274).
THREAD_CHECK_SECONDS = 0.1

HIGHEST_HARNESS_CODE = 11
QUEUE_FULL = 20
BOARD_NOT_AVAILABLE = 21
REFUSED = 22
HOST_LOST = 23
WAIT_LIMIT = 24
JOB_ENDED_WITH_NO_RESULT = 25
SERVICE_NOT_AVAILABLE = 26
WORKFLOW_INCORRECT = 27
UNEXPECTED_PASS = 28
DAILY_LIMIT = 29
# The exit codes that do not come from the app. `service-failure: warn` turns them into a warning.
SERVICE_FAILURE_CODES = {20, 21, 23, 24, 25, 26, 29}
# A plain meaning of each exit code of the harness.
EXIT_MEANINGS = {
    0: "pass",
    1: "a check failed",
    2: "the app file does not fit the board",
    3: "the console of the board failed",
    4: "the install on the board failed",
    5: "the app did not start",
    6: "the app did not finish",
    7: "the app printed a line that HILShare cannot read",
    8: "no attempt gave a result",
    9: "the app crashed",
    10: "the board has the wrong kernel",
    11: "the kernel crashed",
}

JOB_KEYS = ("job_id", "job_token", "poll_after_seconds")
# fullmatch, not `$`: `$` also matches before a final newline.
JOB_ID = re.compile("[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
BOARD_ERRORS = {"board_offline", "board_missing", "board_paused"}
WAIT_ERRORS = {"board_offline", "board_missing", "queue_full"}
TRANSIENT_ERRORS = {"key_set_unavailable", "account_lookup_failed", "internal_error"}
WAIT_TEXTS = {
    "owner_busy": "another job of this account is on {board} or in its queue, and the service runs one at a time",
    "board_offline": "{board} is offline (the Pi can be off); this step tries again for up to 10 minutes",
    "board_missing": "the host cannot see {board}; this step tries again for up to 10 minutes",
    "queue_full": "the queue of {board} is full; this step tries again for up to 10 minutes",
}
FORK_NOTICE = (
    "No board run here: GitHub does not let a pull request from a fork or from Dependabot use "
    "the boards. The boards run after the merge."
)
# The kernel boot line, as printable() shows it.
BOOT_MARKER = "␞HILSHARE_KERNEL_BOOT"
US_VALUE = re.compile(r"[0-9]+(\.[0-9]+)?")
MARKS = {"pass": "✅", "fail": "❌", "skip": "⏭️"}
LIMIT_FACTOR = Decimal("1.1")

CONTROL_CHARACTERS = re.compile("[\x00-\x08\x0b-\x1f\x7f]")
ALL_BOARDS = "all"
BOARD_SEPARATOR = re.compile(r"[\s,]+")
# Each board of a list has its own thread, and each line goes out whole.
PRINT_LOCK = threading.Lock()


class Ended(Exception):
    """The action ends with an exit code of its own and a sentence."""

    def __init__(self, code, sentence):
        super().__init__(sentence)
        self.code = code
        self.sentence = sentence


class Unavailable(Exception):
    """No answer in the form of the API: a network failure, or a body that is not JSON."""


class Cancelled(Exception):
    """The runner sent a signal, because the workflow was cancelled."""


def raise_cancelled(_signal_number, _frame):
    raise Cancelled


def say(text):
    with PRINT_LOCK:
        print(f"hilshare: {text}")


def escape_data(text):
    """The escapes of a workflow command value."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def annotate(text):
    print(f"::error::{escape_data(text)}")


def write_output(name, value):
    """`name<<delimiter`, the value, then the delimiter. A random delimiter keeps a value from
    adding an output of its own."""
    delimiter = f"ghadelimiter_{uuid.uuid4().hex}"
    text = str(value)
    if delimiter in text:
        raise ValueError(f"the value of output {name} contains its delimiter")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"{name}<<{delimiter}\n{text}\n{delimiter}\n")


def write_summary(text):
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(f"{text}\n")


class RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """urllib sends the Authorization header to the URL of a redirect, so a redirect fails."""

    def redirect_request(self, request, file, code, message, headers, new_url):
        file.close()
        raise Unavailable(f"HTTP {code}: a redirect, which this action does not follow")


OPENER = urllib.request.build_opener(RefuseRedirect)


def read_answer(response):
    """The body of an answer, at most ANSWER_LIMIT_BYTES."""
    text = response.read(ANSWER_LIMIT_BYTES + 1)
    if len(text) > ANSWER_LIMIT_BYTES:
        raise Unavailable(f"the answer is above {ANSWER_LIMIT_BYTES} bytes")
    return text


def send(method, url, credential=None, body=None, timeout_seconds=POLL_TIMEOUT_SECONDS):
    """One request: the HTTP status and the JSON object of the answer. A request with no
    credential sends no Authorization header."""
    headers = {"User-Agent": USER_AGENT}
    if credential is not None:
        headers["Authorization"] = f"Bearer {credential}"
    if body is not None:
        headers["Content-Type"] = "application/octet-stream"
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        try:
            with OPENER.open(request, timeout=timeout_seconds) as response:
                status, text = response.status, read_answer(response)
        except urllib.error.HTTPError as error:
            status, text = error.code, read_answer(error)
    except (OSError, HTTPException) as error:
        raise Unavailable(str(error)) from error
    try:
        answer = json.loads(text)
    except ValueError as error:
        raise Unavailable(f"HTTP {status} with a body that is not JSON") from error
    if not isinstance(answer, dict):
        raise Unavailable(f"HTTP {status} with a body that is not an object")
    return status, answer


NO_TOKEN_SENTENCE = (
    "this job cannot get a sign-in token from GitHub; add `permissions: id-token: write` to the job"
)


def has_token_request():
    return bool(os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")) and bool(
        os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    )


def is_fork_or_dependabot():
    """GitHub gives no OIDC token to a pull request from a fork or to a run of Dependabot."""
    if os.environ.get("GITHUB_ACTOR") == "dependabot[bot]":
        return True
    if os.environ.get("GITHUB_EVENT_NAME") not in (
        "pull_request",
        "pull_request_review",
        "pull_request_review_comment",
    ):
        return False
    try:
        with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as event_file:
            event = json.load(event_file)
        head = event["pull_request"]["head"]["repo"]["full_name"]
    except (KeyError, OSError, TypeError, ValueError):
        return False
    return head != os.environ.get("GITHUB_REPOSITORY")


def oidc_token():
    """A new token: the service accepts each token one time, and a refusal also uses it."""
    if not has_token_request():
        raise Ended(WORKFLOW_INCORRECT, NO_TOKEN_SENTENCE)
    url = os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]
    request_token = os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]
    status, answer = send("GET", f"{url}&audience={OIDC_AUDIENCE}", request_token)
    if status != 200 or not answer.get("value"):
        raise Unavailable(f"GitHub did not give a sign-in token (HTTP {status})")
    return answer["value"]


def refusal_ended(error, message, board, waited):
    """The Ended of a refusal that this step does not wait on. `waited`: the step waited the
    board wait limit."""
    minutes = BOARD_WAIT_LIMIT_SECONDS // 60
    if error == "queue_full":
        return Ended(QUEUE_FULL, f"the queue of {board} stayed full for {minutes} minutes. Run the job again later")
    if error == "board_offline":
        state = f"stayed offline for {minutes} minutes" if waited else "is offline"
        return Ended(
            BOARD_NOT_AVAILABLE,
            f"{board} {state}. The Pi can be off; {SERVICE_URL} shows the boards. Run the job again later",
        )
    if error == "board_missing":
        seen = f"could not see {board} for {minutes} minutes" if waited else f"cannot see {board}"
        return Ended(BOARD_NOT_AVAILABLE, f"the host {seen}. Run the job again later")
    if error == "board_paused":
        return Ended(
            BOARD_NOT_AVAILABLE,
            f"{board} is paused after a kernel crash, until I look at it. {SERVICE_URL} shows the boards",
        )
    if error == "daily_limit":
        return Ended(
            DAILY_LIMIT,
            f"this account used its {DAILY_LIMIT_RUNS} runs of today. The count starts again at 00:00 UTC",
        )
    return Ended(REFUSED, f"the service did not accept the job ({error}): {message}")


def submit(tab, board, deadline, prefix="", warn=False, remaining=None):
    """The job that the service accepted. Waits on owner_busy until `deadline`. `remaining` gets
    the `submissions_remaining` of the answer."""
    url = f"{SERVICE_URL}/v1/jobs?board={urllib.parse.quote(board, safe='')}"
    board_deadline = monotonic() + BOARD_WAIT_LIMIT_SECONDS
    attempts = 0
    wait_error = wait_started = wait_said = None
    while True:
        attempts += 1
        try:
            status, answer = send("POST", url, oidc_token(), tab, SUBMIT_TIMEOUT_SECONDS)
            error = answer.get("error")
            if status == 201 and all(answer.get(key) for key in JOB_KEYS):
                if not isinstance(answer["job_id"], str) or not JOB_ID.fullmatch(answer["job_id"]):
                    raise Ended(SERVICE_NOT_AVAILABLE, "the service gave a job ID that is not valid")
                count = answer.get("submissions_remaining")
                if remaining is not None and isinstance(count, int) and not isinstance(count, bool):
                    remaining.append(count)
                return answer
            message = answer.get("message", "the answer has no sentence")
            if error == "owner_busy":
                if monotonic() + SUBMIT_AGAIN_WAIT_SECONDS >= deadline:
                    raise Ended(
                        WAIT_LIMIT,
                        f"another job of this account held {board} for {WAIT_LIMIT_SECONDS // 60} "
                        "minutes, so this step stopped waiting",
                    )
                waiting = True
            else:
                waiting = (
                    error in WAIT_ERRORS
                    and (error == "queue_full" or not warn)
                    and monotonic() + SUBMIT_AGAIN_WAIT_SECONDS < board_deadline
                )
            if waiting:
                text = WAIT_TEXTS[error].format(board=board)
                if error != wait_error:
                    wait_error, wait_started, wait_said = error, monotonic(), monotonic()
                    say(f"{prefix}waiting: {text}")
                elif monotonic() - wait_said >= WAIT_MESSAGE_INTERVAL_SECONDS:
                    wait_said = monotonic()
                    say(f"{prefix}still waiting after {int((monotonic() - wait_started) // 60)} min: {text}")
                sleep(SUBMIT_AGAIN_WAIT_SECONDS)
                attempts = 0
                continue
            if error is None or error in TRANSIENT_ERRORS or (status >= 500 and error not in WAIT_ERRORS | BOARD_ERRORS):
                raise Unavailable(f"HTTP {status}: {message}")
            raise refusal_ended(error, message, board, waited=error == wait_error)
        except Unavailable as failure:
            if attempts >= SUBMIT_ATTEMPTS:
                raise Ended(
                    SERVICE_NOT_AVAILABLE,
                    f"the service did not answer after {attempts} tries ({failure}). Run the job again later",
                ) from failure
            say(
                f"{prefix}try {attempts} did not reach the service ({failure}); this step tries again "
                f"in {SUBMIT_RETRY_WAIT_SECONDS} s"
            )
            sleep(SUBMIT_RETRY_WAIT_SECONDS)


def job_url(job):
    return f"{SERVICE_URL}/v1/jobs/{job['job_id']}"


def cancel(job):
    """Cancels a queued job. False when the job is on the board. With no answer, the service
    expires the job after 180 s."""
    try:
        status, answer = send(
            "DELETE", job_url(job), job["job_token"], timeout_seconds=CANCEL_TIMEOUT_SECONDS
        )
    except Unavailable as failure:
        say(f"the service did not answer the cancel ({failure}); it removes the job in 3 minutes")
        return True
    return not (status == 409 and answer.get("error") == "job_running")


def follow(job, deadline, prefix=""):
    """The answer of the service for the job in a final state."""
    short_id = job["job_id"][:8]
    wait_seconds = job["poll_after_seconds"]
    progress = None
    failures = 0
    while True:
        sleep(wait_seconds)
        try:
            status, answer = send("GET", job_url(job), job["job_token"])
            if status == 404:
                raise Ended(JOB_ENDED_WITH_NO_RESULT, f"the service no longer knows job {short_id}")
            if status != 200:
                raise Unavailable(f"HTTP {status}: {answer.get('message')}")
        except Unavailable as failure:
            failures += 1
            if failures >= POLL_ATTEMPTS:
                raise Ended(
                    SERVICE_NOT_AVAILABLE,
                    f"the service did not answer for job {short_id} after {failures} tries ({failure})",
                ) from failure
            say(f"{prefix}try {failures} to read job {short_id} did not reach the service ({failure})")
            wait_seconds = POLL_RETRY_WAIT_SECONDS
            continue
        failures = 0
        state = answer.get("state")
        if state == "queued":
            current = f"in the queue, place {answer.get('position')}"
        else:
            current = {"running": "on the board", "finished": "done"}.get(state, state)
        if current != progress:
            say(f"{prefix}job {short_id}: {current}")
            progress = current
        if monotonic() >= deadline + RUNNING_LIMIT_SECONDS:
            raise Ended(HOST_LOST, f"job {short_id} gave no result in time. Run the job again")
        if state == "queued" and monotonic() >= deadline and cancel(job):
            raise Ended(
                WAIT_LIMIT,
                f"job {short_id} did not reach the board in {WAIT_LIMIT_SECONDS // 60} minutes; "
                "this step removed it from the queue",
            )
        if answer.get("poll_after_seconds") is None:
            return answer
        wait_seconds = answer["poll_after_seconds"]


def printable(log):
    """The text of a log for the job log: kernel sentinels as ␞, no other control byte."""
    text = log.decode("utf-8", "replace").replace("\r\n", "\n").replace("\x1e", "␞")
    return CONTROL_CHARACTERS.sub("�", text)


def print_guarded(text):
    """An app wrote this text, so a stop-commands guard keeps it from the runner."""
    guard = secrets.token_hex(16)
    print(f"::stop-commands::{guard}")
    print(text)
    print(f"::{guard}::")


def print_log(log, board, gave_expected, outcome):
    """The log of a board. A board that gave expected-exit: the whole log in a closed group.
    Another board: the lines before the boot line in a closed group, then the rest. A log with
    no boot line prints in full."""
    text = printable(log)
    if gave_expected:
        print(f"::group::{escape_data(f'{board}: {outcome}: the board log')}")
        print_guarded(text)
        print("::endgroup::")
        return
    lines = text.split("\n")
    boot = next((index for index, line in enumerate(lines) if BOOT_MARKER in line), None)
    if boot is None or boot == 0:
        print_guarded(text)
        return
    print(f"::group::{escape_data(f'{board}: the lines before the kernel boot')}")
    print_guarded("\n".join(lines[:boot]))
    print("::endgroup::")
    print_guarded("\n".join(lines[boot:]))


def check_details(testcase):
    """`answer=… expected=… us=… budget_us=…` from the check line in `system-out`."""
    fields = {}
    for field in (testcase.findtext("system-out") or "").split()[1:]:
        key, separator, value = field.partition("=")
        if separator:
            fields[key] = value
    return " ".join(
        f"{key}={fields[key]}" for key in ("answer", "expected", "us", "budget_us") if key in fields
    )


def junit_errors(junit):
    """One sentence for each failed check or run error that the harness wrote."""
    try:
        root = ElementTree.fromstring(junit)
    except ElementTree.ParseError:
        return []
    sentences = []
    for testcase in root.iter("testcase"):
        for _failure in testcase.iter("failure"):
            details = check_details(testcase)
            sentences.append(f"check {testcase.get('name')} failed" + (f": {details}" if details else ""))
        for error in testcase.iter("error"):
            sentences.append(error.get("message", ""))
    return sentences


def table_text(text):
    """App text for a table cell: HTML escaped, `|` escaped."""
    return html.escape(text, quote=True).replace("|", "\\|")


def check_results(junit):
    """Each check of a JUnit file in order: name -> (mark, us or None). The testcases of the
    harness, named `hilshare-…`, are not checks."""
    try:
        root = ElementTree.fromstring(junit)
    except ElementTree.ParseError:
        return {}
    results = {}
    for testcase in root.iter("testcase"):
        name = testcase.get("name") or ""
        if name.startswith("hilshare-"):
            continue
        if testcase.find("failure") is not None:
            status = "fail"
        elif testcase.find("skipped") is not None:
            status = "skip"
        else:
            status = "pass"
        us = None
        for field in (testcase.findtext("system-out") or "").split():
            if field.startswith("us=") and US_VALUE.fullmatch(field[3:]):
                us = field[3:]
        results[name] = (MARKS[status], us)
    return results


def table_cell(result):
    """`12.95 µs ✅ (limit 15)`: the limit is ceil(1.1 × us), the budget rule of the templates."""
    if result is None:
        return "-"
    mark, us = result
    if us is None:
        return mark
    try:
        limit = math.ceil(Decimal(us) * LIMIT_FACTOR)
    except InvalidOperation:
        return mark
    return f"{us} µs {mark} (limit {limit})"


def cross_board_table(boards, junits):
    """One row for each check and one column for each board, at most TABLE_LIMIT_BYTES."""
    results = {board: check_results(junits[board]) if junits.get(board) else {} for board in boards}
    names = []
    for board in boards:
        for name in results[board]:
            if name not in names:
                names.append(name)
    if not names:
        return ""
    lines = [
        "The time of each check in microseconds. The limit in brackets is 1.1 × the time, rounded "
        "up: a good start for a time budget.",
        "",
        "| Check | " + " | ".join(table_text(board) for board in boards) + " |",
        "|---|" + "---|" * len(boards),
    ]
    size = sum(len(line.encode("utf-8")) + 1 for line in lines)
    for name in names:
        row = (
            f"| {table_text(name)} | "
            + " | ".join(table_cell(results[board].get(name)) for board in boards)
            + " |"
        )
        if size + len(row.encode("utf-8")) + 1 > TABLE_LIMIT_BYTES:
            lines.append("")
            lines.append(
                f"The table stops here, at its limit of {TABLE_LIMIT_BYTES} bytes. "
                "The block of each board below holds each check."
            )
            break
        lines.append(row)
        size += len(row.encode("utf-8")) + 1
    return "\n".join(lines) + "\n"


def outcome_text(exit_code, expected_exit, seconds=None):
    """`PASS (exit 0) in 12 s`, `FAIL (exit 1), as expected`."""
    word = {0: "PASS", 1: "FAIL", 9: "FAULT", 11: "KERNEL PANIC"}.get(exit_code, "ERROR")
    text = f"{word} (exit {exit_code})"
    if seconds is not None:
        text += f" in {seconds} s"
    if exit_code == expected_exit and expected_exit != 0:
        text += ", as expected"
    return text


def run_seconds(answer):
    """The seconds from `started_at` to `ended_at` of a job, or None."""
    try:
        started = datetime.fromisoformat(answer["started_at"].replace("Z", "+00:00"))
        ended_at = datetime.fromisoformat(answer["ended_at"].replace("Z", "+00:00"))
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return round((ended_at - started).total_seconds())


def say_end(board, answer, expected_exit):
    """The end line of a board, when its answer holds an exit code."""
    result = answer.get("result")
    exit_code = result.get("exit_code") if isinstance(result, dict) else None
    if isinstance(exit_code, int) and not isinstance(exit_code, bool):
        say(f"{board}: {outcome_text(exit_code, expected_exit, run_seconds(answer))}")


def today():
    return datetime.now(timezone.utc).date()


def kernel_change_line(codes):
    """A line for a board at exit 1 within KERNEL_CHANGE_DAYS of the kernel change, or None."""
    if 1 not in codes.values():
        return None
    if (today() - date.fromisoformat(KERNEL_CHANGE_DATE)).days > KERNEL_CHANGE_DAYS:
        return None
    return (
        f"The kernel of the boards changed to {KERNEL_CHANGE_VERSION} on {KERNEL_CHANGE_DATE}. A "
        "kernel change can move the time of a check, so a time budget can need a new figure. "
        f"[The release note]({KERNEL_CHANGE_URL})."
    )


def share_lines(board_count):
    """The share line and the badge snippet, for a step in which each board passed."""
    passed = "The board passed! 🎉" if board_count == 1 else f"All {board_count} boards passed! 🎉"
    return (
        f"{passed} Did HILShare help you? Show your results in [Show and tell]({SHOW_AND_TELL_URL}), "
        "or add the badge to your README.\n\n"
        f"<details><summary>The badge</summary>\n\n```markdown\n{BADGE_MARKDOWN}\n```\n\n</details>\n"
    )


def write_step_lines(codes, expected_exit, remaining):
    """The remaining runs, the kernel-change line and the share line of the step."""
    if remaining:
        low = min(remaining)
        line = f"{low} of {DAILY_LIMIT_RUNS} runs left today. The count starts again at 00:00 UTC."
        if low <= LOW_RUNS_COUNT:
            print(f"::notice::{escape_data(line)}")
        else:
            say(line)
        write_summary(f"{line}\n")
    kernel_line = kernel_change_line(codes)
    if kernel_line is not None:
        write_summary(f"{kernel_line}\n")
    if codes and expected_exit == 0 and all(code == 0 for code in codes.values()):
        write_summary(share_lines(len(codes)))


def write_status_link():
    write_summary(f"[The live status of the boards]({SERVICE_URL})")


def expected_note(expected_exit):
    return (
        f"This step expected exit {expected_exit} and got it, so the step is green. "
        "The red mark above is the expected result."
    )


def tbf_names_in(tab):
    """The TBF names of a TAB: each member `<name>.tbf`, without `.tbf`."""
    try:
        with tarfile.open(fileobj=io.BytesIO(tab), mode="r:") as archive:
            return {
                member.name[: -len(".tbf")]
                for member in archive.getmembers()
                if member.isfile() and member.name.endswith(".tbf")
            }
    except tarfile.TarError as error:
        raise Ended(
            WORKFLOW_INCORRECT, f"your app file is not a TAB, the tar archive that elf2tab writes: {error}"
        ) from error


def service_boards():
    """Each entry of the board list of the service, in its order."""
    failures = 0
    while True:
        try:
            status, answer = send("GET", f"{SERVICE_URL}/v1/status")
            if status != 200:
                raise Unavailable(f"HTTP {status}: {answer.get('message')}")
            break
        except Unavailable as failure:
            failures += 1
            if failures >= SUBMIT_ATTEMPTS:
                raise Ended(
                    SERVICE_NOT_AVAILABLE,
                    f"the service did not give its board list after {failures} tries ({failure})",
                ) from failure
            say(f"try {failures} to read the board list did not reach the service ({failure})")
            sleep(SUBMIT_RETRY_WAIT_SECONDS)
    return [
        entry
        for entry in answer.get("boards") or []
        if isinstance(entry, dict) and isinstance(entry.get("board"), str)
    ]


def board_list(text, tab):
    """The boards of the input `board`, in order. Each board that the service knows must take
    a TBF of `tab`."""
    boards = [] if text.strip() == ALL_BOARDS else [name for name in BOARD_SEPARATOR.split(text) if name]
    for board in boards:
        if boards.count(board) > 1:
            raise Ended(WORKFLOW_INCORRECT, f"the input `board` names {board} more than one time")
    names = tbf_names_in(tab)
    entries = {entry["board"]: entry.get("tbf_names") or [] for entry in service_boards()}
    held = ", ".join(sorted(names)) or "no build"
    if text.strip() == ALL_BOARDS:
        boards = [board for board, taken in entries.items() if any(name in names for name in taken)]
        if not boards:
            raise Ended(
                WORKFLOW_INCORRECT,
                f"no board can run your app file. It holds {held}; the README of "
                "hilshare/action lists the builds that each board takes",
            )
        return boards
    for board in boards:
        taken = entries.get(board)
        if taken is not None and not any(name in names for name in taken):
            raise Ended(
                WORKFLOW_INCORRECT,
                f"your app file has no build for {board}: it holds {held}, and {board} takes "
                f"{' or '.join(taken)}. Add a build for {board}, or remove it from `board`",
            )
    return boards


def safe_name(text):
    """A name for a directory and an artifact."""
    return re.sub(r"[^A-Za-z0-9._-]", "-", text)


def within_share(summary, share_bytes):
    """`summary`, or its whole lines that fit in `share_bytes` of UTF-8 with a note line."""
    data = summary.encode("utf-8")
    if len(data) <= share_bytes:
        return summary
    note = (
        f"\n\nThe summary stops here, at its limit of {share_bytes} bytes. "
        "The artifact holds the log and the JUnit file."
    )
    end = data.rfind(b"\n", 0, share_bytes - len(note.encode("utf-8")) + 1)
    # A cut before a newline byte is a cut between two UTF-8 characters.
    return data[: max(end, 0)].decode("utf-8") + note


def report(job, answer, board, expected_exit, directory, prefix, summary_share_bytes, summary_lines=None):
    """Prints and stores the result of a finished job. The exit code of the run, and the exit
    code of the step for this board. With `summary_lines`, the summary of the board goes into
    that list; else into the step summary, with the job link."""
    result = answer["result"]
    exit_code = result["exit_code"]
    directory.mkdir(parents=True, exist_ok=True)
    log = base64.b64decode(result["log_base64"])
    (directory / "hilshare.log").write_bytes(log)
    (directory / "hilshare-results.xml").write_text(result["junit"], encoding="utf-8")

    outcome = outcome_text(exit_code, expected_exit, run_seconds(answer))
    print_log(log, board, exit_code == expected_exit, outcome)
    board_summary = within_share(result["summary"], summary_share_bytes)
    if summary_lines is None:
        short_id = job["job_id"][:8]
        write_summary(board_summary)
        write_summary(f"\nJob [`{short_id}`]({SERVICE_URL}/#job-{short_id}).\n")
        if exit_code == expected_exit and expected_exit != 0:
            write_summary(f"{expected_note(expected_exit)}\n")
    else:
        summary_lines.append(board_summary)
    if exit_code == expected_exit:
        return exit_code, 0
    for sentence in junit_errors(result["junit"]):
        annotate(f"{prefix}{sentence}")
    annotate(
        f"{prefix}the run ended at exit {exit_code} ({EXIT_MEANINGS.get(exit_code, 'unknown')}), "
        f"and this step expected exit {expected_exit}. What to do: {README_URL}"
    )
    return exit_code, UNEXPECTED_PASS if exit_code == 0 else exit_code


def obtain(tab, board, prefix, jobs, warn=False, remaining=None):
    """The job on `board` and the answer of the service for it in a final state. `jobs` gets
    the job when the service accepts it."""
    deadline = monotonic() + WAIT_LIMIT_SECONDS
    job = submit(tab, board, deadline, prefix, warn, remaining)
    jobs[board] = job
    short_id = job["job_id"][:8]
    say(f"{prefix}job {short_id}: submitted to {board}")
    answer = follow(job, deadline, prefix)
    state = answer.get("state")
    if state == "host_lost":
        raise Ended(HOST_LOST, f"the Pi lost job {short_id} on {board}. Run the job again")
    if state != "finished":
        raise Ended(JOB_ENDED_WITH_NO_RESULT, f"job {short_id} ended as {state}, with no result")
    return job, answer


def stored(job, answer, board, expected_exit, directory, prefix, summary_share_bytes, summary_lines=None):
    """`report`, with a result that is not valid as exit 26."""
    try:
        return report(job, answer, board, expected_exit, directory, prefix, summary_share_bytes, summary_lines)
    except (KeyError, TypeError, ValueError) as error:
        raise Ended(SERVICE_NOT_AVAILABLE, f"the service gave a result that is not valid ({error!r})") from error


def run_board(tab, board, expected_exit, directory, warn, remaining):
    """One job on one board. The exit code of the run, and the exit code of the step."""
    jobs = {}
    try:
        job, answer = obtain(tab, board, "", jobs, warn, remaining)
    except Cancelled:
        if board in jobs:
            cancel(jobs[board])
        raise
    finally:
        if board in jobs:
            write_output("job-id", jobs[board]["job_id"])
    say_end(board, answer, expected_exit)
    return stored(job, answer, board, expected_exit, directory, "", SUMMARY_LIMIT_BYTES)


def cancel_all(jobs):
    """Cancels each job at one time. The runner sends SIGKILL 7.5 s after SIGINT."""
    threads = [threading.Thread(target=cancel, args=(job,), daemon=True) for job in jobs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(CANCEL_TIMEOUT_SECONDS + 1)


def warn_service_failure(board, code, sentence):
    print(f"::warning::{escape_data(f'{board}: no board result (exit {code}): {sentence}')}")


def run_boards(tab, app, boards, expected_exit, codes, warn, remaining):
    """Each board at one time, in a thread of its own. The output and the summary follow list
    order after the last board ends. The exit code of the step: that of the first board, in
    list order, that did not give `expected-exit`."""
    parent = Path(os.environ["RUNNER_TEMP"]) / "hilshare" / safe_name(f"{Path(app).stem}-boards")
    jobs = {}
    answers = {}

    def obtain_into(board):
        try:
            answers[board] = obtain(tab, board, f"{board}: ", jobs, warn, remaining)
            say_end(board, answers[board][1], expected_exit)
        except Exception as error:  # The main thread raises it again.
            answers[board] = error
            if isinstance(error, Ended):
                say(f"{board}: NOT RUN (exit {error.code})")

    threads = [
        threading.Thread(target=obtain_into, args=(board,), name=f"hilshare-{board}", daemon=True)
        for board in boards
    ]
    try:
        for thread in threads:
            thread.start()
        while any(thread.is_alive() for thread in threads):
            time.sleep(THREAD_CHECK_SECONDS)
    except Cancelled:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        cancel_all([jobs[board] for board in boards if board in jobs and board not in answers])
        for board in boards:
            codes[board] = JOB_ENDED_WITH_NO_RESULT
        raise
    finally:
        write_output("job-id", ",".join(jobs[board]["job_id"] for board in boards if board in jobs))

    share_bytes = max(0, SUMMARY_LIMIT_BYTES - TABLE_LIMIT_BYTES) // len(boards)
    step_codes = {}
    blocks = {}
    junits = {}
    for board in boards:
        directory = parent / safe_name(f"{Path(app).stem}-{board}")
        try:
            answer = answers[board]
            if isinstance(answer, Exception):
                raise answer
            job, result = answer
            summary_lines = []
            codes[board], step_codes[board] = stored(
                job, result, board, expected_exit, directory, f"{board}: ", share_bytes, summary_lines
            )
            junits[board] = result["result"]["junit"]
            short_id = job["job_id"][:8]
            outcome = outcome_text(codes[board], expected_exit, run_seconds(result))
            blocks[board] = (
                step_codes[board] == 0,
                outcome,
                f"{summary_lines[0]}\n\nJob [`{short_id}`]({SERVICE_URL}/#job-{short_id}).",
            )
        except Ended as ended:
            codes[board] = step_codes[board] = ended.code
            if warn and ended.code in SERVICE_FAILURE_CODES:
                warn_service_failure(board, ended.code, ended.sentence)
                step_codes[board] = 0
            else:
                annotate(f"{board}: {ended.sentence}")
            blocks[board] = (
                False,
                f"NOT RUN (exit {ended.code})",
                f"{ended.sentence}\n\nExit code {ended.code}. [What the exit codes mean]({README_URL}).",
            )

    gave_expected = sum(1 for board in boards if codes[board] == expected_exit)
    if expected_exit == 0:
        write_summary(f"### HILShare: {gave_expected} of {len(boards)} boards passed\n")
    else:
        write_summary(
            f"### HILShare: {gave_expected} of {len(boards)} boards gave the expected exit {expected_exit}\n"
        )
        if gave_expected > 0:
            write_summary(expected_note(expected_exit) + "\n")
    table = cross_board_table(boards, junits)
    if table:
        write_summary(table)
    write_step_lines({board: codes[board] for board in boards}, expected_exit, remaining)
    for board in boards:
        closed, outcome, text = blocks[board]
        write_summary(
            f"<details{'' if closed else ' open'}><summary><strong>{html.escape(board)}</strong>: "
            f"{outcome}</summary>\n\n{text}\n\n</details>\n"
        )
    write_status_link()
    if parent.exists():
        write_output("directory", parent)
        write_output("artifact-name", f"hilshare-{parent.name}")
    first = next((board for board in boards if step_codes[board] != 0), None)
    write_output("exit-code", codes[boards[0] if first is None else first])
    return 0 if first is None else step_codes[first]


def read_tab(app):
    """The TAB file, at most TAB_LIMIT_BYTES."""
    try:
        with open(app, "rb") as file:
            tab = file.read(TAB_LIMIT_BYTES + 1)
    except OSError as error:
        raise Ended(
            WORKFLOW_INCORRECT, f"this step cannot read your app file: {error}. Check the path in the input app"
        ) from error
    if len(tab) > TAB_LIMIT_BYTES:
        raise Ended(
            REFUSED,
            f"your app file is above {TAB_LIMIT_BYTES} bytes (1 MiB), the limit of the service. "
            "Build one app file for each board",
        )
    return tab


def run(app, board_text, expected_exit_text, codes, service_failure="fail", remaining=None):
    """The whole action. The exit code of the step. `codes` gets the exit code of each board
    that the step tried, and `remaining` the submissions that remain today."""
    remaining = [] if remaining is None else remaining
    if not board_text.strip():
        raise Ended(WORKFLOW_INCORRECT, "the input board is empty. Name a board, a list of boards, or all")
    if not re.fullmatch("[0-9]+", expected_exit_text) or (
        int(expected_exit_text) > HIGHEST_HARNESS_CODE
    ):
        raise Ended(
            WORKFLOW_INCORRECT,
            f"the input expected-exit is {expected_exit_text!r}; use a number from 0 to {HIGHEST_HARNESS_CODE}",
        )
    expected_exit = int(expected_exit_text)
    if service_failure not in ("fail", "warn"):
        raise Ended(WORKFLOW_INCORRECT, f"the input `service-failure` is {service_failure!r}; use fail or warn")
    warn = service_failure == "warn"
    if not has_token_request():
        if is_fork_or_dependabot():
            print(f"::notice::{escape_data(FORK_NOTICE)}")
            write_summary(f"### HILShare — no board run\n\n{FORK_NOTICE}\n")
            write_status_link()
            write_output("exit-code", "")
            return 0
        raise Ended(WORKFLOW_INCORRECT, NO_TOKEN_SENTENCE)
    tab = read_tab(app)
    boards = board_list(board_text, tab)
    if len(boards) > 1:
        return run_boards(tab, app, boards, expected_exit, codes, warn, remaining)

    board = boards[0]
    directory = Path(os.environ["RUNNER_TEMP"]) / "hilshare" / safe_name(f"{Path(app).stem}-{board}")
    try:
        exit_code, step_code = run_board(tab, board, expected_exit, directory, warn, remaining)
    except Cancelled:
        codes[board] = JOB_ENDED_WITH_NO_RESULT
        raise
    except Ended as ended:
        codes[board] = ended.code
        say(f"{board}: NOT RUN (exit {ended.code})")
        raise
    codes[board] = exit_code
    write_step_lines({board: exit_code}, expected_exit, remaining)
    write_status_link()
    write_output("directory", directory)
    write_output("artifact-name", f"hilshare-{directory.name}")
    write_output("exit-code", exit_code)
    return step_code


def act():
    """Runs the action from its environment. The exit code of the step."""
    board_text = os.environ["BOARD"]
    service_failure = os.environ.get("SERVICE_FAILURE", "fail")
    codes = {}
    remaining = []
    try:
        return run(os.environ["APP"], board_text, os.environ["EXPECTED_EXIT"], codes, service_failure, remaining)
    except Cancelled:
        ended = Ended(JOB_ENDED_WITH_NO_RESULT, "the workflow was cancelled")
    except Ended as error:
        ended = error
    finally:
        write_output("exit-codes", json.dumps(codes, separators=(",", ":")))
    warned = service_failure == "warn" and ended.code in SERVICE_FAILURE_CODES
    if warned:
        warn_service_failure(board_text, ended.code, ended.sentence)
    else:
        annotate(ended.sentence)
    write_output("exit-code", ended.code)
    write_summary(
        f"### HILShare — {board_text} — NOT RUN\n\n{ended.sentence}\n\n"
        f"Exit code {ended.code}. [What the exit codes mean]({README_URL}).\n"
    )
    write_step_lines({}, 0, remaining)
    write_status_link()
    return 0 if warned else ended.code


def main():
    signal.signal(signal.SIGINT, raise_cancelled)
    signal.signal(signal.SIGTERM, raise_cancelled)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    return act()


if __name__ == "__main__":
    sys.exit(main())
