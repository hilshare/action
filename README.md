# HILShare

[![Tested on HILShare](https://img.shields.io/badge/tested_on-HILShare-2457c5)](https://hilshare.dev)

![The Raspberry Pi 500, the USB hub and the five dev boards on my desk](https://raw.githubusercontent.com/hilshare/.github/main/profile/boards.jpg)

*the gang's all here*

If you are a hobbyist/student writing embedded code, a common cheap test is running it on emulation. What you _really_ want is to run on real hardware. But access to hardware takes money, time and other setup costs upfront. For people who'd rather not deal with that, I figured heck, why don't I put five different boards on a Pi and open it to the world? Did I mention it's FREE? I connected it to github actions so you can natively add it as a simple CI step in your pipelines. To the end user, the experience is the same as any other pipeline step - you define your tests and HILShare takes care of the rest. It queues your stuff on your desired list of boards, runs it, and gives you the pass/fail results directly on your pipeline. You can monitor the queue here: https://hilshare.dev/

Your code runs as a Tock app. Tock is a small operating system that keeps your code away from the
hardware, so a bug in your code cannot break a board. Your app file is a TAB, the file that
elf2tab makes. It holds one build, a TBF, for each board.

The fastest start is the [Rust template](https://github.com/hilshare/template-rust) or the
[C++ template](https://github.com/hilshare/template-cpp). [hilshare/examples](https://github.com/hilshare/examples)
has six apps made from them, each with a real library, on the five boards. The
[status page](https://hilshare.dev) shows the boards and the queue, and
[Show and tell](https://github.com/orgs/hilshare/discussions/categories/show-and-tell) shows what
other people made.

The app decides pass or fail. [SPECS.md](SPECS.md) gives the lines that an app must print.

## What is on my bench

| Board | Core and clock | FPU | Caches | Timeslice | Most RAM for an app |
|---|---|---|---|---|---|
| `nucleo-f411re` | Cortex-M4F at 100 MHz | On, single precision | Flash prefetch, instruction cache and data cache on | 100 ms | 64408 bytes |
| `raspberry-pi-pico-2` | Cortex-M33 at 150 MHz | On, single precision | XIP cache on: code runs from external flash | 100 ms | 498552 bytes |
| `xiao-esp32c3` | RV32IMC at 160 MHz | None | Instruction cache on: code runs from external flash | 100 ms | 256448 bytes |
| `nrf52840-dk` | Cortex-M4F at 64 MHz | On, single precision | Flash cache off | 100 ms | 129944 bytes |
| `nucleo-h753zi` | Cortex-M7 at 400 MHz | On, double precision | Instruction cache on, data cache off | 40 ms | 64184 bytes |

The timeslice is the time that the app runs before the kernel takes the CPU for a short time.
"Most RAM for an app" is the largest `minimum_ram_size` that the board takes.

Each board has one build name, or a list in order:

| Board | Core | TBF names (the builds that the board takes), in order |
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

The job needs `id-token: write`. With it, GitHub gives the job a sign-in token (an OIDC token),
and the service knows your account from it.
If your organization limits actions, it must allow `hilshare/action`.

A pull request from a fork or from Dependabot gets no sign-in token from GitHub. The action then
prints a notice, the check stays green, and the boards run after the merge. Your workflow needs no
`if:` line for it.

## A required check

If the check is required, an offline board stops each merge. Set `service-failure: warn`. Then a
run that the service could not do gives a warning, and the step stays green. A failed check, a
crash and each other result of your app stay red. With a list of boards, each board counts on its
own, so a failed check on one board stays red when another board is offline.

```yaml
- uses: hilshare/action@v1
  with:
    app: target/tab/my-app.tab
    board: all
    service-failure: warn
```

## Inputs

| Input | Required | Description |
|---|---|---|
| `app` | yes | The path of the TAB |
| `board` | yes | The board, for example `nucleo-f411re`. A list, separated by commas or white space, runs on each board at one time. `all` runs on each board that takes a TBF of the TAB |
| `expected-exit` | no | The exit code that the run must give, from 0 to 11. The default is 0. Set it to 1 or 9 for an app that must fail or fault |
| `service-failure` | no | `fail` or `warn`. With `warn`, exit codes 20, 21, 23, 24, 25, 26 and 29 give a warning and a green step, and an offline board ends the step at once. The default is `fail` |

## Outputs

| Output | Description |
|---|---|
| `exit-code` | The exit code of the run, or the exit code of the action. With more than one board, the code of the first board, in list order, that did not give `expected-exit`. Empty for a pull request from a fork |
| `exit-codes` | A JSON object of each board that the step tried and its exit code, for example `{"nucleo-f411re":0,"xiao-esp32c3":1}` |
| `job-id` | The ID of the job. It is empty if the service accepted no job. With more than one board, the IDs in the order of the boards, separated by commas |

The log of each board is in a group that you can open. The step summary shows the checks of
each board. With more than one board, it starts with one table of the time of each check on
each board, and each board has a block that you can open. The step also prints the runs that
you have left today, for example `52 of 60 runs left today`.

The log and the JUnit file have two copies. The artifact of the step keeps them for 7 days: for
one board, `hilshare-<TAB name>-<board>`, and for more than one board,
`hilshare-<TAB name>-boards`, with one directory for each board. The service keeps its own copy
for 2 hours.

With more than one board, the log and the summary of each board come in list order after the last
board ends.

## Exit codes

If the run gives `expected-exit`, the step exits 0. In all other cases, the step exits with one of
these codes. With more than one board, each board runs, and the step exits with the code of the
first board, in list order, that did not give `expected-exit`.

| Code | Description |
|---|---|
| 1 | The app reported `HILSHARE_RESULT=FAIL` |
| 2 | The TAB fails preflight. An app that asks for too much RAM gives this code. The error message tells you the fix |
| 3 | The console closed, the host did not find the board, or the console gave no boot line |
| 4 | The install command, the reset command or the kernel memory command failed |
| 5 | The app did not start a run, or the kernel did not load it. The error message gives the reason of the kernel |
| 6 | The app started a run and did not complete it. A panic, an `assert` and a hang give this code |
| 7 | The board printed a line that [SPECS.md](SPECS.md) does not describe |
| 8 | All attempts failed without a verdict |
| 9 | The app faulted. A stack overflow also gives this code |
| 10 | The board is not provisioned, or its kernel version is incorrect |
| 11 | The kernel panicked |
| 20 | The queue of the board stayed full for 10 minutes. Run the job again later |
| 21 | The board stayed offline or missing for 10 minutes, or it is paused. The status page shows it |
| 22 | The service refused the job, or the TAB is above 1 MiB, the limit of the service. The error message gives the reason |
| 23 | The host lost the job. Run the job again |
| 24 | The job did not reach the board in 60 minutes |
| 25 | The job ended with no result: it expired, or it was cancelled |
| 26 | The service did not answer, or Cloudflare stopped it at its spending limit (error 1103). Run the job again later |
| 27 | The workflow is incorrect: no `id-token: write`, no TAB, an empty `board`, a board named two times, a named board with no build in the app file, an incorrect `expected-exit`, no `python3` on the runner, or an incorrect `service-failure`. With `all`: a file that is not a TAB, or a TAB with no TBF of a board |
| 28 | The run gave 0, and `expected-exit` is not 0 |
| 29 | The owner submitted its 60 jobs of the day |

## Limits

| Limit | Value |
|---|---|
| TAB | 1 MiB. An Arm TBF pads to a power of two, so the TBFs of a large app for five boards can pass this limit. Then build one TAB for each board, and run one step for each TAB |
| A run | 10 s from the boot line to the exit line. An app with no start marker gets 3 attempts if the kernel printed no start line, and 1 attempt, at exit code 5, after a start line. The start line is `␞HILSHARE_KERNEL_APP_START`. [SPECS.md](SPECS.md) gives each case |
| Log, JUnit file, summary | 1 MiB each. Above this limit, the service keeps the first part of the file, and a line in the file says so. The exit code does not change. The artifact of the step keeps its own copy for 7 days |
| Step summary | 1000000 bytes, in equal parts for the boards of the step. Above its part, the summary of a board stops at a whole line, with a note |
| Jobs of one owner | 1 on each board, in the queue or on the board. The action waits and submits again |
| Submissions of one owner | 60 in a day, from 00:00 UTC, for all repositories of the owner. Each board of a step is one submission. A cancelled or expired job counts. A refused submission does not count |
| Queue | 25 jobs for each board |
| Stored files of one owner | 25 MB after compression: the TABs and the results of the jobs of the owner. The service deletes its copy of the log, the JUnit file and the summary 2 hours after the end of the job. Above this limit, the step exits with 22 |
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

## Cite HILShare

Did HILShare help a paper, a class or a blog post? Tell me in
[Show and tell](https://github.com/orgs/hilshare/discussions/categories/show-and-tell). To cite it,
use "Cite this repository" on this page, or this BibTeX:

```bibtex
@software{kathail_hilshare,
  author = {Kathail, Anmol},
  title = {HILShare: Tock apps on real dev boards from GitHub Actions},
  url = {https://hilshare.dev},
  version = {1.5.0},
  license = {Apache-2.0}
}
```

## Terms

Each submission accepts the [terms](TERMS.md). They say what the service stores.

## Contribute

Each contribution needs a signature on the contributor licence agreement.
[CONTRIBUTING.md](CONTRIBUTING.md) says why.

## Licence

This repository is open source under the [Apache License 2.0](LICENSE). The template repositories
are also under that licence. The licence covers these repositories, and not the HILShare service,
the harness or the kernel.

HILShare is a trademark of Anmol Kathail. The licence covers the code, not the name. Fork it as
you like, but give your fork a different name.
