# The HILShare contract

Version 20. This document specifies the app file that HILShare accepts, the lines that a board
prints, and the result that HILShare gives for them.

Two sources print on one console. The **kernel** is the Tock kernel that HILShare supplies.
The kernel reports facts: that it booted, and how the process of the app ended. The **app**
is the code under test. The app reports the verdict. HILShare copies that verdict to the exit
code. HILShare does not calculate a verdict from numbers, so this document gives no definition
of a check.

## The app file

HILShare takes a TAB. A TAB is a tar archive that elf2tab writes. It holds one TBF for each
architecture of the app. The board definition gives a sequence of TBF names, and HILShare
installs the first one that the TAB holds. For example, the Raspberry Pi Pico 2 takes
`cortex-m4.0x10040080.0x20008000.tbf`, and if the TAB does not hold it, `cortex-m4.tbf`.

Before HILShare looks for the board, it checks the TBF against the board definition. If a
check fails, the run ends at exit code 2 with a sentence that names the correction, and
HILShare does not install the app. `hilshare preflight --board <board> <app.tab>` does the same
checks with no board.

| Check | Value on the Nucleo-F411RE | Value on the XIAO ESP32-C3 | Value on the Raspberry Pi Pico 2 | Value on the nRF52840-DK | Value on the Nucleo-H753ZI |
|---|---|---|---|---|---|
| The TAB is 16777216 bytes or less, and each member is a file with a correct header and its own name in printable ASCII | | | | | |
| The package name is 64 bytes or less | | | | | |
| The protected trailer and the entry point are inside the TBF | | | | | |
| The TAB holds a TBF of the board | `cortex-m4.0x08040080.0x20008000.tbf`, else `cortex-m4.tbf` | `rv32imc.0x42100080.0x3FCA0000.tbf` | `cortex-m4.0x10040080.0x20008000.tbf`, else `cortex-m4.tbf` | `cortex-m4.0x00040080.0x20010000.tbf`, else `cortex-m4.tbf` | `cortex-m7.tbf`, else `cortex-m4.tbf` |
| The TBF header is version 2 | | | | | |
| The header size is 16 bytes or more, and not more than the TBF | | | | | |
| The header checksum is correct | | | | | |
| `total_size` is the length of the TBF | | | | | |
| Each header entry fits in the header, a known entry has its correct length, and a known entry occurs one time | | | | | |
| `total_size` fits in the app flash | 262144 bytes | 524288 bytes | 524288 bytes | 262144 bytes | 524288 bytes |
| The `enabled` flag is set | | | | | |
| The header has a Main entry or a Program entry | | | | | |
| A kernel version entry has the major version of the kernel, and a minor version that is not above that of the kernel | Tock 2.3 | Tock 2.3 | Tock 2.3 | Tock 2.3 | Tock 2.3 |
| A fixed flash address is the app flash start plus the header size plus the protected trailer | `0x08040000` plus those sizes | `0x42100000` plus those sizes | `0x10040000` plus those sizes | `0x00040000` plus those sizes | `0x08100000` plus those sizes |
| A fixed RAM address is inside the app RAM | `0x20004000` to `0x20020000` | `0x3FCA0000` to `0x3FCDEE00` | `0x20008000` to `0x20082000` | `0x20010000` to `0x20040000` | `0x20004000` to `0x20020000` |
| `minimum_ram_size` fits in the process block at the RAM address of the app | Refer to "The RAM of an app" | Refer to "The RAM of an app" | Refer to "The RAM of an app" | Refer to "The RAM of an app" | Refer to "The RAM of an app" |

The service of HILShare takes a TAB of 1048576 bytes or less. The limit of 16777216 bytes in the
table is the limit of HILShare on the host.

The Program entry, if present, gives `minimum_ram_size` and the protected trailer. If it is
not present, the Main entry gives them. A TBF with no kernel version entry or no fixed
addresses entry is not checked for that entry. Apps from libtock-rs have the fixed addresses
entry. Cortex-M apps from libtock-c are position-independent and do not. RISC-V apps from
libtock-c have fixed addresses.

