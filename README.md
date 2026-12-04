# HILShare

HILShare runs a Tock app on a physical board and reports the result as a check on your workflow.
You need no board, no token and no secret. Your workflow builds a TAB, the app file of Tock, on a
hosted runner. This action sends the TAB to the HILShare service, and a host installs it on the
board. The action then prints what the board printed, and exits with the exit code of the run.

The app decides pass or fail. [SPECS.md](SPECS.md) gives the lines that an app must print. The
[Rust template](https://github.com/hilshare/template-rust) and the
[C++ template](https://github.com/hilshare/template-cpp) are the fastest way to start.
[hilshare/examples](https://github.com/hilshare/examples) has six apps made from the templates,
each with a library, on the five boards.

The boards are an ST Nucleo-F411RE, a Raspberry Pi Pico 2, a Seeed Studio XIAO ESP32-C3, a Nordic
nRF52840-DK and an ST Nucleo-H753ZI, each with a HILShare Tock kernel. Each run is an unprivileged
Tock process. The
[status page](https://hilshare.dev) shows the boards and the queue.

| Board | Core | TBF names, in order |
|---|---|---|
| `nucleo-f411re` | Cortex-M4F at 100 MHz | `cortex-m4` |
| `raspberry-pi-pico-2` | Cortex-M33 at 150 MHz | `cortex-m4.0x10040080.0x20008000`, then `cortex-m4` |
| `xiao-esp32c3` | RV32IMC at 160 MHz | `rv32imc.0x42100080.0x3FCA0000` |
| `nrf52840-dk` | Cortex-M4F at 64 MHz | `cortex-m4.0x00040080.0x20010000`, then `cortex-m4` |
| `nucleo-h753zi` | Cortex-M7 at 400 MHz | `cortex-m7`, then `cortex-m4` |

A run installs the first TBF of the list that the TAB holds. A position-independent `cortex-m4.tbf`
of libtock-c thus runs on each Arm board.

A run tests code that computes. The kernel gives an app a console, a cycle counter, the clock rate
and an alarm. An app cannot use a peripheral, an interrupt or a register of the core, so a driver, an
RTOS or a HAL does not run here.

On the Nucleo-F411RE, the Raspberry Pi Pico 2 and the nRF52840-DK, the FPU is on, and an app can
build for `thumbv7em-none-eabihf`. That FPU is single precision, so `f64` stays in software. On the
Nucleo-H753ZI, the FPU is double precision: a C or C++ app built with `-mfloat-abi=softfp
-mfpu=fpv5-d16` runs `f64` in hardware. The XIAO ESP32-C3 has no FPU.

## Use

```yaml
permissions:
  contents: read
  id-token: write

steps:
  - uses: hilshare/action@v1
    with:
      app: target/tab/my-app.tab
      board: nucleo-f411re
```

To run on more than one board, give a list. The jobs run at one time, one job on each board:

```yaml
      board: nucleo-f411re, raspberry-pi-pico-2, xiao-esp32c3, nrf52840-dk, nucleo-h753zi
```

`board: all` runs on each board that takes a TBF of the TAB.

The job needs `id-token: write`. The service identifies your account with the OIDC token of the job.
If your organization limits actions, it must allow `hilshare/action`.

A pull request from a fork or from Dependabot gets no OIDC token. Add this condition to the step, so
the check stays green, and the app gets its board run after the merge:

```yaml
if: ${{ github.event_name != 'pull_request' || (github.event.pull_request.head.repo.full_name == github.repository && github.event.pull_request.user.login != 'dependabot[bot]') }}
```

## A required check

A required check goes red when the board is offline, and that stops each merge. Exit codes 20, 21,
23, 24, 25, 26 and 29 do not come from your app. To let them pass, use these two steps:

```yaml
- name: Run on the board
  id: board
  continue-on-error: true
  uses: hilshare/action@v1
  with:
    app: target/tab/my-app.tab
    board: nucleo-f411re
- name: Judge the run
  shell: bash
  env:
    EXIT_CODE: ${{ steps.board.outputs.exit-code }}
  run: |
    case "$EXIT_CODE" in
      20|21|23|24|25|26|29) echo "::warning::no board result, exit $EXIT_CODE" ;;
      *) exit "$EXIT_CODE" ;;
    esac
```

## Inputs

| Input | Required | Description |
|---|---|---|
| `app` | yes | The path of the TAB |
| `board` | yes | The board, for example `nucleo-f411re`. A list, separated by commas or white space, runs on each board at one time. `all` runs on each board that takes a TBF of the TAB |
| `expected-exit` | no | The exit code that the run must give, from 0 to 11. The default is 0. Set it to 1 or 9 for an app that must fail or fault |

## Outputs

| Output | Description |
|---|---|
| `exit-code` | The exit code of the run, or the exit code of the action. With more than one board, the code of the first board, in list order, that did not give `expected-exit` |
| `exit-codes` | A JSON object of each board that the step tried and its exit code, for example `{"nucleo-f411re":0,"xiao-esp32c3":1}` |
| `job-id` | The ID of the job. It is empty if the service accepted no job. With more than one board, the IDs in the order of the boards, separated by commas |

The step summary shows the checks and the kernel statistics of each board. For one board, the
artifact `hilshare-<TAB name>-<board>` holds the log of the board and the JUnit file for 7 days.
For more than one board, the artifact `hilshare-<TAB name>-boards` holds one directory for each
board.

With more than one board, the log and the summary of each board come in list order after the last
board ends.

## Exit codes

If the run gives `expected-exit`, the step exits 0. In all other cases, the step exits with one of
these codes. With more than one board, each board runs, and the step exits with the code of the
first board, in list order, that did not give `expected-exit`.

| Code | Description |
|---|---|
| 1 | The app reported `HILSHARE_RESULT=FAIL` |
| 2 | The TAB fails preflight. An app that asks for too much RAM gives this code. The sentence names the correction |
| 3 | The console closed, the host did not find the board, or the console gave no boot line |
| 4 | The install command, the reset command or the kernel memory command failed |
| 5 | The app did not start a run, or the kernel did not load it. The sentence gives the reason of the kernel |
| 6 | The app started a run and did not complete it. A panic, an `assert` and a hang give this code |
| 7 | The board printed a line that [SPECS.md](SPECS.md) does not describe |
| 8 | All attempts failed without a verdict |
| 9 | The app faulted. A stack overflow also gives this code |
| 10 | The board is not provisioned, or its kernel version is incorrect |
| 11 | The kernel panicked |
| 20 | The queue of the board stayed full for 10 minutes. Run the job again later |
| 21 | The board stayed offline or missing for 10 minutes, or it is paused. The status page shows it |
| 22 | The service refused the job, or the TAB is above 1 MiB, the limit of the service. The sentence gives the reason |
| 23 | The host lost the job. Run the job again |
| 24 | The job did not reach the board in 60 minutes |
| 25 | The job ended with no result: it expired, or it was cancelled |
| 26 | The service did not answer, or Cloudflare stopped it at its spending limit (error 1103). Run the job again later |
| 27 | The workflow is incorrect: no `id-token: write`, no TAB, an empty `board`, a board named two times, an incorrect `expected-exit`, or no `python3` on the runner. With `all`: a file that is not a TAB, or a TAB with no TBF of a board |
| 28 | The run gave 0, and `expected-exit` is not 0 |
| 29 | The owner submitted its 60 jobs of the day |

## Limits

| Limit | Value |
|---|---|
| TAB | 1 MiB. An Arm TBF pads to a power of two, so the TBFs of a large app for five boards can pass this limit. Then build one TAB for each board, and run one step for each TAB |
| A run | 10 s from the boot line to the exit line. An app with no start marker gets 3 attempts if the kernel printed no start line, and 1 attempt, at exit code 5, after a start line. The start line is `␞HILSHARE_KERNEL_APP_START`. [SPECS.md](SPECS.md) gives each case |
| Log, JUnit file, summary | 1 MiB each. Above this limit, the service keeps the first part of the file, and a line in the file says so. The exit code does not change |
| Step summary | 1000000 bytes, in equal parts for the boards of the step. Above its part, the summary of a board stops at a whole line, with a note |
| Jobs of one owner | 1 on each board, in the queue or on the board. The action waits and submits again |
| Submissions of one owner | 60 in a day, from 00:00 UTC, for all repositories of the owner. Each board of a step is one submission. A cancelled or expired job counts. A refused submission does not count |
| Queue | 25 jobs for each board |
| Stored files of one owner | 25 MB after compression: the TABs and the results of the jobs of the owner. The service deletes the log, the JUnit file and the summary 2 hours after the end of the job. Above this limit, the step exits with 22 |
| Age of the owner account | 30 days |
| The wait of the action | 60 minutes in the queue, and 10 minutes for an outage, for each board |

The job of your workflow waits while its job is in the queue. A private repository pays for those
minutes.

The service can run one job at a time on each board. A result is advisory. Do not use it as the only
check on code that can cause harm. The operator can read your app while the job runs, so do not submit
an app that you cannot show to the operator.

## Stability

The contract in [SPECS.md](SPECS.md) grows by new keys, new lines and new fault reasons only.
Version 12 is the one exception: it adds limits for a line, a check, a capture and a package name. An
app that follows the contract today continues to work. A `v1` release keeps each input, each output and
each exit code. Each kernel version change gets a release note here first, because a change of the
kernel can turn a budget red with no commit of yours.

## Terms

Each submission accepts the [terms](TERMS.md). They say what the service stores.

## Contribute

Each contribution needs a signature on the contributor licence agreement.
[CONTRIBUTING.md](CONTRIBUTING.md) says why.

## Licence

This repository is open source under the [Apache License 2.0](LICENSE). The template repositories
are also under that licence. The licence covers these repositories, and not the HILShare service,
the harness or the kernel.

HILShare is a trademark of Anmol Kathail. The licence gives no right to the name. A fork must use a
different name.
