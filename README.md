# HILShare

[![Tested on HILShare](https://img.shields.io/badge/tested_on-HILShare-2457c5)](https://hilshare.dev)

Run your embedded Rust, C or C++ code on five real dev boards on my desk, straight from GitHub
Actions. It is free, and the result shows up as a check on your commit.

## Quick start

The fastest start is a template. Each link opens the GitHub form for a new repository from the
template. Your first push then runs on all five boards, and with an empty queue the results come
back in about 2 to 3 minutes:

- [A new repository from the Rust template](https://github.com/new?template_name=template-rust&template_owner=hilshare)
  ([read the template first](https://github.com/hilshare/template-rust))
- [A new repository from the C and C++ template](https://github.com/new?template_name=template-cpp&template_owner=hilshare)
  ([read the template first](https://github.com/hilshare/template-cpp))

To add HILShare to a workflow that you already have, build your app file and add this step. The app
file is a TAB. It holds one TBF for each board, and a TBF is your app, built for one board.

```yaml
permissions:
  contents: read
  id-token: write

steps:
  - uses: hilshare/action@v1
    with:
      app: target/tab/my-app.tab
      board: all
```

`board: all` runs on each board that your TAB has a build for. To select boards, give a list, for
example `board: nucleo-f411re, xiao-esp32c3`. The job needs `id-token: write`, because the service
knows your account from the sign-in token that GitHub gives the job.

Your app prints its checks, then pass or fail. [SPECS.md](SPECS.md) gives the lines.
[hilshare/examples](https://github.com/hilshare/examples) has six apps with real libraries. The
[status page](https://hilshare.dev) shows the boards and the queue.

## How it works

Your code runs as an app on [Tock](https://github.com/tock/tock), an embedded operating system
written in Rust. Tock keeps each app in its own memory with the memory protection hardware of the
chip. If your app crashes, only your app stops, and the board stays up for the next person.

HILShare is for code that computes: algorithms, parsers, crypto, math. Your app gets a console, a
cycle counter, the clock rate and an alarm. It cannot touch a peripheral or an interrupt, so
drivers, an RTOS or a HAL do not run here.

## Why I built this

![The Raspberry Pi 500, the USB hub and the five dev boards on my desk](https://raw.githubusercontent.com/hilshare/.github/main/profile/boards.jpg)

If you are a hobbyist/student writing embedded code, a common cheap test is running it on emulation. What you _really_ want is to run on real hardware. But access to hardware takes money, time and other setup costs upfront.

For people who'd rather not deal with that, I figured heck, why don't I put five different boards on a Pi and open it to the world? Did I mention it's FREE?

I connected it to github actions so you can natively add it as a simple CI step in your pipelines. To the end user, the experience is the same as any other pipeline step - you define your tests and HILShare takes care of the rest. It queues your stuff on your desired list of boards, runs it, and gives you the pass/fail results directly on your pipeline. You can monitor the queue here: https://hilshare.dev/

## The boards

| Board | Core | FPU |
|---|---|---|
| `nucleo-f411re` | Cortex-M4F at 100 MHz | Single precision |
| `raspberry-pi-pico-2` | Cortex-M33 at 150 MHz | Single precision |
| `xiao-esp32c3` | RV32IMC at 160 MHz | None |
| `nrf52840-dk` | Cortex-M4F at 64 MHz | Single precision |
| `nucleo-h753zi` | Cortex-M7 at 400 MHz | Double precision |

<details>
<summary>Caches, RAM, build names and the FPU of each board</summary>

| Board | Core and clock | FPU | Caches | Timeslice | Most RAM for an app |
|---|---|---|---|---|---|
| `nucleo-f411re` | Cortex-M4F at 100 MHz | On, single precision | Flash prefetch, instruction cache and data cache on | 100 ms | 64408 bytes |
| `raspberry-pi-pico-2` | Cortex-M33 at 150 MHz | On, single precision | XIP cache on: code runs from external flash | 100 ms | 498552 bytes |
| `xiao-esp32c3` | RV32IMC at 160 MHz | None | Instruction cache on: code runs from external flash | 100 ms | 256448 bytes |
| `nrf52840-dk` | Cortex-M4F at 64 MHz | On, single precision | Flash cache off | 100 ms | 129944 bytes |
| `nucleo-h753zi` | Cortex-M7 at 400 MHz | On, double precision | Instruction cache on, data cache off | 40 ms | 64184 bytes |

The timeslice is the time that the app runs before the kernel takes the CPU for a short time.
"Most RAM for an app" is the largest `minimum_ram_size` that the board takes.

Each board takes one TBF name, or a list in order:

| Board | Core | TBF names (the builds that the board takes), in order |
|---|---|---|
| `nucleo-f411re` | Cortex-M4F at 100 MHz | `cortex-m4` |
| `raspberry-pi-pico-2` | Cortex-M33 at 150 MHz | `cortex-m4.0x10040080.0x20008000`, then `cortex-m4` |
| `xiao-esp32c3` | RV32IMC at 160 MHz | `rv32imc.0x42100080.0x3FCA0000` |
| `nrf52840-dk` | Cortex-M4F at 64 MHz | `cortex-m4.0x00040080.0x20010000`, then `cortex-m4` |
| `nucleo-h753zi` | Cortex-M7 at 400 MHz | `cortex-m7`, then `cortex-m4` |

A run installs the first TBF of the list that the TAB holds. A position-independent `cortex-m4.tbf`
of libtock-c thus runs on each Arm board.

On the Nucleo-F411RE, the Raspberry Pi Pico 2 and the nRF52840-DK, the FPU is on, and an app can
build for `thumbv7em-none-eabihf`. That FPU is single precision, so `f64` stays in software. On the
Nucleo-H753ZI, the FPU is double precision: a C or C++ app built with `-mfloat-abi=softfp
-mfpu=fpv5-d16` runs `f64` in hardware. The XIAO ESP32-C3 has no FPU.

</details>

## Inputs and outputs

| Input | Default | Description |
|---|---|---|
| `app` | | The path of the TAB |
| `board` | | A board, a list separated by commas or white space, or `all` |
| `expected-exit` | `0` | The exit code that the run must give, from 0 to 11. Use 1 or 9 for an app that must fail or fault |
| `service-failure` | `fail` | `warn` gives a warning, not a failure, when the service could not do the run. Refer to [A required check](#a-required-check) |

| Output | Description |
|---|---|
| `exit-code` | The code of the first board, in list order, that did not give `expected-exit` |
| `exit-codes` | A JSON object of each board and its exit code, for example `{"nucleo-f411re":0}` |
| `job-id` | The IDs of the jobs, in the order of the boards, separated by commas |

The step log has a group for each board, and the step summary shows the checks. With more than one
board, the summary starts with a table of the time of each check on each board. The artifact of the
step keeps the log and the JUnit file for 7 days.

## A required check

If the check is required, an offline board stops each merge. Set `service-failure: warn`. Then a
run that the service could not do (exit codes 20, 21, 23 to 26 and 29) gives a warning and a green
step. A failed check stays red.

A pull request from a fork or from Dependabot gets no sign-in token from GitHub. The step then
prints a notice and stays green, and the boards run after the merge.

## Exit codes

If the run gives `expected-exit`, the step exits 0. If not, the step exits with one of these codes.

| Code | Description |
|---|---|
| 1 | The app reported `HILSHARE_RESULT=FAIL` |
| 2 | The TAB fails preflight, for example an app that asks for too much RAM. The error message gives the fix |
| 3 | The host did not find the board, or the console closed or gave no boot line |
| 4 | The install, the reset or the kernel memory command failed |
| 5 | The kernel did not load the app, or the app did not start a run. The error message gives the reason |
| 6 | The app did not complete its run: a panic, an `assert` or a hang |
| 7 | The board printed a line that [SPECS.md](SPECS.md) does not describe |
| 8 | All attempts failed without a verdict |
| 9 | The app faulted, for example with a stack overflow |
| 10 | The board is not provisioned, or its kernel version is incorrect |
| 11 | The kernel panicked |
| 20 | The queue of the board stayed full for 10 minutes. Run the job again later |
| 21 | The board stayed offline for 10 minutes, or it is paused. The status page shows it |
| 22 | The service refused the job, or the TAB is above 1 MiB. The error message gives the reason |
| 23 | The host lost the job. Run the job again |
| 24 | The job did not get to the board in 60 minutes |
| 25 | The job expired, or it was cancelled |
| 26 | The service did not answer. Run the job again later |
| 27 | The workflow is incorrect, for example no `id-token: write`, no TAB, or a board with no build in the TAB. The error message names the problem |
| 28 | The run gave 0, and `expected-exit` is not 0 |
| 29 | Your account used its 60 runs of the day |

## Limits

| Limit | Value |
|---|---|
| TAB | 1 MiB. If the builds of a large app go above it, make one TAB for each board |
| A run | 10 s from the boot line to the exit line. [SPECS.md](SPECS.md) gives the attempts |
| Runs | 60 in a day for each account, from 00:00 UTC. Each board of a step is one run, and a cancelled or expired job counts |
| Queue | 25 jobs for each board, and one job of your account on each board. The action waits and submits again |
| Wait | 60 minutes in the queue, and 10 minutes for an outage |
| Account | 30 days old or more |
| Files | 1 MiB for each log, JUnit file and summary, and 25 MB for each account. The service deletes your results 2 hours after the job |

A private repository pays for the minutes that its job waits in the queue. A result is advisory, so
do not use it as the only check on code that can cause harm. I can read your app while the job
runs, so do not submit an app that you cannot show me.

## Stability

A `v1` release keeps each input, each output and each exit code. The contract in
[SPECS.md](SPECS.md) only grows, except in version 12. A kernel change gets a release note here
first, because it can change the time of a check.

## Cite HILShare

Did HILShare help a paper, a class or a blog post? Tell me in
[Show and tell](https://github.com/orgs/hilshare/discussions/categories/show-and-tell). To cite it,
use "Cite this repository" on this page, or this BibTeX:

```bibtex
@software{kathail_hilshare,
  author = {Kathail, Anmol},
  title = {HILShare: Tock apps on real dev boards from GitHub Actions},
  url = {https://hilshare.dev},
  version = {1.5.1},
  license = {Apache-2.0}
}
```

## Terms

Each submission accepts the [terms](TERMS.md). They say what the service stores.

## Contribute

Each contribution needs a signature on the contributor licence agreement.
[CONTRIBUTING.md](CONTRIBUTING.md) says why.

## Licence

This repository is open source under the [Apache License 2.0](LICENSE).
