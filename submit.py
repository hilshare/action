#!/usr/bin/env python3
"""Submits a TAB to the HILShare service, follows the job and reports the run.

README.md has the exit codes.
"""

import base64
import html
import io
import json
import os
import re
import secrets
import signal
import struct
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ElementTree
from datetime import date, datetime, timezone
from http.client import HTTPException
from pathlib import Path
from time import monotonic, sleep

SERVICE_URL = "https://hilshare.dev"
OIDC_AUDIENCE = "hilshare"
# Cloudflare can refuse the default User-Agent of urllib.
USER_AGENT = "hilshare-action/1"
README_URL = "https://github.com/hilshare/action#exit-codes"
SHOW_AND_TELL_URL = "https://github.com/hilshare/show-and-tell"
BADGE_MARKDOWN = (
    "[![Tested on HILShare](https://img.shields.io/badge/tested_on-HILShare-2457c5)]"
    "(https://hilshare.dev)"
)
# The submissions of an owner in a UTC day. The service gives the rest in each 201 answer.
DAILY_LIMIT_RUNS = 60
# The job files that the service keeps for an owner, and the hours it keeps them after a job ends.
STORAGE_LIMIT_MEGABYTES = 25
STORAGE_HOURS = 2
# The kernel panics of an owner in a UTC day at which the service holds the owner.
PANIC_HOLD_COUNT = 10
# At this count or fewer, the step gives a notice.
LOW_RUNS_COUNT = 10
WAIT_MESSAGE_INTERVAL_SECONDS = 60
# The last kernel change that moved the time of a check. Such a kernel release changes these four
# values.
KERNEL_CHANGE_VERSION = "0.6.0"
KERNEL_CHANGE_DATE = "2026-12-10"
KERNEL_CHANGE_URL = "https://github.com/hilshare/action/releases/tag/v1.10.1"
KERNEL_CHANGE_BOARDS = ("nucleo-f411re", "raspberry-pi-pico-2", "xiao-esp32c3", "nrf52840-dk", "nucleo-h753zi")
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
# The TBF header, as the Tock loader reads it.
TBF_SUFFIX = ".tbf"
TBF_BASE_HEADER_BYTES = 16
TBF_HEADER_VERSION = 2
TBF_CHECKSUM_WORD = 3
TBF_MAIN_ENTRY = 1
TBF_FIXED_ADDRESSES_ENTRY = 5
TBF_KERNEL_VERSION_ENTRY = 8
TBF_PROGRAM_ENTRY = 9
# The value length of each entry that the checks read. The loader refuses another length.
TBF_ENTRY_LENGTHS = {
    TBF_MAIN_ENTRY: 12,
    TBF_FIXED_ADDRESSES_ENTRY: 8,
    TBF_KERNEL_VERSION_ENTRY: 4,
    TBF_PROGRAM_ENTRY: 20,
}
TBF_NO_FIXED_ADDRESS = 0xFFFFFFFF
TBF_ENABLED_FLAG = 1
# The rules of the RAM block of a process: `ram_block` of `preflight` in /v1/status.
CORTEX_M_MPU = "cortex-m-mpu"
RISCV_PMP_TOR = "riscv-pmp-tor"
CORTEX_M_MPU_V8M = "cortex-m-mpu-v8m"
# A Cortex-M MPU block is a power of two from 512 bytes, at a multiple of half its size.
CORTEX_M_MINIMUM_BLOCK_BYTES = 512
RISCV_PMP_GRANULARITY_BYTES = 4
ARMV8_M_MPU_GRANULARITY_BYTES = 32
PREFLIGHT_NUMBER_KEYS = (
    "app_flash_start",
    "app_flash_size",
    "app_ram_start",
    "app_ram_size",
    "kernel_ram_bytes",
    "tock_kernel_major",
    "tock_kernel_minor",
)
# GitHub refuses a step summary above 1 MiB. The lines outside the summaries of the boards are
# below 1 KB for each board.
SUMMARY_LIMIT_BYTES = 1000000
# The cross-board table takes this part of SUMMARY_LIMIT_BYTES. The boards share the rest.
TABLE_LIMIT_BYTES = 200000
# The main thread checks the threads of a list at this interval. A signal reaches only the main
# thread, and a signal in Thread.join() can mark a thread that runs as stopped (bpo-45274).
THREAD_CHECK_SECONDS = 0.1

HIGHEST_HARNESS_CODE = 11
DOES_NOT_FIT = 2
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
# The exit codes of a problem on the side of the host or the service, not of the app, and the
# daily limit. `service-failure: warn` turns them into a warning.
SERVICE_FAILURE_CODES = {3, 4, 8, 10, 11, 20, 21, 23, 24, 25, 26, 29}
# A plain meaning of each exit code of the harness.
EXIT_MEANINGS = {
    0: "pass",
    1: "a check failed",
    2: "the app doesn't fit the board",
    3: "the console of the board failed, a problem on my side",
    4: "the install on the board failed, a problem on my side",
    5: "the app didn't start",
    6: "the app didn't finish",
    7: "the app printed a line that HILShare can't read",
    8: "no attempt gave a result, a problem on my side",
    9: "the app crashed",
    10: "the board has the wrong kernel, a problem on my side",
    11: "the kernel crashed, a problem on my side",
}