A position-independent `cortex-m4.tbf` runs on the Nucleo-F411RE, the Raspberry Pi Pico 2, the
nRF52840-DK and the Nucleo-H753ZI: the Cortex-M33 and the Cortex-M7 run ARMv7E-M code. A
libtock-rs `cortex-m4.tbf` for the Nucleo-F411RE has the fixed flash address of that board, so
preflight refuses it on the other boards. The Nucleo-F411RE takes
`cortex-m4.0x08040080.0x20008000.tbf` first: a libtock-rs build at its fixed addresses. No other
board takes that name. The Nucleo-H753ZI takes `cortex-m7.tbf` first: a build
for the Cortex-M7, with fixed addresses or position-independent.

The Tock loader does not start a TBF that fails one of these checks. Without the checks, such
a run uses an install and ends at exit code 5.

### The RAM of an app

The kernel gives a process one block of RAM. The memory protection unit of the board sets the
sizes and the addresses of a block. On the Nucleo-F411RE, a block is a power of two and starts
at a multiple of half its size. The kernel takes 1128 bytes of the block when it creates the
process, and `minimum_ram_size` must fit in the remainder.

| RAM address of the app | Largest block | Largest `minimum_ram_size` |
|---|---|---|
| `0x20004000` | 32 KB | 31640 bytes |
| `0x20008000` | 64 KB | 64408 bytes |
| `0x20010000` | 64 KB | 64408 bytes |
| No fixed address | 64 KB | 64408 bytes |

HILShare accepts each other address that can start a block that holds the app.

On the XIAO ESP32-C3, the PMP gives a process a block that starts at any multiple of 4 bytes
and ends at `0x3FCDEE00`. The kernel takes 1088 bytes of the block, and `minimum_ram_size` must
fit in the remainder. An app linked at `0x3FCA0000` has 256448 bytes.

On the Raspberry Pi Pico 2, the ARMv8-M MPU gives a process a block that starts at any
multiple of 32 bytes, has a size that is a multiple of 32 bytes, and ends at `0x20082000`. The
kernel takes 1160 bytes of the block, and `minimum_ram_size` must fit in the remainder. An app
linked at `0x20008000` has 498552 bytes.

On the nRF52840-DK, the MPU gives a block as on the Nucleo-F411RE. The kernel takes 1128 bytes of
the block. An app linked at `0x20010000` has 129944 bytes, and so has a position-independent app.

On the Nucleo-H753ZI, the MPU gives a block as on the Nucleo-F411RE. The kernel takes 1352 bytes of
the block. An app linked at `0x20004000` has 31416 bytes. An app linked at `0x20008000`, or a
position-independent app, has 64184 bytes.

## The structure of a run

HILShare resets the board and reads the console to the boot line. If the boot line has the
correct version, HILShare installs the app and resets the board again. It then reads the
console from that reset. HILShare keeps no text of the first read, because the app that ran
before the install printed it. `␞` is the byte `0x1E`.

```
␞HILSHARE_KERNEL_BOOT version=0.7.0 clock_hz=100000000
␞HILSHARE_KERNEL_APP_START name=my-app
HILSHARE_START_EXECUTION
HILSHARE_CHECK name=arithmetic status=PASS
HILSHARE_RESULT=PASS
␞HILSHARE_KERNEL_APP_EXIT name=my-app code=0 flash=8192 ram=8192 stack=512 heap=0 grants=1024 syscalls=12 timeslices=0
```

- HILShare reads nothing before the boot line.
- HILShare reads app lines from the boot line to `HILSHARE_RESULT`. It reads nothing that the
  app prints after its result.
- The run ends at `HILSHARE_KERNEL_APP_EXIT`, `HILSHARE_KERNEL_APP_FAULT`,
  `HILSHARE_KERNEL_APP_NOT_LOADED` or `HILSHARE_KERNEL_PANIC`. HILShare reads nothing after
  that line.

### Limits of a run

| Limit | Value |
|---|---|
| A line | 16384 bytes |
| A check line | 64 fields, with `name` and `status` |
| A capture | 16777216 bytes |
| Check lines | 4096 in a run |
| `HILSHARE_<KEY>=<value>` lines | 128 in a run |

A line above its limit, a check line after the 4096th, or a key line after the 128th is an error, but HILShare still reads a kernel line at its end.

## Line cleanup

