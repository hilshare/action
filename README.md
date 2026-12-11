# HILShare

[![Tested on HILShare](https://img.shields.io/badge/tested_on-HILShare-2457c5)](https://hilshare.dev)

Run your embedded Rust, C or C++ code on five real dev boards on my desk, straight from GitHub
Actions. It's free, and the result shows up as a check on your commit.

## Quick start

The fastest start is a template. Open one and hit "Use this template". Your first push runs on all
five boards, and with an empty queue the results come back in about 2 to 3 minutes:

- [The Rust template](https://github.com/hilshare/template-rust)
  ([or make a repo from it in one click](https://github.com/new?template_name=template-rust&template_owner=hilshare))
- [The C and C++ template](https://github.com/hilshare/template-cpp)
  ([or make a repo from it in one click](https://github.com/new?template_name=template-cpp&template_owner=hilshare))

You don't need a board, a toolchain, a token or a secret: GitHub Actions builds your code, and my
Pi runs it. Your GitHub account (or organization) must be at least 30 days old, and the boards are
open every day from 8 AM to 2 PM US Central time.

## Add it to your own workflow

Build your app file and add this step. The app file is a TAB: it holds one build of your app for
each board. The easy way to make one is to copy the `board/` folder of a template, whose
`build-tab.sh` builds it.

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

`board: all` runs on every board that your TAB has a build for. To pick boards, give a list, for
example `board: nucleo-f411re, xiao-esp32c3`. The job needs `id-token: write`, because the service
knows your account from the sign-in token that GitHub gives the job.

Give the HILShare step a job of its own, with just `contents: read` and `id-token: write`. Then
the sign-in token can't reach a step that holds your other secrets. If you'd rather pick when
you get action updates, pin a full commit SHA instead of `@v1`, like
`hilshare/action@<sha> # v1.10.2`.

Got several TABs? Run them as steps in one job, not as parallel matrix jobs. Each account gets one
active job per board, so matrix jobs just wait on each other (`owner_busy`).

Your app prints its checks, then pass or fail. [SPECS.md](SPECS.md) has the exact lines.
[hilshare/examples](https://github.com/hilshare/examples) has six apps (sensor fusion, a Kalman
filter and plain algorithms), and the [status page](https://hilshare.dev) shows the boards and the
queue.

## How it works

Your code runs as an app on [Tock](https://github.com/tock/tock), an embedded operating system
written in Rust. Tock keeps each app in its own memory with the memory protection hardware of the
chip. If your app crashes, only your app stops, and the board stays up for the next person.

HILShare is for code that computes: algorithms, parsers, crypto, math. Your app gets a console, a
cycle counter, the clock rate and an alarm. It can't touch a peripheral or an interrupt, so
drivers, an RTOS or a HAL won't run here.

## Why I built this

![The Raspberry Pi 500, the USB hub and the five dev boards on my desk](https://raw.githubusercontent.com/hilshare/.github/main/profile/boards.jpg)

If you are a hobbyist/student writing embedded code, a common cheap test is running it on emulation. What you _really_ want is to run on real hardware. But access to hardware takes money, time and other setup costs upfront.

For people who'd rather not deal with that, I figured heck, why don't I put five different boards on a Pi and open it to the world? Did I mention it's FREE?

I connected it to GitHub Actions so you can natively add it as a simple CI step in your pipelines. To the end user, the experience is the same as any other pipeline step - you define your tests and HILShare takes care of the rest. It queues your stuff on your desired list of boards, runs it, and gives you the pass/fail results directly on your pipeline. You can monitor the queue at [hilshare.dev](https://hilshare.dev).

## The boards

| Board | Core | FPU |
|---|---|---|
| `nucleo-f411re` | Cortex-M4F at 100 MHz | Single precision |
| `raspberry-pi-pico-2` | Cortex-M33 at 150 MHz | Single precision |
| `xiao-esp32c3` | RV32IMC at 160 MHz | None |
| `nrf52840-dk` | Cortex-M4F at 64 MHz | Single precision |
| `nucleo-h753zi` | Cortex-M7 at 400 MHz | Double precision |

The templates turn the FPU on for the four Arm boards, with double precision on the
Nucleo-H753ZI, and the XIAO does its float math in software. The details below have the rest.

<details>
<summary>Caches, RAM, build names and the FPU of each board</summary>

| Board | Core and clock | FPU | Caches | Most RAM for an app |
|---|---|---|---|---|
| `nucleo-f411re` | Cortex-M4F at 100 MHz | On, single precision | Flash prefetch, instruction cache and data cache on | 64408 bytes |
| `raspberry-pi-pico-2` | Cortex-M33 at 150 MHz | On, single precision | XIP cache on: code runs from external flash | 498552 bytes |
| `xiao-esp32c3` | RV32IMC at 160 MHz | None | Instruction cache on: code runs from external flash | 256448 bytes |
| `nrf52840-dk` | Cortex-M4F at 64 MHz | On, single precision | Instruction cache on | 129944 bytes |
| `nucleo-h753zi` | Cortex-M7 at 400 MHz | On, double precision | Instruction cache and data cache on | 64184 bytes |

Your app runs with no timeslice, so the kernel never takes the CPU from it on a timer.
"Most RAM for an app" is the largest `minimum_ram_size` that the board takes.

Each board takes one TBF name, or a list in order:

| Board | Core | TBF names (the builds that the board takes), in order |
|---|---|---|
| `nucleo-f411re` | Cortex-M4F at 100 MHz | `cortex-m4.0x08040080.0x20008000`, then `cortex-m4` |
| `raspberry-pi-pico-2` | Cortex-M33 at 150 MHz | `cortex-m4.0x10040080.0x20008000`, then `cortex-m4` |
| `xiao-esp32c3` | RV32IMC at 160 MHz | `rv32imc.0x42100080.0x3FCA0000` |
| `nrf52840-dk` | Cortex-M4F at 64 MHz | `cortex-m4.0x00040080.0x20010000`, then `cortex-m4` |
| `nucleo-h753zi` | Cortex-M7 at 400 MHz | `cortex-m7`, then `cortex-m4` |

A run installs the first TBF on that list that the TAB holds, so a position-independent
`cortex-m4.tbf` from libtock-c runs on every Arm board.

The FPU is on for all four Arm boards, and the templates use it. Rust builds for
`thumbv7em-none-eabihf` with `-C target-cpu=cortex-m4` on the F411 and the nRF52840-DK, for
`thumbv8m.main-none-eabihf` with `-C target-cpu=cortex-m33` on the Pico 2, and with
`-C target-cpu=cortex-m7` on the Nucleo-H753ZI. C++ builds with `-O3` and `-fno-math-errno`, and
adds `-mfloat-abi=softfp` with `-mfpu=fpv4-sp-d16` on the F411 and the nRF52840-DK,
`-mcpu=cortex-m33 -mfpu=fpv5-sp-d16` on the Pico 2, or `-mfpu=fpv5-d16` on the Nucleo-H753ZI.
It links the FPU builds of newlib that come with libtock-c, so `sinf` and the other math calls
use the FPU too. `f32` runs on the FPU of all four, and `f64` runs in hardware on the
Nucleo-H753ZI only. The XIAO ESP32-C3 has no FPU.

</details>

## Inputs and outputs

| Input | Default | Description |
|---|---|---|
| `app` | | The path of the TAB |
| `board` | | A board, a list separated by commas or spaces, or `all` |
| `expected-exit` | `0` | The exit code you expect, from 0 to 11. Use 1 or 9 for an app that must fail or crash |
| `service-failure` | `fail` | `warn` gives a warning, not a failure, when a problem on my side stopped the run. See [A required check](#a-required-check) |

| Output | Description |
|---|---|
| `exit-code` | The code of the first board, in list order, that didn't give `expected-exit` |
| `exit-codes` | A JSON object of each board and its exit code, for example `{"nucleo-f411re":0}` |
| `job-id` | The IDs of the jobs, in board order, separated by commas |

The step log has a group for each board, and the step summary shows the checks. The artifact of
the step keeps the logs and the JUnit files for 7 days.

## What you get

Each run puts a table like this one in the summary of your workflow run, with the time of each check
on each board. These figures are from [hilshare/examples](https://github.com/hilshare/examples):

| Check | nucleo-f411re | raspberry-pi-pico-2 | xiao-esp32c3 | nrf52840-dk | nucleo-h753zi |
|---|---|---|---|---|---|
| turn_120_degrees | 1905.09 µs | 1152.04 µs | 33414.93 µs | 3170.64 µs | 371.27 µs |
| track_200_steps | 4849.22 µs | 2728.93 µs | 62531.36 µs | 10330.23 µs | 757.00 µs |
| a_star_path_64x64 | 12570.07 µs | 6979.16 µs | 6510.56 µs | 21304.60 µs | 1967.76 µs |

In your run it looks like this, here with the template's one check:

![The HILShare step summary of a template run: all 5 boards passed, with the time of fibonacci on each board](https://raw.githubusercontent.com/hilshare/.github/main/profile/step-summary.png)

Below the table you get the checks of each board and what the kernel measured: flash, RAM, stack
and system calls. Each board links its job on [hilshare.dev](https://hilshare.dev), so you can
quote the job ID if something looks off. The full board logs are in the step log.

## A required check

If the check is required, an offline board blocks every merge. Set `service-failure: warn`. Then a
run that a problem on my side stopped (exit codes 3, 4, 8, 10, 11, 20, 21 and 23 to 26), or that
hit your daily limit (exit 29), gives a warning and a green step. An offline board also ends the
step right away, so you don't wait 10 minutes for it. A failed check stays red.

A pull request from a fork or from Dependabot gets no sign-in token from GitHub. The step then
prints a notice and stays green, so that green check doesn't mean the boards ran. They run after
the merge.

## Exit codes

If the run gives `expected-exit`, the step exits 0. If not, the step exits with one of these codes.
Codes 3, 4, 8, 10 and 11 are a problem on my side, not in your code.

| Code | Description |
|---|---|
| 1 | The app reported `HILSHARE_RESULT=FAIL` |
| 2 | The TAB doesn't fit the board, for example an app that asks for too much RAM. The error message gives the fix. The action catches too much RAM, a build too big for the flash, a build linked at the wrong flash address, or a build for a newer kernel before it submits anything, so those don't use a run |
| 3 | The Pi didn't find the board, or its console closed or never showed a boot line |
| 4 | The install, the reset or the kernel memory command failed |
| 5 | The kernel didn't load the app, or the app didn't start a run. The error message gives the reason |
| 6 | The app didn't finish its run: a panic, an `assert` or a hang |
| 7 | The board printed a line that [SPECS.md](SPECS.md) doesn't describe |
| 8 | All attempts failed without a verdict |
| 9 | The app faulted, for example with a stack overflow |
| 10 | The board isn't set up, or it has the wrong kernel version |
| 11 | The kernel panicked |
| 20 | The queue of the board stayed full for 10 minutes. Try again later |
| 21 | The board stayed offline for 10 minutes, or it is paused. The status page shows it |
| 22 | The service refused the job, or the TAB is above 1 MiB. The error message gives the reason |
| 23 | The Pi lost the job. Try again |
| 24 | The job didn't get to the board in 60 minutes |
| 25 | The job expired, or it was cancelled |
| 26 | The service didn't answer. Try again later |
| 27 | The workflow is incorrect, for example no `id-token: write`, no TAB, or a board with no build in the TAB. The error message names the problem |
| 28 | The run passed, but `expected-exit` isn't 0 |
| 29 | Your account used its 60 runs of the day |

## Limits

| Limit | Value |
|---|---|
| TAB | 1 MiB. If the builds of a large app go above it, make one TAB for each board |
| A run | 15 s from the boot line to the exit line. [SPECS.md](SPECS.md) gives the attempts |
| Runs | 60 in a day for each account, from 00:00 UTC. Each board of a step is one run, and a cancelled or expired job counts |
| Queue | 25 jobs for each board, and one job of your account on each board. The action waits and submits again |
| Wait | 60 minutes in the queue, and 10 minutes for an outage |
| Account | 30 days old or more. For a repository of an organization, the age of the organization counts |
| Hours | Every day from 8 AM to 2 PM US Central time. Outside them, the service turns the job down right away (exit 22) |
| Files | 1 MiB for each log, JUnit file and summary, and 25 MB for each account. The service deletes your results 2 hours after the job |

A private repository pays for the minutes that its job waits in the queue. A result is advisory, so
don't use it as the only check on code that can cause harm. I can read your app while the job
runs, so don't submit an app that you can't show me.

## Stability

A `v1` release keeps each input, each output and each exit code, and the contract in
[SPECS.md](SPECS.md) only grows. A kernel change gets a release note here first, because it can
change the time of a check.

## Cite HILShare

Did HILShare help a paper, a class or a blog post? Send it to
[Show and tell](https://github.com/hilshare/show-and-tell). To cite it,
use "Cite this repository" on this page, or this BibTeX:

```bibtex
@software{kathail_hilshare,
  author = {Kathail, Anmol},
  title = {HILShare: Tock apps on real dev boards from GitHub Actions},
  url = {https://hilshare.dev},
  license = {Apache-2.0}
}
```

## Terms

Each submission accepts the [terms](TERMS.md). They say what the service stores.

## Contribute

Pull requests are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) has the steps.

## Licence

This repository is open source under the [Apache License 2.0](LICENSE).