JOB_KEYS = ("job_id", "job_token", "poll_after_seconds")
# fullmatch, not `$`: `$` also matches before a final newline.
JOB_ID = re.compile("[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
BOARD_ERRORS = {"board_offline", "board_missing", "board_paused"}
WAIT_ERRORS = {"board_offline", "board_missing", "queue_full"}
TRANSIENT_ERRORS = {"key_set_unavailable", "account_lookup_failed", "internal_error"}
WAIT_TEXTS = {
    "owner_busy": "another job of your account is on {board} or waiting for it, and each account gets one at a time",
    "board_offline": "{board} is offline right now (the Pi might be off). Trying again for up to 10 minutes",
    "board_missing": "the Pi can't see {board} right now. Trying again for up to 10 minutes",
    "queue_full": "the queue of {board} is full. Trying again for up to 10 minutes",
}
FORK_NOTICE = (
    "The boards didn't run: GitHub gives no sign-in token to a pull request from a fork or from "
    "Dependabot, so this green check doesn't mean the boards ran. They run after the merge."
)
# The kernel boot line, as printable() shows it.
BOOT_MARKER = "␞HILSHARE_KERNEL_BOOT"
US_VALUE = re.compile(r"[0-9]+(\.[0-9]+)?")

CONTROL_CHARACTERS = re.compile("[\x00-\x08\x0b-\x1f\x7f]")
ALL_BOARDS = "all"
BOARD_SEPARATOR = re.compile(r"[\s,]+")
# Each board of a list has its own thread, and each line or log group goes out whole.
PRINT_LOCK = threading.RLock()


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
    """One line of output. A line break in `text` becomes a space, so no part of `text` starts
    a line, and thus no part is a workflow command."""
    with PRINT_LOCK:
        print(f"hilshare: {text}".replace("\r", " ").replace("\n", " "))


def mask(value):
    """`::add-mask::`, so the runner shows `value` as `***` in the log."""
    with PRINT_LOCK:
        print(f"::add-mask::{value}")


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
    "this job can't get a sign-in token from GitHub. Add the line id-token: write under "
    "permissions: in your workflow"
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
        head_repository = event["pull_request"]["head"]["repo"]
    except (KeyError, OSError, TypeError, ValueError):
        return False
    # A deleted fork has no head repository. It is a fork all the same.
    if head_repository is None:
        return True
    return head_repository.get("full_name") != os.environ.get("GITHUB_REPOSITORY")


def oidc_token():
    """A new token: the service accepts each token one time."""
    if not has_token_request():
        raise Ended(WORKFLOW_INCORRECT, NO_TOKEN_SENTENCE)
    url = os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]
    request_token = os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]
    status, answer = send("GET", f"{url}&audience={OIDC_AUDIENCE}", request_token)
    if status != 200 or not answer.get("value"):
        raise Unavailable(f"GitHub didn't give a sign-in token (HTTP {status})")
    mask(answer["value"])
    return answer["value"]


