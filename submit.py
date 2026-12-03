#!/usr/bin/env python3
"""Submits a TAB to the HILShare service, follows the job and reports the run.

README.md has the exit codes.
"""

import base64
import io
import json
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
from http.client import HTTPException
from pathlib import Path
from time import monotonic, sleep

SERVICE_URL = "https://hilshare.anmolkathail.workers.dev"
OIDC_AUDIENCE = "hilshare"
# Cloudflare can refuse the default User-Agent of urllib.
USER_AGENT = "hilshare-action/1"
README_URL = "https://github.com/hilshare/action#exit-codes"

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

JOB_KEYS = ("job_id", "job_token", "poll_after_seconds")
# fullmatch, not `$`: `$` also matches before a final newline.
JOB_ID = re.compile("[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
BOARD_ERRORS = {"board_offline", "board_missing", "board_paused"}
WAIT_ERRORS = {"board_offline", "board_missing", "queue_full"}
TRANSIENT_ERRORS = {"key_set_unavailable", "account_lookup_failed", "internal_error"}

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


def oidc_token():
    """A new token: the service accepts each token one time, and a refusal also uses it."""
    url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
    request_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not url or not request_token:
        raise Ended(
            WORKFLOW_INCORRECT,
            "the job has no OIDC token; add `permissions: id-token: write` to the job, "
            "and skip this step for a pull request from a fork",
        )
    status, answer = send("GET", f"{url}&audience={OIDC_AUDIENCE}", request_token)
    if status != 200 or not answer.get("value"):
        raise Unavailable(f"GitHub gave no OIDC token: HTTP {status}")
    return answer["value"]


def submit(tab, board, deadline, prefix=""):
    """The job that the service accepted. Waits on owner_busy until `deadline`."""
    url = f"{SERVICE_URL}/v1/jobs?board={urllib.parse.quote(board, safe='')}"
    board_deadline = monotonic() + BOARD_WAIT_LIMIT_SECONDS
    attempts = 0
    while True:
        attempts += 1
        try:
            status, answer = send("POST", url, oidc_token(), tab, SUBMIT_TIMEOUT_SECONDS)
            error = answer.get("error")
            if status == 201 and all(answer.get(key) for key in JOB_KEYS):
                if not isinstance(answer["job_id"], str) or not JOB_ID.fullmatch(answer["job_id"]):
                    raise Ended(SERVICE_NOT_AVAILABLE, "the service gave a job ID that is not a UUID")
                return answer
            if error == "owner_busy":
                if monotonic() + SUBMIT_AGAIN_WAIT_SECONDS >= deadline:
                    raise Ended(
                        WAIT_LIMIT,
                        f"the owner still has another job after {WAIT_LIMIT_SECONDS // 60} minutes",
                    )
                say(f"{prefix}the owner has another job; this step waits and submits again")
                sleep(SUBMIT_AGAIN_WAIT_SECONDS)
                attempts = 0
                continue
            message = answer.get("message", "the answer has no sentence")
            if error in WAIT_ERRORS and monotonic() + SUBMIT_AGAIN_WAIT_SECONDS < board_deadline:
                say(f"{prefix}{message}; this step waits and submits again")
                sleep(SUBMIT_AGAIN_WAIT_SECONDS)
                attempts = 0
                continue
            if error == "queue_full":
                raise Ended(QUEUE_FULL, message)
            if error in BOARD_ERRORS:
                raise Ended(BOARD_NOT_AVAILABLE, message)
            if error == "daily_limit":
                raise Ended(DAILY_LIMIT, message)
            if error is None or error in TRANSIENT_ERRORS or status >= 500:
                raise Unavailable(f"HTTP {status}: {message}")
            raise Ended(REFUSED, f"the service refused the job ({error}): {message}")
        except Unavailable as failure:
            if attempts >= SUBMIT_ATTEMPTS:
                raise Ended(
                    SERVICE_NOT_AVAILABLE,
                    f"the service gave no answer after {attempts} attempts: {failure}",
                ) from failure
            say(f"{prefix}attempt {attempts} failed: {failure}")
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
        say(f"the cancel got no answer: {failure}")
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
                raise Ended(JOB_ENDED_WITH_NO_RESULT, f"the service no longer has job {short_id}")
            if status != 200:
                raise Unavailable(f"HTTP {status}: {answer.get('message')}")
        except Unavailable as failure:
            failures += 1
            if failures >= POLL_ATTEMPTS:
                raise Ended(
                    SERVICE_NOT_AVAILABLE,
                    f"no status for job {short_id} after {failures} attempts: {failure}",
                ) from failure
            say(f"{prefix}status attempt {failures} failed: {failure}")
            wait_seconds = POLL_RETRY_WAIT_SECONDS
            continue
        failures = 0
        state = answer.get("state")
        current = f"position {answer.get('position')}" if state == "queued" else state
        if current != progress:
            say(f"{prefix}job {short_id}: {current}")
            progress = current
        if monotonic() >= deadline + RUNNING_LIMIT_SECONDS:
            raise Ended(HOST_LOST, f"job {short_id} has no result after the wait limit")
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


def print_log(log):
    """An app wrote this text, so a stop-commands guard keeps it from the runner."""
    guard = secrets.token_hex(16)
    print(f"::stop-commands::{guard}")
    print(printable(log))
    print(f"::{guard}::")


def junit_errors(junit):
    """One sentence for each failed check or run error that the harness wrote."""
    try:
        root = ElementTree.fromstring(junit)
    except ElementTree.ParseError:
        return []
    sentences = []
    for testcase in root.iter("testcase"):
        for failure in testcase.iter("failure"):
            sentences.append(f"{testcase.get('name')}: {failure.get('message')}")
        for error in testcase.iter("error"):
            sentences.append(error.get("message", ""))
    return sentences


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
        raise Ended(WORKFLOW_INCORRECT, f"the TAB is not a tar archive: {error}") from error


def boards_for(tab):
    """Each board of the service that takes a TBF of `tab`, in the order of the status data."""
    names = tbf_names_in(tab)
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
                    f"the service gave no board list after {failures} attempts: {failure}",
                ) from failure
            say(f"status attempt {failures} failed: {failure}")
            sleep(SUBMIT_RETRY_WAIT_SECONDS)
    boards = []
    for entry in answer.get("boards") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("board"), str):
            continue
        if any(name in names for name in entry.get("tbf_names") or []):
            boards.append(entry["board"])
    if not boards:
        held = ", ".join(sorted(names)) or "no TBF"
        raise Ended(
            WORKFLOW_INCORRECT,
            f"no board of the service takes a TBF of this TAB, which holds {held}",
        )
    return boards