A line is the text between two newlines. Before HILShare examines a line, it does this
cleanup:

- It removes each escape sequence, such as a colour code:
  - `ESC [` and the bytes after it, through the first byte in `0x40`–`0x7E`
  - `ESC ]` and the bytes after it, through `BEL` or `ESC \`
  - any other `ESC` and the one byte after it

  A sequence that does not end takes the remainder of the line.
- It replaces each byte that is not valid UTF-8 with `U+FFFD`.
- It removes all text before the first printable ASCII character (`0x20`–`0x7E`).
- It removes the spaces and the tabs from the two ends.
- It replaces each control character that is left, other than the tab, with `U+FFFD`.

After the cleanup, the line is an app marker if it starts with `HILSHARE_`. If it does not,
HILShare ignores the line. An app can print any other text.

## Kernel markers

The kernel prints six lines. Each has the byte `0x1E` directly before `HILSHARE_KERNEL_`:

| Line | When |
|---|---|
| `␞HILSHARE_KERNEL_BOOT version=<v> clock_hz=<hz>` | The kernel booted. This line is mandatory. `<v>` must be the `kernel` value in the board definition. `<hz>` is the CPU clock rate in hertz |
| `␞HILSHARE_KERNEL_APP_START name=<name>` | The kernel switched to the process of the app for the first time. The kernel prints this line one time in a boot. The run does not end at this line |
| `␞HILSHARE_KERNEL_APP_EXIT name=<name> code=<code> <statistics>` | The app exited. `code` is the completion code of the app. `code` is absent when the app ended without a completion code |
| `␞HILSHARE_KERNEL_APP_FAULT name=<name> reason=<reason> addr=<a> pc=<p> <statistics>` | The app faulted, and the kernel stopped it |
| `␞HILSHARE_KERNEL_APP_NOT_LOADED reason=<reason>` | The loader did not load the app, so no process ran |
| `␞HILSHARE_KERNEL_PANIC file=<file> line=<line>` | The kernel panicked and stopped. `file` and `line` give the source location of the panic. They are absent when the kernel does not know the location |

The kernel changes each `0x1E` that an app writes to `?`. Thus, only the kernel can put that
byte before `HILSHARE_KERNEL_`. HILShare finds a kernel marker at any position in a line. When
a fault interrupts a line of the app, the kernel marker comes at the end of that line.
HILShare discards all text before the `0x1E`. The line cleanup starts after the `0x1E`.

A line can hold two `0x1E` bytes before `HILSHARE_KERNEL_`. This occurs when a reset stops the
kernel in the middle of a kernel line, before its newline. The next line that the kernel
prints then continues that line. HILShare uses the last `0x1E` of the line, and discards all
text before it.

The prefix `HILSHARE_KERNEL_` belongs to the kernel. An app line that starts with that
prefix, with no `0x1E` before it, is an error.

Each field has the form `key=value`. HILShare splits the fields as it splits a check line.
In `name`, the kernel replaces each character of the app name outside `!`–`~` with `_`.
The kernel writes a maximum of 64 characters of a value.
`addr` and `pc` are `0x` and eight hexadecimal digits.

Each `<statistics>` value is in bytes, unless the field is a count:

| Field | Description |
|---|---|
| `flash` | The flash region of the app, with its header |
| `ram` | The RAM that the kernel allocated to the app |
| `stack` | The deepest stack that the kernel saw. The kernel samples the stack pointer at each entry to the kernel: a system call, an interrupt or a fault. Thus, the value is a floor of the peak stack use, not a high-water mark. A read of the cycle counter isn't an entry here: the trap entry answers it without the kernel. Absent when the kernel does not know it |
| `heap` | The distance from the heap start to the app break. Absent when the kernel does not know it |
| `grants` | The kernel memory that the grants of the app used |
| `syscalls` | The number of system calls that the kernel handled. Reads of the cycle counter (command 2 of driver `0x90008`) aren't in it: the trap entry answers them without the kernel |
| `timeslices` | The number of times that the kernel took the CPU from the app at the end of a timeslice. Kernel 0.6.0 gives the app no timeslice, so the value is 0 |

On the Nucleo-F411RE, the Raspberry Pi Pico 2, the nRF52840-DK and the Nucleo-H753ZI, the kernel reads CFSR, and the `reason` of
`HILSHARE_KERNEL_APP_FAULT` is one of these values. A
board with another memory protection unit adds its own values.

- `mpu_data`
- `mpu_instruction`
- `mpu_stacking`
- `bus`
- `usage`
- `hard`

On the Nucleo-F411RE (FPv4-SP-D16), the Raspberry Pi Pico 2 (FPv5-SP) and the nRF52840-DK
(FPv4-SP-D16), the FPU is on, and an app can build for `thumbv7em-none-eabihf`. The FPU is single
precision, so `f64` stays in software. On the Nucleo-H753ZI (FPv5-D16), the FPU is on and double
precision: a C or C++ app built with `-mfloat-abi=softfp -mfpu=fpv5-d16` runs `f64` in hardware. The kernel saves no
FPU state. This is correct because a board runs one process. The
XIAO ESP32-C3 has no FPU.

On the XIAO ESP32-C3, the kernel reads `mcause`, and `reason` is one of these values:

| `reason` | `mcause` |
|---|---|
| `pmp_instruction` | 1, an instruction access fault |
| `pmp_load` | 5, a load access fault |
| `pmp_store` | 7, a store or AMO access fault |
| `misaligned` | 0, 4 or 6, a misaligned address |
| `illegal_instruction` | 2, an illegal instruction |
| `breakpoint` | 3, a breakpoint |
| `exception` | Any other value |

`addr` is the data address of the fault. It is present when the core latched an address.
`pc` is the instruction address of the fault. It is present when the stack of the app held
a readable exception frame.

On the XIAO ESP32-C3, `addr` is `mtval`. It is present for `pmp_instruction`, `pmp_load`,
`pmp_store` and `misaligned`. `pc` is `mepc`, and it is present on each fault.

The `reason` of `HILSHARE_KERNEL_APP_NOT_LOADED` is one of these values:

| `reason` | Description |
|---|---|
| `not_enough_memory` | No block of the app RAM holds the app |
| `memory_address` | The block of the app does not start at its fixed RAM address |
| `mpu_flash_length` | The memory protection unit cannot cover the length of the TBF |
| `mpu_configuration` | The memory protection unit refused the configuration of the app |
| `no_process_slot` | The kernel has no process slot for the app |
| `binary` | The loader refused the TBF |
| `check` | The credential check refused the TBF |
| `internal` | The loader reports an internal error of the kernel |

After the panic line, the kernel prints the Tock panic dump. The dump can repeat lines
that the kernel printed before. HILShare reads nothing after the panic line.

HILShare reads `version` to make sure that the kernel is correct, and it quotes `reason`,
`file` and `line`.
HILShare copies all other fields to the reports and compares them with nothing. `code` is not
the verdict.

HILShare does not read `clock_hz`. The clock driver gives the same rate to the app.

## The clock driver

The kernel has a system call driver that gives the CPU clock rate to the app. An app
converts the cycles of the `CycleCount` driver (`0x90008`) to time with this rate.

| Driver number `0xA0000` | Return |
|---|---|
| Command 0 | Success. The driver exists |
| Command 1 | Success with one `u32`: the CPU clock rate in hertz, the same as `clock_hz` |
| Other commands | `NOSUPPORT` |

## The alarm driver

The kernel has the Tock alarm driver, driver number `0x0`. The tick rate is a fact of the
board, so an app reads it from command 1.

| Command | Return |
|---|---|
| 1 | Success with one `u32`: the tick rate in hertz |
| 2 | Success with one `u32`: the tick count. It wraps after 2³² ticks |

The other commands of the driver are the commands of the Tock alarm driver. An app sleeps
through them.

On the Nucleo-F411RE, TIM2 counts the ticks at 16000 hertz, so the count wraps after
approximately 74 hours. A probe reset halts the core for approximately 24 ms. TIM2 counts
through the halt and the cycle counter does not, so an app that compares the two must wait
100 ms after the reset.

On the XIAO ESP32-C3, TIMG0 counts the ticks at 20000000 hertz, so the count wraps after
approximately 215 seconds.

On the Raspberry Pi Pico 2, TIMER0 counts the ticks at 1000000 hertz, so the count wraps after
approximately 71.6 minutes. TIMER0 stops while the debugger halts the core (`DBGPAUSE`), as
the cycle counter does.

On the nRF52840-DK, the alarm counts the ticks at 8388608 hertz, so the count wraps after
approximately 512 seconds. The RTC counts at 32768 hertz, and the driver scales each count to
256 ticks. Thus, the count moves in steps of 256 ticks, approximately 30.5 µs.

On the Nucleo-H753ZI, TIM2 counts the ticks at 1000000 hertz, so the count wraps after
approximately 71.6 minutes.

## App markers

Two markers are mandatory.

| Marker | Description |
|---|---|
| `HILSHARE_START_EXECUTION` | The run started. This marker has no value |
| `HILSHARE_RESULT=PASS` or `HILSHARE_RESULT=FAIL` | The verdict |

The start marker lets HILShare tell an app that did not run from an app that ran and stopped
before its result.

The other markers are optional.

| Marker | Description |
|---|---|
| `HILSHARE_FIRMWARE=<value>` | The version of the app, for example `0.1.0` |
| `HILSHARE_CHECKS_PASSED=<value>` | The tally of the app, for example `6/6`. HILShare copies it and does not examine it |
| `HILSHARE_CHECK …` | The result of one check. Refer to "Check lines" |

HILShare copies any other `HILSHARE_<KEY>=<value>` line without change. Thus, an app can print
its own data, and this document does not change.

## Check lines

```
HILSHARE_CHECK name=vector_dot status=PASS cycles=1319 value=2e1
```

To parse a check line, split the text after `HILSHARE_CHECK` at the spaces. Then split each
part at its first `=`.

- `name` and `status` are mandatory.
- `status` is `PASS`, `FAIL` or `SKIP`.
- All other keys belong to the app. HILShare copies them and reads none of them.
- A value cannot contain a space. There are no quotation marks. Use an underscore.
- A key that occurs two times on one line is an error.
- The same `name` on two lines is not an error. HILShare keeps the two lines in sequence.

These optional keys have a fixed meaning. An app that reports time or stack use uses
them:

| Key | Meaning |
|---|---|
| `cycles` | The cycles of the timed section, net of the round trip of the cycle counter. With several timed runs of a task, their mean |
| `min_cycles` | The cycles of the fastest timed run, net of the round trip of the cycle counter |
| `max_cycles` | The cycles of the slowest timed run, net of the round trip of the cycle counter |
| `us` | `cycles × 1 000 000 / clock_hz`, in microseconds, as a decimal number |
| `samples` | The count of the timed runs that `cycles` and `us` average |
| `overhead_us` | The round trip of the cycle counter that the app subtracted, in microseconds |
| `budget_us` | The time limit that the app set for the check, in whole microseconds |
| `stack_bytes` | The peak stack depth during the check, in bytes, from the stack top. Absent when the app could not measure it |

A read of the cycle counter is a system call, but from kernel 0.7.0 the kernel answers it right
in its trap entry, with no trip through the kernel loop: from RAM on the four Arm boards, and
from the flash just after the trap vector on the XIAO ESP32-C3. So the round trip is tens of
cycles, not thousands. Two reads with no work between them give that round trip. HILShare copies
these keys and reads none of them. The app sets `status`.

Do not time a section that sleeps with `cycles`. The CPU sleeps in `WFI`, and
`DBGMCU_CR.DBG_SLEEP` controls whether `CYCCNT` counts in `WFI`. The debug probe sets that
bit, and the kernel does not control it. Time a section that sleeps with the ticks of the
alarm driver.

On the XIAO ESP32-C3, the cycle counter is `mpccr` (CSR `0x7E2`). It has 32 bits, so it wraps
after approximately 26.8 seconds at 160 MHz. The core runs code from flash through a cache, so
the first pass of a section includes the cache fill.

On the Raspberry Pi Pico 2, the cycle counter is `CYCCNT` of the DWT. It has 32 bits, so it
wraps after approximately 28.6 seconds at 150 MHz. The core runs code from QSPI flash through
the XIP cache, so the first pass of a section includes the cache fill.

On the Nucleo-F411RE, the cycle counter is `CYCCNT` of the DWT. It has 32 bits, so it wraps after
approximately 42.9 seconds at 100 MHz.

On the nRF52840-DK, the cycle counter is `CYCCNT` of the DWT. It has 32 bits, so it wraps after
approximately 67.1 seconds at 64 MHz.

On the Nucleo-H753ZI, the cycle counter is `CYCCNT` of the DWT. It has 32 bits, so it wraps after
approximately 10.7 seconds at 400 MHz. A run has 15 s, so one section of a run can hold one wrap
at most.

`SKIP` shows that the app did not run that check. It is not a failure. The verdict comes
from `HILSHARE_RESULT` only. HILShare does not count the check statuses to get the verdict.

## How a run ends

A run whose app file fails a check of "The app file" ends at exit code 2 before HILShare
looks for the board. For all other runs, HILShare tests these conditions in this sequence.

| Contents of the capture | Exit code | New attempt |
|---|---|---|
| No boot line before the boot time limit of the board, and the kernel memory, read through the probe, holds a boot line with the version of the board | 3 | yes |
| No boot line before the boot time limit of the board in all other cases, a boot line with no `version`, or a boot line with a different version | 10 | no |
| A panic line, with any app text before it | 11 | no |
| A not-loaded line | 5 | no |
| A fault line, with any app text before it | 9 | no |
| A line that this document does not describe (refer to the last section) | 7 | no |
| An exit line and no start marker | 5 | no |
| An exit line, a start marker and no result | 6 | no |
| An exit line and a result | 0 for `PASS`, 1 for `FAIL` | no |
| No exit line before the time limit, a start line, and no start marker | 5 | no |
| No exit line before the time limit, no start line, and no start marker | 5 | yes |
| No exit line before the time limit, a start marker and no result | 6 | no |
| No exit line before the time limit, after a result | 6 | no |

The start line is `HILSHARE_KERNEL_APP_START`. It shows that the kernel started the process.
Kernel 0.6.0 prints it before the first switch to the process, so an app that makes no system
call also has it. Thus, an app that printed no start marker before the time limit had its
chance, and a new attempt gives the same result. A kernel before version 0.4.0 prints no start
line.

A row with a new attempt starts the next attempt. When the last attempt also ends at such a row,
the run ends at exit code 8. A run with one attempt keeps the code of its row.

HILShare reads the kernel memory only if two conditions are true: the board definition has
`[transport.kernel_memory]`, and the console carried no boot line. A boot line in the
memory shows that the kernel booted and that the console did not deliver the line. HILShare
reads its `version` and nothing else.

HILShare also applies the first two rows of the table to the read before the install. If one
of them applies, HILShare does not install the app.

An app that prints its result and does not exit did not complete the run. A run ends when
the kernel reports that the process ended.

When a run ends at exit code 6 with no result, the message gives the last 3 lines that the app
printed after the start marker. HILShare removes the ANSI sequences and the control characters,
and the spaces at the two ends. It ignores an empty line and a line with the byte `0x1E`. Each
line has a maximum of 200 characters. The message puts each line in quotes, with `\"` for a quote
and `\\` for a backslash. The step summary escapes the Markdown and the HTML in the message.

A panic before the boot line is not read, because HILShare reads nothing before the boot
line. Such a run ends at code 10.

The log and the JUnit file of a run have two copies. The action stores them in the artifact of
its step for 7 days, and the service keeps its own copy for 2 hours after the end of the job.

## Lines that this document does not describe

Each of these lines fails the run. HILShare does not ignore them.

| Event | Cause |
|---|---|
| An app marker before the start marker | The app printed results before it reported the start |
| A second start marker | The app started two times in one boot |
| A second boot line | The kernel started again in the middle of the run. The capture holds two runs |
| A second start line | The kernel started the process two times in one boot |
| A marker with no `=`, a check line that HILShare cannot read, or a result that is not `PASS` or `FAIL` | The app printed an incorrect marker |
| An app line that starts with `HILSHARE_KERNEL_` | That prefix belongs to the kernel |
| A kernel line that is not one of the six kernel markers | This HILShare version does not support that kernel |
| A line, a check line or a capture above its limit | The app printed too much |