def refusal_ended(error, message, board, waited):
    """The Ended of a refusal that this step does not wait on. `waited`: the step waited the
    board wait limit."""
    minutes = BOARD_WAIT_LIMIT_SECONDS // 60
    if error == "queue_full":
        return Ended(QUEUE_FULL, f"the queue of {board} stayed full for {minutes} minutes. Try again later")
    if error == "board_offline":
        state = f"stayed offline for {minutes} minutes" if waited else "is offline"
        return Ended(
            BOARD_NOT_AVAILABLE,
            f"{board} {state}. The Pi might be off, and {SERVICE_URL} shows the boards. Try again later",
        )
    if error == "board_missing":
        seen = f"couldn't see {board} for {minutes} minutes" if waited else f"can't see {board}"
        return Ended(BOARD_NOT_AVAILABLE, f"the Pi {seen}. Try again later")
    if error == "board_paused":
        return Ended(
            BOARD_NOT_AVAILABLE,
            f"{board} is paused until I take a look. {SERVICE_URL} shows the boards",
        )
    if error == "daily_limit":
        return Ended(
            DAILY_LIMIT,
            f"your account used all {DAILY_LIMIT_RUNS} runs for today. The count resets at 00:00 UTC",
        )
    if error == "storage_limit":
        return Ended(
            REFUSED,
            f"with this TAB, your account's job files on the service would go over the "
            f"{STORAGE_LIMIT_MEGABYTES} MB limit. The files of a job go away {STORAGE_HOURS} hours "
            "after it ends, so try again later",
        )
    if error == "owner_held":
        return Ended(
            REFUSED,
            f"your jobs crashed the kernel {PANIC_HOLD_COUNT} times today, so your account is on "
            "hold until I take a look",
        )
    if error == "owner_denied":
        return Ended(REFUSED, "this account can't submit jobs to HILShare")
    return Ended(REFUSED, f"the service didn't accept the job ({error}): {message}")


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
                    raise Ended(SERVICE_NOT_AVAILABLE, "the service sent a job ID that isn't valid")
                mask(answer["job_token"])
                count = answer.get("submissions_remaining")
                if remaining is not None and isinstance(count, int) and not isinstance(count, bool):
                    remaining.append(count)
                return answer
            message = answer.get("message", "no message from the service")
            if error == "owner_busy":
                if monotonic() + SUBMIT_AGAIN_WAIT_SECONDS >= deadline:
                    raise Ended(
                        WAIT_LIMIT,
                        f"another job of your account held {board} for {WAIT_LIMIT_SECONDS // 60} "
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
                    f"couldn't reach the service after {attempts} tries ({failure}). Try again later",
                ) from failure
            say(
                f"{prefix}try {attempts} couldn't reach the service ({failure}). Trying again "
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
        say(f"the service didn't answer the cancel ({failure}). It drops the job by itself in 3 minutes")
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
                    f"the service didn't answer for job {short_id} after {failures} tries ({failure})",
                ) from failure
            say(f"{prefix}try {failures} to read job {short_id} couldn't reach the service ({failure})")
            wait_seconds = POLL_RETRY_WAIT_SECONDS
            continue
        failures = 0
        state = answer.get("state")
        if state == "queued":
            current = f"in the queue, place {answer.get('position')}"
        else:
            current = {"running": "on the board", "finished": "done"}.get(state, state)
        # The end line of the board follows "done", so "done" is not said.
        if current != progress and state != "finished":
            say(f"{prefix}job {short_id}: {current}")
        progress = current
        if monotonic() >= deadline + RUNNING_LIMIT_SECONDS:
            raise Ended(HOST_LOST, f"job {short_id} gave no result in time. Try again")
        if state == "queued" and monotonic() >= deadline and cancel(job):
            raise Ended(
                WAIT_LIMIT,
                f"job {short_id} didn't reach the board in {WAIT_LIMIT_SECONDS // 60} minutes, so "
                "this step took it out of the queue",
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
        print(f"::group::{escape_data(f'{board}: {outcome} (the board log)')}")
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


# Each character that GitHub Markdown reads as markup in a table cell. `#` is not markup in a
# cell, and an escape of it breaks the entities of html.escape, such as `&#x27;`.
TABLE_ESCAPES = str.maketrans({character: f"\\{character}" for character in "\\`*_[]()+-.!|~<>"})


def table_text(text):
    """App text for a table cell: control characters removed, HTML escaped, then each
    Markdown character escaped."""
    return html.escape(CONTROL_CHARACTERS.sub("", text).replace("\n", " "), quote=True).translate(
        TABLE_ESCAPES
    )


def check_results(junit):
    """Each check of a JUnit file in order: ((name, occurrence), (status, us, budget_us,
    wrong_answer)). A name on two lines gets occurrences 1 and 2. `wrong_answer`: the check line
    has `expected=`, which hilshare/run writes only for a wrong answer. The testcases of the
    harness, named `hilshare-…`, are not checks."""
    try:
        root = ElementTree.fromstring(junit)
    except ElementTree.ParseError:
        return []
    results = []
    seen = {}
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
        fields = {}
        wrong_answer = False
        for field in (testcase.findtext("system-out") or "").split():
            key, separator, value = field.partition("=")
            if separator and key in ("us", "budget_us") and US_VALUE.fullmatch(value):
                fields[key] = value
            if separator and key == "expected":
                wrong_answer = True
        seen[name] = seen.get(name, 0) + 1
        results.append(((name, seen[name]), (status, fields.get("us"), fields.get("budget_us"), wrong_answer)))
    return results


def table_cell(result):
    """`12.95 µs`; for a failed check, the wrong answer, the time above its budget, or both:
    `**FAIL** wrong answer (12.90 µs)`, `**FAIL** 45.10 µs > 40 µs budget`,
    `**FAIL** wrong answer, 45.10 µs > 40 µs budget`."""
    if result is None:
        return "-"
    status, us, budget, wrong_answer = result
    if status == "skip":
        return "skip"
    if status == "pass":
        return f"{us} µs" if us is not None else "pass"
    over_budget = us is not None and budget is not None and float(us) > float(budget)
    if over_budget:
        return f"**FAIL** {'wrong answer, ' if wrong_answer else ''}{us} µs > {budget} µs budget"
    if wrong_answer:
        return "**FAIL** wrong answer" + (f" ({us} µs)" if us is not None else "")
    return "**FAIL**" + (f" {us} µs" if us is not None else "")


def cross_board_table(boards, junits):
    """One row for each check and one column for each board, at most TABLE_LIMIT_BYTES."""
    results = {board: dict(check_results(junits[board])) if junits.get(board) else {} for board in boards}
    # A dict keeps the first-seen order, with no scan of a list for each key.
    keys = {}
    for board in boards:
        for key in results[board]:
            keys.setdefault(key)
    if not keys:
        return ""
    lines = [
        "| Check | " + " | ".join(table_text(board) for board in boards) + " |",
        "|---|" + "---|" * len(boards),
    ]
    size = sum(len(line.encode("utf-8")) + 1 for line in lines)
    for key in keys:
        name, occurrence = key
        label = table_text(name) if occurrence == 1 else f"{table_text(name)} ({occurrence})"
        row = (
            f"| {label} | "
            + " | ".join(table_cell(results[board].get(key)) for board in boards)
            + " |"
        )
        if size + len(row.encode("utf-8")) + 1 > TABLE_LIMIT_BYTES:
            lines.append("")
            lines.append(
                f"The table stops here, at its limit of {TABLE_LIMIT_BYTES} bytes. "
                "The block of each board below has every check."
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


def joined_with_and(names):
    """`a`, `a and b`, `a, b and c`."""
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


def kernel_change_line(codes):
    """A line for a board of the kernel change at exit 1 within KERNEL_CHANGE_DAYS of it, or
    None."""
    changed = [board for board in KERNEL_CHANGE_BOARDS if codes.get(board) == 1]
    if not changed:
        return None
    if (today() - date.fromisoformat(KERNEL_CHANGE_DATE)).days > KERNEL_CHANGE_DAYS:
        return None
    return (
        f"Heads up: I updated the kernel of {joined_with_and(changed)} to {KERNEL_CHANGE_VERSION} on "
        f"{KERNEL_CHANGE_DATE}, and that can move the time of a check. If a time budget failed, it "
        f"might just need a new figure. [What changed]({KERNEL_CHANGE_URL})."
    )


def share_lines(board_count):
    """The share line and the badge snippet, for the first step of a job in which each board
    passed."""
    marker = Path(os.environ["RUNNER_TEMP"]) / "hilshare" / "shared"
    if marker.exists():
        return ""
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    passed = "It passed." if board_count == 1 else f"All {board_count} boards passed."
    return (
        f"{passed} If HILShare helped you, send it to [Show and tell]({SHOW_AND_TELL_URL}), where I "
        "pick five favorites each month, or add the badge to your README.\n\n"
        f"<details><summary>The badge</summary>\n\n```markdown\n{BADGE_MARKDOWN}\n```\n\n</details>\n"
    )


def write_footer(codes, expected_exit, remaining):
    """The share line, the remaining runs and the status link, at the end of the step summary.
    The artifact link and the `---` of action.yml follow the last line."""
    if codes and expected_exit == 0 and all(code == 0 for code in codes.values()):
        shared = share_lines(len(codes))
        if shared:
            write_summary(shared)
    if remaining:
        low = min(remaining)
        line = f"{low} of {DAILY_LIMIT_RUNS} runs left today. The count resets at 00:00 UTC."
        if low <= LOW_RUNS_COUNT:
            print(f"::notice::{escape_data(line)}")
        else:
            say(line)
        write_summary(f"{line}\n")
    write_summary(f"[Board status]({SERVICE_URL})")


def expected_note(expected_exit):
    return (
        f"This step expected exit {expected_exit} and got it, so the step is green. "
        "The red result above is the one you asked for."
    )


def board_block(board, gave_expected, outcome, text, link=""):
    """The `<details>` block of a board: closed when it gave expected-exit."""
    return (
        f"<details{'' if gave_expected else ' open'}><summary><strong>{html.escape(board)}</strong>: "
        f"{outcome}{link}</summary>\n\n{text}\n\n</details>\n"
    )


def without_heading(summary):
    """The summary of the harness without its `### HILShare` heading, which the action
    replaces."""
    first, separator, rest = summary.partition("\n")
    if first.startswith("### HILShare"):
        return rest.lstrip("\n")
    return summary


def tbf_files(tab):
    """Each TBF of a TAB: its member name without `.tbf`, and its bytes. A sparse member, a
    second member of one name, or a member above TAB_LIMIT_BYTES ends the step."""
    not_valid = "your app file isn't a TAB that elf2tab writes"
    try:
        with tarfile.open(fileobj=io.BytesIO(tab), mode="r:") as archive:
            files = {}
            for member in archive.getmembers():
                if not member.name.endswith(TBF_SUFFIX):
                    continue
                if member.issparse() or not member.isfile():
                    raise Ended(WORKFLOW_INCORRECT, f"{not_valid}: {member.name} isn't a plain file")
                name = member.name[: -len(TBF_SUFFIX)]
                if name in files:
                    raise Ended(WORKFLOW_INCORRECT, f"{not_valid}: it has {member.name} twice")
                data = archive.extractfile(member).read(TAB_LIMIT_BYTES + 1)
                if len(data) > TAB_LIMIT_BYTES:
                    raise Ended(WORKFLOW_INCORRECT, f"{not_valid}: {member.name} is over 1 MiB")
                files[name] = data
            return files
    except tarfile.TarError as error:
        raise Ended(
            WORKFLOW_INCORRECT, f"your app file isn't a TAB, the tar archive that elf2tab writes: {error}"
        ) from error


def tbf_names_in(tab):
    """The TBF names of a TAB: each member `<name>.tbf`, without `.tbf`."""
    return set(tbf_files(tab))


def preflight_limits(value):
    """The `preflight` object of a board in /v1/status, or None when it is absent or not valid.
    With None, the Pi alone checks the TAB."""
    if not isinstance(value, dict):
        return None
    if value.get("ram_block") not in (CORTEX_M_MPU, RISCV_PMP_TOR, CORTEX_M_MPU_V8M):
        return None
    for key in PREFLIGHT_NUMBER_KEYS:
        number = value.get(key)
        if not isinstance(number, int) or isinstance(number, bool) or number < 0:
            return None
    return value


def tbf_fields(tbf):
    """The header fields that the checks read, or None when the loader refuses the header for
    another reason: the Pi then gives that refusal."""
    if len(tbf) < TBF_BASE_HEADER_BYTES:
        return None
    version, header_size, total_size, flags, stored = struct.unpack_from("<HHIII", tbf)
    if version != TBF_HEADER_VERSION or not TBF_BASE_HEADER_BYTES <= header_size <= len(tbf):
        return None
    header = tbf[:header_size]
    padded = header + bytes(-header_size % 4)
    computed = 0
    for word in range(len(padded) // 4):
        if word != TBF_CHECKSUM_WORD:
            computed ^= struct.unpack_from("<I", padded, word * 4)[0]
    if computed != stored or total_size != len(tbf):
        return None
    values = {}
    offset = TBF_BASE_HEADER_BYTES
    while offset < header_size:
        if offset + 4 > header_size:
            return None
        entry_type, length = struct.unpack_from("<HH", header, offset)
        following = offset + 4 + length + (-length % 4)
        if following > header_size:
            return None
        if entry_type in TBF_ENTRY_LENGTHS:
            if entry_type in values or length != TBF_ENTRY_LENGTHS[entry_type]:
                return None
            values[entry_type] = header[offset + 4 : offset + 4 + length]
        offset = following
    program = values.get(TBF_PROGRAM_ENTRY) or values.get(TBF_MAIN_ENTRY)
    if program is None:
        return None
    init_function_offset, protected_trailer_size, minimum_ram_size = struct.unpack_from("<III", program)
    fixed_ram = fixed_flash = None
    if TBF_FIXED_ADDRESSES_ENTRY in values:
        ram, flash = struct.unpack_from("<II", values[TBF_FIXED_ADDRESSES_ENTRY])
        fixed_ram = None if ram == TBF_NO_FIXED_ADDRESS else ram
        fixed_flash = None if flash == TBF_NO_FIXED_ADDRESS else flash
    kernel_version = None
    if TBF_KERNEL_VERSION_ENTRY in values:
        kernel_version = struct.unpack_from("<HH", values[TBF_KERNEL_VERSION_ENTRY])
    return {
        "total_size": total_size,
        "enabled": flags & TBF_ENABLED_FLAG != 0,
        "code_start": header_size + protected_trailer_size,
        "entry_point": header_size + init_function_offset,
        "minimum_ram_size": minimum_ram_size,
        "fixed_ram": fixed_ram,
        "fixed_flash": fixed_flash,
        "kernel_version": kernel_version,
    }


def next_multiple(value, step):
    return -(-value // step) * step


def largest_ram_block(fixed, limits):
    """The largest block that the rule of the board gives at `fixed`, or at the first address
    that the loader can use for an app with no fixed address. Zero when no block fits."""
    app_ram_start = limits["app_ram_start"]
    app_ram_end = app_ram_start + limits["app_ram_size"]
    rule = limits["ram_block"]
    if rule == CORTEX_M_MPU:
        largest = 0
        block = CORTEX_M_MINIMUM_BLOCK_BYTES
        while True:
            if fixed is None:
                start = next_multiple(app_ram_start, block // 2)
            elif fixed % (block // 2) == 0:
                start = fixed
            else:
                return largest
            if start + block > app_ram_end:
                return largest
            largest = block
            block *= 2
    granularity = RISCV_PMP_GRANULARITY_BYTES if rule == RISCV_PMP_TOR else ARMV8_M_MPU_GRANULARITY_BYTES
    if fixed is None:
        start = next_multiple(app_ram_start, granularity)
    elif fixed % granularity == 0:
        start = fixed
    else:
        return 0
    size = max(0, app_ram_end - start)
    return size if rule == RISCV_PMP_TOR else size - size % granularity


def first_ram_block_start(needed, limits):
    """The first address where the rule of the board gives a block of `needed` bytes, or None."""
    app_ram_start = limits["app_ram_start"]
    app_ram_end = app_ram_start + limits["app_ram_size"]
    rule = limits["ram_block"]
    if rule == CORTEX_M_MPU:
        block = max(1 << (needed - 1).bit_length(), CORTEX_M_MINIMUM_BLOCK_BYTES)
        start = next_multiple(app_ram_start, block // 2)
        return start if start + block <= app_ram_end else None
    if rule == RISCV_PMP_TOR:
        start = next_multiple(app_ram_start, RISCV_PMP_GRANULARITY_BYTES)
        return start if start + needed <= app_ram_end else None
    start = next_multiple(app_ram_start, ARMV8_M_MPU_GRANULARITY_BYTES)
    return start if start + next_multiple(needed, ARMV8_M_MPU_GRANULARITY_BYTES) <= app_ram_end else None


def ram_refusal(minimum_ram_size, fixed, limits):
    """Why the block of the app doesn't fit the rule of the board, or None. `check_ram` of the
    harness."""
    app_ram_start = limits["app_ram_start"]
    app_ram_end = app_ram_start + limits["app_ram_size"]
    if fixed is not None and not app_ram_start <= fixed < app_ram_end:
        return (
            f"is linked to use RAM from {fixed:#010x}, and the app RAM of the board is "
            f"{app_ram_start:#010x} to {app_ram_end:#010x}: link the app RAM at "
            f"{app_ram_start:#010x} (LIBTOCK_LINKER_RAM in libtock-rs; in libtock-c, the target "
            f"<architecture>.<flash address>.{app_ram_start:#010x})"
        )
    block = largest_ram_block(fixed, limits)
    needed = minimum_ram_size + limits["kernel_ram_bytes"]
    if needed <= block:
        return None
    limit = max(0, block - limits["kernel_ram_bytes"])
    if fixed is None:
        return (
            f"needs {minimum_ram_size} bytes of RAM, and an app on this board has at most "
            f"{limit} bytes: make the stack, the heap or the static data smaller"
        )
    better = first_ram_block_start(needed, limits)
    if better is None:
        return (
            f"needs {minimum_ram_size} bytes of RAM, an app linked at {fixed:#010x} has "
            f"{limit} bytes, and no address on this board has a block of that size: make "
            "the stack, the heap or the static data smaller"
        )
    return (
        f"needs {minimum_ram_size} bytes of RAM, and an app linked at {fixed:#010x} has "
        f"{limit} bytes: link the app RAM at {better:#010x} (LIBTOCK_LINKER_RAM "
        "in libtock-rs; in libtock-c, the last address of the target name), or make "
        "the stack, the heap or the static data smaller"
    )


def fit_refusal(tbf, limits):
    """Why the loader of a board with `limits` skips `tbf`, or None. The checks of `check_tbf` of
    the harness, in its order: the flash size, the kernel version, the fixed flash address and the
    RAM. Where the harness refuses first for another reason, None, and the Pi gives that refusal."""
    fields = tbf_fields(tbf)
    if fields is None:
        return None
    total_size = fields["total_size"]
    if total_size > limits["app_flash_size"]:
        return (
            f"is {total_size} bytes, and the app flash of the board is "
            f"{limits['app_flash_size']} bytes: make the app smaller"
        )
    if (
        not fields["enabled"]
        or fields["code_start"] > total_size
        or fields["entry_point"] >= total_size
    ):
        return None
    if fields["kernel_version"] is not None:
        major, minor = fields["kernel_version"]
        board_major, board_minor = limits["tock_kernel_major"], limits["tock_kernel_minor"]
        if major != board_major or minor > board_minor:
            return (
                f"needs Tock kernel {major}.{minor}, and the kernel of the board is Tock "
                f"{board_major}.{board_minor}: build the TAB with elf2tab "
                f"--kernel-major {board_major} --kernel-minor {board_minor}"
            )
    expected = limits["app_flash_start"] + fields["code_start"]
    if fields["fixed_flash"] is not None and fields["fixed_flash"] != expected:
        return (
            f"is linked to run its code from {fields['fixed_flash']:#010x}, and the board installs "
            f"it so that the code starts at {expected:#010x}: link the app flash at "
            f"{limits['app_flash_start']:#010x} (LIBTOCK_LINKER_FLASH in libtock-rs; in libtock-c, "
            f"the target <architecture>.{expected:#010x}.<RAM address>)"
        )
    return ram_refusal(fields["minimum_ram_size"], fields["fixed_ram"], limits)


def fit_refusals(tab, boards, entries):
    """`<board>: <name>.tbf <reason>` for each board whose loader skips its TBF of `tab`. The
    TBF of a board is the first of its `tbf_names` that the TAB holds."""
    files = tbf_files(tab)
    refusals = []
    for board in boards:
        entry = entries.get(board) or {}
        limits = preflight_limits(entry.get("preflight"))
        name = next((name for name in entry.get("tbf_names") or [] if name in files), None)
        if limits is None or name is None:
            continue
        reason = fit_refusal(files[name], limits)
        if reason is not None:
            refusals.append(f"{board}: {name}{TBF_SUFFIX} {reason}")
    return refusals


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
                    f"couldn't get the board list from the service after {failures} tries ({failure})",
                ) from failure
            say(f"try {failures} to get the board list couldn't reach the service ({failure})")
            sleep(SUBMIT_RETRY_WAIT_SECONDS)
    return [
        entry
        for entry in answer.get("boards") or []
        if isinstance(entry, dict) and isinstance(entry.get("board"), str)
    ]


def board_list(text, tab, check_fit=True):
    """The boards of the input `board`, in order. Each board that the service knows must take
    a TBF of `tab`. With `check_fit`, the TBF of each board must fit the preflight limits that
    the service gives for it."""
    boards = [] if text.strip() == ALL_BOARDS else [name for name in BOARD_SEPARATOR.split(text) if name]
    for board in boards:
        if boards.count(board) > 1:
            raise Ended(WORKFLOW_INCORRECT, f"the input board names {board} more than once")
    names = tbf_names_in(tab)
    entries = {entry["board"]: entry for entry in service_boards()}
    taken_names = {board: entry.get("tbf_names") or [] for board, entry in entries.items()}
    held = ", ".join(sorted(names)) or "no build"
    if text.strip() == ALL_BOARDS:
        boards = [board for board, taken in taken_names.items() if any(name in names for name in taken)]
        if not boards:
            raise Ended(
                WORKFLOW_INCORRECT,
                f"none of the boards can run your app file. It has {held}, and the README of "
                "hilshare/action lists the builds that each board takes",
            )
    for board in boards:
        taken = taken_names.get(board)
        if taken is not None and not any(name in names for name in taken):
            raise Ended(
                WORKFLOW_INCORRECT,
                f"your app file has no build for {board}. It has {held}, and {board} takes "
                f"{' or '.join(taken)}. Add a build for {board}, or take it out of the input board",
            )
    if check_fit:
        refusals = fit_refusals(tab, boards, entries)
        if refusals:
            raise Ended(
                DOES_NOT_FIT,
                "your app file doesn't fit, so nothing went to the boards: " + "; ".join(refusals),
            )
    return boards


def sentence_case(text):
    """`text` with a capital first letter, for a sentence that starts a summary paragraph."""
    return text[:1].upper() + text[1:]


def step_directory():
    """A new folder for this step under RUNNER_TEMP/hilshare. Two steps of one job with one app
    and one board then share no file."""
    parent = Path(os.environ["RUNNER_TEMP"]) / "hilshare"
    parent.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="step-", dir=parent))


def safe_name(text):
    """A name for a directory and an artifact."""
    return re.sub(r"[^A-Za-z0-9._-]", "-", text)


def heading(app):
    """`HILShare (my-app)` from the stem of the TAB path, or `HILShare` with no stem."""
    stem = safe_name(Path(app).stem) if app else ""
    return f"HILShare ({stem})" if stem else "HILShare"


def job_link(job_id):
    """`<a href="https://hilshare.dev/#job-0b0d9c8e">0b0d9c8e</a>`: the row of the job on the
    status page, for 24 h."""
    short_id = job_id[:8]
    return f'<a href="{SERVICE_URL}/#job-{short_id}">{short_id}</a>'


def within_share(summary, share_bytes):
    """`summary`, or its whole lines that fit in `share_bytes` of UTF-8 with a note line."""
    data = summary.encode("utf-8")
    if len(data) <= share_bytes:
        return summary
    note = (
        f"\n\nThe summary stops here, at its limit of {share_bytes} bytes. "
        "The artifact has the full log and the JUnit file."
    )
    end = data.rfind(b"\n", 0, share_bytes - len(note.encode("utf-8")) + 1)
    # A cut before a newline byte is a cut between two UTF-8 characters.
    return data[: max(end, 0)].decode("utf-8") + note


def report(answer, board, expected_exit, directory, prefix, summary_share_bytes, warn):
    """Prints and stores the result of a finished job. The exit code of the run, the exit code
    of the step for this board, and the summary of the board without its heading."""
    result = answer["result"]
    exit_code = result["exit_code"]
    directory.mkdir(parents=True, exist_ok=True)
    log = base64.b64decode(result["log_base64"])
    (directory / "hilshare.log").write_bytes(log)
    (directory / "hilshare-results.xml").write_text(result["junit"], encoding="utf-8")

    outcome = outcome_text(exit_code, expected_exit, run_seconds(answer))
    print_log(log, board, exit_code == expected_exit, outcome)
    board_summary = without_heading(within_share(result["summary"], summary_share_bytes))
    if exit_code == expected_exit:
        return exit_code, 0, board_summary
    meaning = EXIT_MEANINGS.get(exit_code, "unknown")
    if warn and exit_code in SERVICE_FAILURE_CODES:
        warn_service_failure(board, exit_code, meaning)
        return exit_code, 0, board_summary
    for sentence in junit_errors(result["junit"]):
        annotate(f"{prefix}{sentence}")
    annotate(
        f"{prefix}the run ended with exit {exit_code} ({meaning}), and this step expected exit "
        f"{expected_exit}. What to do: {README_URL}"
    )
    return exit_code, UNEXPECTED_PASS if exit_code == 0 else exit_code, board_summary


def obtain(tab, board, prefix, jobs, warn=False, remaining=None):
    """The job on `board` and the answer of the service for it in a final state. `jobs` gets
    the job when the service accepts it."""
    deadline = monotonic() + WAIT_LIMIT_SECONDS
    job = submit(tab, board, deadline, prefix, warn, remaining)
    jobs[board] = job
    short_id = job["job_id"][:8]
    say(f"{prefix}job {short_id} submitted" + ("" if prefix else f" to {board}"))
    answer = follow(job, deadline, prefix)
    state = answer.get("state")
    if state == "host_lost":
        raise Ended(HOST_LOST, f"the Pi lost job {short_id} on {board}. Try again")
    if state != "finished":
        raise Ended(JOB_ENDED_WITH_NO_RESULT, f"job {short_id} ended as {state}, with no result")
    return job, answer


def stored(answer, board, expected_exit, directory, prefix, summary_share_bytes, warn):
    """`report` under the print lock, with a result that is not valid as exit 26."""
    try:
        with PRINT_LOCK:
            return report(answer, board, expected_exit, directory, prefix, summary_share_bytes, warn)
    except (KeyError, TypeError, ValueError) as error:
        raise Ended(SERVICE_NOT_AVAILABLE, f"the service sent a result that isn't valid ({error!r})") from error


def run_board(tab, app, board, expected_exit, directory, warn, remaining):
    """One job on one board, under `### HILShare (my-app): nucleo-f411re PASS (exit 0) in 5 s`.
    The exit code of the run, and the exit code of the step."""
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
    exit_code, step_code, board_summary = stored(
        answer, board, expected_exit, directory, "", SUMMARY_LIMIT_BYTES, warn
    )
    outcome = outcome_text(exit_code, expected_exit, run_seconds(answer))
    write_summary(f"### {heading(app)}: {html.escape(board)} {outcome}\n")
    write_summary(f"Job {job_link(job['job_id'])}.\n")
    if exit_code == expected_exit != 0:
        write_summary(f"{expected_note(expected_exit)}\n")
    table = cross_board_table([board], {board: answer["result"]["junit"]})
    if table:
        write_summary(table)
    kernel_line = kernel_change_line({board: exit_code})
    if kernel_line is not None:
        write_summary(f"{kernel_line}\n")
    write_summary(board_block(board, exit_code == expected_exit, outcome, board_summary))
    return exit_code, step_code


def cancel_all(jobs):
    """Cancels each job at one time. The runner sends SIGKILL 7.5 s after SIGINT."""
    threads = [threading.Thread(target=cancel, args=(job,), daemon=True) for job in jobs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(CANCEL_TIMEOUT_SECONDS + 1)


def warn_service_failure(board, code, sentence):
    """The daily limit is the owner's own, so its warning names no problem on my side."""
    cause = "" if code == DAILY_LIMIT else " because of a problem on my side"
    print(f"::warning::{escape_data(f'{board}: no result{cause} (exit {code}): {sentence}')}")


def headline(app, boards, codes, expected_exit):
    """`### HILShare (my-app): all 5 boards passed`, or the count that gave `expected_exit` and
    the count that could not run because of a problem on the side of the host or the service."""
    total = len(boards)
    gave_expected = sum(1 for board in boards if codes[board] == expected_exit)
    not_run = sum(
        1 for board in boards if codes[board] != expected_exit and codes[board] in SERVICE_FAILURE_CODES
    )
    if expected_exit == 0:
        text = f"all {total} boards passed" if gave_expected == total else f"{gave_expected} of {total} boards passed"
    else:
        text = f"{gave_expected} of {total} boards gave the expected exit {expected_exit}"
    if not_run:
        text += f", {not_run} couldn't run"
    return f"### {heading(app)}: {text}\n"


def run_boards(tab, app, boards, expected_exit, codes, warn, remaining, listed=False):
    """Each board at one time, in a thread of its own. Each board prints its log when it ends;
    the summary follows list order after the last board ends. `listed`: the input board is a
    list, not all. The exit code of the step: that of the first board, in list order, that did
    not give `expected-exit`."""
    parent = step_directory() / safe_name(f"{Path(app).stem}-boards")
    share_bytes = max(0, SUMMARY_LIMIT_BYTES - TABLE_LIMIT_BYTES) // len(boards)
    jobs = {}
    answers = {}

    def obtain_into(board):
        try:
            _job, answer = obtain(tab, board, f"{board}: ", jobs, warn, remaining)
            say_end(board, answer, expected_exit)
            directory = parent / safe_name(f"{Path(app).stem}-{board}")
            answers[board] = (answer, stored(answer, board, expected_exit, directory, f"{board}: ", share_bytes, warn))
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

    step_codes = {}
    blocks = {}
    junits = {}
    for board in boards:
        try:
            answer = answers[board]
            if isinstance(answer, Exception):
                raise answer
            result, (codes[board], step_codes[board], board_summary) = answer
            junits[board] = result["result"]["junit"]
            outcome = outcome_text(codes[board], expected_exit, run_seconds(result))
            blocks[board] = (codes[board] == expected_exit, outcome, board_summary)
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
                f"{html.escape(sentence_case(ended.sentence))}.\n\nExit code {ended.code}. [What the exit codes mean]({README_URL}).",
            )

    write_summary(headline(app, boards, codes, expected_exit))
    if expected_exit != 0 and any(codes[board] == expected_exit for board in boards):
        write_summary(f"{expected_note(expected_exit)}\n")
    table = cross_board_table(boards, junits)
    if table:
        write_summary(table)
    kernel_line = kernel_change_line({board: codes[board] for board in boards})
    if kernel_line is not None:
        write_summary(f"{kernel_line}\n")
    for board in boards:
        closed, outcome, text = blocks[board]
        link = f" · job {job_link(jobs[board]['job_id'])}" if board in jobs else ""
        write_summary(board_block(board, closed, outcome, text, link))
    write_footer({board: codes[board] for board in boards}, expected_exit, remaining)
    if parent.exists():
        write_output("directory", parent)
        write_output("artifact-name", artifact_name(app, parent.name, boards, listed))
    first = next((board for board in boards if step_codes[board] != 0), None)
    write_output("exit-code", codes[boards[0] if first is None else first])
    return 0 if first is None else step_codes[first]


def artifact_name(app, directory_name, boards, listed):
    """`hilshare-<directory>`. A step with a list of boards adds the boards, so two steps of a
    job with one TAB and other boards keep two artifacts."""
    if not listed or len(boards) == 1:
        return f"hilshare-{directory_name}"
    return f"hilshare-{safe_name(Path(app).stem + '-' + '-'.join(boards))}"


def read_tab(app):
    """The TAB file, at most TAB_LIMIT_BYTES."""
    try:
        with open(app, "rb") as file:
            tab = file.read(TAB_LIMIT_BYTES + 1)
    except OSError as error:
        raise Ended(
            WORKFLOW_INCORRECT, f"this step can't read your app file: {error}. Check the path in the input app"
        ) from error
    if len(tab) > TAB_LIMIT_BYTES:
        raise Ended(
            REFUSED,
            f"your app file is over {TAB_LIMIT_BYTES} bytes (1 MiB), the limit of the service. "
            "Build one app file for each board",
        )
    return tab


def run(app, board_text, expected_exit_text, codes, service_failure="fail", remaining=None):
    """The whole action. The exit code of the step. `codes` gets the exit code of each board
    that the step tried, and `remaining` the submissions that remain today."""
    remaining = [] if remaining is None else remaining
    if not board_text.strip():
        raise Ended(WORKFLOW_INCORRECT, "the input board is empty. Give a board, a list of boards, or all")
    if not re.fullmatch("[0-9]+", expected_exit_text) or (
        int(expected_exit_text) > HIGHEST_HARNESS_CODE
    ):
        raise Ended(
            WORKFLOW_INCORRECT,
            f"the input expected-exit is {expected_exit_text!r}. Use a number from 0 to {HIGHEST_HARNESS_CODE}",
        )
    expected_exit = int(expected_exit_text)
    if service_failure not in ("fail", "warn"):
        raise Ended(WORKFLOW_INCORRECT, f"the input service-failure is {service_failure!r}. Use fail or warn")
    warn = service_failure == "warn"
    if not has_token_request():
        if is_fork_or_dependabot():
            print(f"::notice::{escape_data(FORK_NOTICE)}")
            write_summary(f"### {heading(app)}: skipped for this pull request\n\n{FORK_NOTICE}\n")
            write_summary(f"[Board status]({SERVICE_URL})")
            write_output("exit-code", "")
            return 0
        raise Ended(WORKFLOW_INCORRECT, NO_TOKEN_SENTENCE)
    tab = read_tab(app)
    boards = board_list(board_text, tab, check_fit=expected_exit != DOES_NOT_FIT)
    if len(boards) > 1:
        return run_boards(
            tab, app, boards, expected_exit, codes, warn, remaining, board_text.strip() != ALL_BOARDS
        )

    board = boards[0]
    directory = step_directory() / safe_name(f"{Path(app).stem}-{board}")
    try:
        exit_code, step_code = run_board(tab, app, board, expected_exit, directory, warn, remaining)
    except Cancelled:
        codes[board] = JOB_ENDED_WITH_NO_RESULT
        raise
    except Ended as ended:
        codes[board] = ended.code
        say(f"{board}: NOT RUN (exit {ended.code})")
        raise
    codes[board] = exit_code
    write_footer({board: exit_code}, expected_exit, remaining)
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
    where = "" if board_text.strip() == ALL_BOARDS else f" on {html.escape(board_text)}"
    write_summary(
        f"### {heading(os.environ.get('APP', ''))}: couldn't run{where}\n\n"
        f"{html.escape(sentence_case(ended.sentence))}.\n\n"
        f"Exit code {ended.code}. [What the exit codes mean]({README_URL}).\n"
    )
    write_footer({}, 0, remaining)
    return 0 if warned else ended.code


def main():
    signal.signal(signal.SIGINT, raise_cancelled)
    signal.signal(signal.SIGTERM, raise_cancelled)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    return act()


if __name__ == "__main__":
    sys.exit(main())