def board_list(text, tab):
    """The boards of the input `board`, in order."""
    if text.strip() == ALL_BOARDS:
        return boards_for(tab)
    boards = [name for name in BOARD_SEPARATOR.split(text) if name]
    for name in boards:
        if boards.count(name) > 1:
            raise Ended(WORKFLOW_INCORRECT, f"the input `board` names {name} more than one time")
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


def report(job, answer, board, expected_exit, directory, prefix, summary_share_bytes):
    """Prints and stores the result of a finished job. The exit code of the run, and the exit
    code of the step for this board."""
    result = answer["result"]
    exit_code = result["exit_code"]
    directory.mkdir(parents=True, exist_ok=True)
    log = base64.b64decode(result["log_base64"])
    (directory / "hilshare.log").write_bytes(log)
    (directory / "hilshare-results.xml").write_text(result["junit"], encoding="utf-8")

    print_log(log)
    write_summary(within_share(result["summary"], summary_share_bytes))
    write_summary(f"Job `{job['job_id'][:8]}`. [Service status]({SERVICE_URL}).")
    if exit_code == expected_exit:
        say(f"{prefix}the run ended at exit code {exit_code}, as expected")
        if expected_exit != 0:
            write_summary(
                f"\nThis run expected exit {expected_exit} and got it. "
                "The red above is the fixture, not a regression."
            )
        return exit_code, 0
    for sentence in junit_errors(result["junit"]):
        annotate(f"{prefix}{sentence}")
    annotate(
        f"{prefix}the run ended at exit code {exit_code} and expected {expected_exit}; {README_URL}"
    )
    return exit_code, UNEXPECTED_PASS if exit_code == 0 else exit_code


def obtain(tab, board, prefix, jobs):
    """The job on `board` and the answer of the service for it in a final state. `jobs` gets
    the job when the service accepts it."""
    deadline = monotonic() + WAIT_LIMIT_SECONDS
    job = submit(tab, board, deadline, prefix)
    jobs[board] = job
    say(f"{prefix}job {job['job_id'][:8]}: submitted to {board}")
    answer = follow(job, deadline, prefix)
    state = answer.get("state")
    if state == "host_lost":
        raise Ended(HOST_LOST, f"the host of {board} lost job {job['job_id'][:8]}; run the job again")
    if state != "finished":
        raise Ended(JOB_ENDED_WITH_NO_RESULT, f"job {job['job_id'][:8]} is {state}, with no result")
    return job, answer


def stored(job, answer, board, expected_exit, directory, prefix, summary_share_bytes):
    """`report`, with a result that is not valid as exit 26."""
    try:
        return report(job, answer, board, expected_exit, directory, prefix, summary_share_bytes)
    except (KeyError, TypeError, ValueError) as error:
        raise Ended(SERVICE_NOT_AVAILABLE, f"the result is not valid: {error!r}") from error


def run_board(tab, board, expected_exit, directory):
    """One job on one board. The exit code of the run, and the exit code of the step."""
    jobs = {}
    try:
        job, answer = obtain(tab, board, "", jobs)
    except Cancelled:
        if board in jobs:
            cancel(jobs[board])
        raise
    finally:
        if board in jobs:
            write_output("job-id", jobs[board]["job_id"])
    return stored(job, answer, board, expected_exit, directory, "", SUMMARY_LIMIT_BYTES)


def cancel_all(jobs):
    """Cancels each job at one time. The runner sends SIGKILL 7.5 s after SIGINT."""
    threads = [threading.Thread(target=cancel, args=(job,), daemon=True) for job in jobs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(CANCEL_TIMEOUT_SECONDS + 1)


def run_boards(tab, app, boards, expected_exit, codes):
    """Each board at one time, in a thread of its own. The output and the summary follow list
    order after the last board ends. The exit code of the step: that of the first board, in
    list order, that did not give `expected-exit`."""
    parent = Path(os.environ["RUNNER_TEMP"]) / "hilshare" / safe_name(f"{Path(app).stem}-boards")
    jobs = {}
    answers = {}

    def obtain_into(board):
        try:
            answers[board] = obtain(tab, board, f"{board}: ", jobs)
        except Exception as error:  # The main thread raises it again.
            answers[board] = error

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
    for board in boards:
        directory = parent / safe_name(f"{Path(app).stem}-{board}")
        try:
            answer = answers[board]
            if isinstance(answer, Exception):
                raise answer
            job, result = answer
            codes[board], step_codes[board] = stored(
                job,
                result,
                board,
                expected_exit,
                directory,
                f"{board}: ",
                SUMMARY_LIMIT_BYTES // len(boards),
            )
        except Ended as ended:
            codes[board] = step_codes[board] = ended.code
            annotate(f"{board}: {ended.sentence}")
            write_summary(
                f"### HILShare — {board} — NOT RUN\n\n{ended.sentence}\n\n"
                f"Exit code {ended.code}. [The exit codes]({README_URL})."
            )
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
        raise Ended(WORKFLOW_INCORRECT, f"the TAB cannot be read: {error}") from error
    if len(tab) > TAB_LIMIT_BYTES:
        raise Ended(REFUSED, f"the TAB is above {TAB_LIMIT_BYTES} bytes, the limit of the service")
    return tab


def run(app, board_text, expected_exit_text, codes):
    """The whole action. The exit code of the step. `codes` gets the exit code of each board
    that the step tried."""
    if not board_text.strip():
        raise Ended(WORKFLOW_INCORRECT, "the input `board` is empty")
    if not re.fullmatch("[0-9]+", expected_exit_text) or (
        int(expected_exit_text) > HIGHEST_HARNESS_CODE
    ):
        raise Ended(WORKFLOW_INCORRECT, f"expected-exit is {expected_exit_text!r}, not 0 to 11")
    expected_exit = int(expected_exit_text)
    tab = read_tab(app)
    boards = board_list(board_text, tab)
    if len(boards) > 1:
        return run_boards(tab, app, boards, expected_exit, codes)

    board = boards[0]
    directory = Path(os.environ["RUNNER_TEMP"]) / "hilshare" / safe_name(f"{Path(app).stem}-{board}")
    try:
        exit_code, step_code = run_board(tab, board, expected_exit, directory)
    except Cancelled:
        codes[board] = JOB_ENDED_WITH_NO_RESULT
        raise
    except Ended as ended:
        codes[board] = ended.code
        raise
    codes[board] = exit_code
    write_output("directory", directory)
    write_output("artifact-name", f"hilshare-{directory.name}")
    write_output("exit-code", exit_code)
    return step_code


def act():
    """Runs the action from its environment. The exit code of the step."""
    board_text = os.environ["BOARD"]
    codes = {}
    try:
        return run(os.environ["APP"], board_text, os.environ["EXPECTED_EXIT"], codes)
    except Cancelled:
        ended = Ended(JOB_ENDED_WITH_NO_RESULT, "the workflow was cancelled")
    except Ended as error:
        ended = error
    finally:
        write_output("exit-codes", json.dumps(codes, separators=(",", ":")))
    annotate(ended.sentence)
    write_output("exit-code", ended.code)
    write_summary(
        f"### HILShare — {board_text} — NOT RUN\n\n{ended.sentence}\n\n"
        f"Exit code {ended.code}. [The exit codes]({README_URL})."
    )
    return ended.code


def main():
    signal.signal(signal.SIGINT, raise_cancelled)
    signal.signal(signal.SIGTERM, raise_cancelled)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    return act()


if __name__ == "__main__":
    sys.exit(main())
