# AD9910 Main: Arduino Due controller and GUI

One Arduino Due controls up to 20 AD9910 modules. Each DDS has its own frequency, amplitude, phase, clock choice and Arduino shutter output. All channels share IO_UPDATE. The Arduino can sweep the frequency of one DDS at a time.

Project: [DDS_Arduino_AD9910](https://github.com/TrappedIonRice/DDS_Arduino_AD9910). The old `AD9910_GUI` application is now called AD9910_Main and includes the Main/MixedClock controls and sweep function. Run the standalone version from the repository root. In an existing lab installation, the same files may be inside `AD9910_Main/`.

## 1. Limits and clock plans

| Item | Current behavior |
| --- | --- |
| GUI frequency input | 0 to 499 MHz, including the upper limit; the same range is 0 to 499000 kHz or 0 to 499000000 Hz |
| Input resolution | Whole Hz; kHz and MHz accept decimals and keep the same frequency |
| Serial and programmed frequency | 0 to 499999999 Hz, including the upper limit; unchanged from the earlier protocol |
| Internal frequency correction | Applied only to channels that the firmware has confirmed as INTERNAL |
| External frequency correction | Off; the GUI does not read the calibration file |
| Amplitude | 0 to 16383, the 14-bit DDS amplitude scale factor (ASF); the GUI also accepts the same setting as 0 to 100 % of full scale. This is not a calibrated RF power setting |
| Phase | 0 degrees or greater, and less than 360 degrees |
| Enabled channels | DDS 1 through N, where N = 1…20 |
| Clock selection | Set per DDS and restored from the last successful configuration |
| Sweep | One DDS at a time; 0.05 ms to 1 s per update; maximum total time 1 hour |

The GUI limit applies to manual input and to sweep start/end values. Internal correction may produce a value above 499000000 Hz, up to the serial limit of 499999999 Hz. The GUI rejects values outside these limits; it does not clamp them. For example, a 499 MHz request corrected to 499000010 Hz is allowed. Typing 499.000001 MHz into the GUI is rejected.

### Firmware selection

| Sketch | INTERNAL | EXTERNAL | Local timer sweep |
| --- | --- | --- | --- |
| **`AD9910_Due_Mixed_Ext10MHz/AD9910_Due_Mixed_Ext10MHz.ino`** | Module 40 MHz reference ×25 PLL | External **10 MHz ×100 PLL** | Yes; primary firmware |
| `AD9910_Due_Mixed/AD9910_Due_Mixed.ino` | Module 40 MHz reference ×25 PLL | External **direct 1 GHz**, PLL disabled | No; legacy reference plan |

Both clock plans use nominal SYSCLK = 1 GHz. Main uses the same per-DDS protocol as MixedClock, so the sketches keep their MixedClock names. Choose the sketch that matches your reference clock. The GUI changes DDS registers. You must set the module's physical clock switch yourself. The software cannot check whether the reference is present or locked.

The GUI restores clock choices from `initialization_config.json` when it starts. It also restores the CLI and sketch paths, port and enabled count. INTERNAL is used only when there is no valid saved clock map. A valid saved choice is kept. The file does not restore output frequency, amplitude, phase, shutter state or a running sweep.

Initialization, Configure and Reset set enabled channels to F = 100 MHz, A = 0 and P = 0, without frequency correction. They then open those channels' Arduino shutters. Disabled shutters stay LOW.

Use Set/APPLY afterward to apply internal-clock correction. Amplitude starts at zero, so there is no effective RF output. Setting F = 0 also forces the output ASF to zero, but keeps the stored amplitude.

## 2. Hardware setup

The lab setup has 20 AD9910 modules, one Arduino Due, 20 TB-M3SWA250DRB+ RF switches, a breakout board and four physical-switch/power-supply boards.

### 2.1 Installation-specific notes

These notes apply to the lab hardware described here. They are not specifications for every AD9910 board.

1. **The +5 V and −5 V labels are reversed on the RF switch's 3-pin power connector.** Measure the voltage and polarity before connecting a switch. Incorrect power wiring can damage it.
2. Set each module's physical Internal/External switch to match the GUI clock choice. Turn on the module's power switch.
3. Tests on this setup found stable operation with a **10 MHz clock input of about +2 to +4 dBm**. Input above +4 dBm may damage the chip. Lower input power may make the DDS output frequency and phase unstable.
4. When fitting the differential board, first attach its two edge-mount SMA connectors to the DDS with the two male-to-male adapters. Align the parts before soldering the connectors to the board. This keeps the connectors aligned in the assembled unit.

### 2.2 DDS clock and RF outputs

![AD9910 module and connectors](fig/fig1.png)

IOUT and its complementary output form a differential pair. The original setup had about 0.5 V DC offset at each connector. A suitable balun or differential circuit combines the RF signals and separates the RF path from DC, depending on the circuit used. Combining the opposite-polarity signals can double the voltage compared with one leg, a 6 dB voltage ratio. This does not guarantee a 6 dBm power gain. Output power depends on the load, matching and insertion loss. The GUI cannot select or combine the RF connectors.

![Differential output board](fig/diff.png)

A common IO_UPDATE does not make independent internal clocks phase coherent. This firmware also does not provide a full DDS synchronization and alignment procedure when the modules share an external reference.

### 2.3 Arduino Due wiring

Use the Due's Programming Port for upload and the 115200-baud serial connection. Connect all grounds and use the installed module and switch power supplies.

| Signal | Due connection |
| --- | --- |
| SDIO / COPI / MOSI | Central SPI header MOSI |
| SCK | Central SPI header SCK |
| IO_UPDATE | D25, shared |
| RESET | D24, shared |
| CS, DDS 1→20 | 35, 37, 39, 41, 47, 49, 51, 53, 52, 50, 48, 46, 44, 42, 40, 38, 36, 34, 32, 30 |
| Arduino shutter, DDS 1→20 | 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23 |

D0/D1 are reserved for serial. D31/D33/D43/D45 are connected to ground outside the Due; the firmware never drives them. PF0/PF1/PF2 are grounded to select Profile 0. The external 10 kΩ shutter pull-downs keep pins LOW while the pins are at high impedance. They cannot pull down a GPIO that is still driving HIGH after communication is lost.

Each RF path has an RF switch. Arduino LOW blocks the path; HIGH (3.3 V) opens it. The front-panel switch selects either Arduino or FPGA TTL control. This shutter-source switch is separate from the DDS clock-reference switch. The GUI changes only Arduino shutter GPIOs. If the panel selects FPGA TTL, control the RF switch from the FPGA system.

### 2.4 Breakout board

![Breakout board](fig/fig2.png)

DDS IDC pin 1 is GND on the CSB side. The first pin of the CS connector is GND, next to Arduino pin 53. Check the connector direction against the actual board. In the SPI section shown below, the left column is GND. The right column is RESET, IO_UPDATE, SDIO and SCK, from top to bottom.

![Breakout SPI section](fig/spi.png)

## 3. Installation and launch

1. Install Python 3.10+ with Tkinter.
2. Install Arduino CLI and the SAM Boards core:

   ```powershell
   arduino-cli core update-index
   arduino-cli core install arduino:sam
   ```

3. From this repository root:

   ```powershell
   python -m pip install -r requirements.txt
   python ad9910_gui.py
   ```

If your files are in an `AD9910_Main` subfolder, run `python -m pip install -r AD9910_Main/requirements.txt` and `python AD9910_Main/ad9910_gui.py` from the parent folder. The GUI needs PySerial and NumPy. Keep the calibration file and `frequency_corr.py` beside `ad9910_gui.py`. The old `AD9910_GUI/` subfolder is not needed.

Keep each `.ino` in a folder with the same name. The GUI checks the name before upload. The target FQBN is `arduino:sam:arduino_due_x_dbg`. Close other serial monitors before connecting or uploading.

## 4. Initialization and remembered settings

Select Arduino CLI, the sketch, Programming Port and number of enabled DDS modules. Choose INTERNAL or EXTERNAL for each DDS, or use All INTERNAL / All EXTERNAL. Click Compile, upload & initialize. The GUI builds and uploads the sketch, reconnects, waits for READY/HELLO, then sends the clock choices captured when you started, for example `CONFIG 3 IEI`.

The GUI saves the submitted settings to config only after the firmware confirms the same count and clock map, such as `OK CONFIG ACTIVE=3 CLOCKS=IEI`. It writes `initialization_config.json` through a temporary file, then replaces the old file in one operation. A failed configuration leaves the last successful config in place. Edits made while compiling or configuring do not change the submitted or saved choices.

Example of the config's relevant fields:

```json
{
  "version": 1,
  "dds_count": 3,
  "clock_modes": ["INTERNAL", "EXTERNAL", "INTERNAL"]
}
```

The GUI normally saves all 20 clock choices, including disabled channels. It sends only the first N to the hardware. A valid older map with fewer entries restores those entries; the remaining channels keep the first-use setting. The GUI checks the whole saved map before applying any entry. It still opens if the config is missing or invalid and reports config problems in the log.

If the matching firmware is already installed, close Initialization and click Connect. Wait for the handshake, then click Configure. You do not need to upload again. Configure resets the outputs. Changing a clock selector alone does not change the hardware or frequency correction. The new choices take effect after the firmware confirms them. Starting a new configuration or restarting the device clears the old active map until that confirmation.

## 5. Manual control

| Control | Behavior |
| --- | --- |
| Frequency + Hz/kHz/MHz | Requested frequency; starts in MHz; unit changes keep the exact Hz value |
| Amplitude + ASF/% | 14-bit scale factor from 0 to 16383, or the same setting as 0 to 100 % of full scale; not a calibrated RF power setting |
| Set / Enter | Check one row and write its frequency, amplitude and phase to the DDS buffers |
| Set all | Write all enabled rows to the buffers; apply them if Auto apply is on |
| APPLY ALL | Resend all enabled GUI rows, then issue one shared IO_UPDATE |
| Auto apply | Apply after Set, Enter, spinbox arrows, or DDS frequency wheel/Up/Down changes |
| Internal Shutter / Open | Immediate GPIO action; does not wait for APPLY |
| Read status | Show firmware state in the serial log |
| Reset to defaults | Immediate reset, retaining configured count and clock map |
| Close all Internal Shutters | Stop any local sweep and close configured Arduino shutters |

Changing units keeps the exact frequency: 100000001 Hz = 100000.001 kHz = 100.000001 MHz. Click the unit list to choose a unit. The mouse wheel does not change units.

Amplitude switches between raw ASF and percent of full scale. ASF is the value the firmware programs, 0 to 16383, and percent is the same setting scaled to 0 to 100 %. Percent accepts decimals; conversion rounds to the nearest ASF, and 100 % is exactly 16383. The unit chooses how the value is displayed and read, not how it is sent: the GUI always programs an integer ASF.

Over a frequency input, one wheel notch or Up/Down key press changes the value by 1 of the selected unit: 1 MHz, 1 kHz or 1 Hz. The DDS spinbox arrows use the same step. The fractional part is kept, and wheel/key changes stop at 0 and 499 MHz. This also works for sweep start/end inputs; editing those values only changes the sweep settings. For DDS rows, Auto apply controls whether a step is sent and applied. Over an amplitude input, the Up/Down keys step by 1 of the selected amplitude unit: 1 ASF or 1 %. Over other parts of the DDS table, including unit selectors, the wheel scrolls the channel list. You can also use the scrollbar.

Typing a value does not send it. With Auto apply off, Set writes the DDS buffers. A later shared IO_UPDATE can apply all values already in those buffers. APPLY ALL resends every enabled row before the update. Set all and APPLY ALL stop at the first invalid row. Earlier rows may already be buffered, but the GUI does not send the final update. Fix the input and try again.

Disconnect and normal application close try to stop the sweep and close the configured shutters before closing serial. These commands may fail if communication is lost. Status shows commanded or buffered values. It does not measure RF output, read back DDS registers or check PLL lock.

## 6. Frequency correction in the GUI

### 6.1 Where correction applies

The GUI adjusts frequency commands for internally clocked DDS modules. External channels use the requested frequency unchanged. The firmware does not read calibration files, receive correction coefficients or calculate corrected frequencies.

Correction changes the programmed FTW through the frequency command. It does not change PLL settings or correct amplitude and phase. It cannot control temperature, remove phase noise or jitter, or make channels phase coherent. Accuracy depends on the measurement reference and whether the fitted error still matches the module.

| Operation | What the GUI sends |
| --- | --- |
| Manual INTERNAL Set, Enter, Auto apply, Set all, APPLY ALL | One corrected frequency in the F command |
| INTERNAL sweep | Two corrected endpoints; Arduino steps between them |
| EXTERNAL manual or sweep | Requested frequency or endpoints unchanged; no calibration-file read |
| Initialization, Configure, Reset | Firmware's built-in uncorrected 100 MHz default, amplitude zero |
| Raw serial F or SWEEP START, in either clock mode | Already-programmed Hz values; firmware applies no correction |

The firmware-confirmed clock map determines which GUI channels receive correction. Editing the initialization selectors does not change that map. INTERNAL requests need a valid calibration row even at zero Hz. After checking the row, the code returns zero for a zero-frequency request.

### 6.2 Calibration file and sign convention

`frequency_correction.txt` contains CSV data. Frequencies and errors are in Hz. The first row starts with ID 0, followed by nominal calibration frequencies. Each later row starts with a DDS ID, counted from 1, followed by its measured errors at those frequencies. Row order does not matter.

Record error as measured output minus the nominal, uncorrected setting. A negative error means the output is below the requested frequency.

```text
0,0,25000000,50000000,100000000
1,0,-72,-143,-280
2,0,-357,-704,-1310
3,0,0,0,0
```

The example shows the format. Use measurements from your modules in the actual file. You need at least two finite reference values, each zero or greater and in strictly increasing order. Every error row must have the same number of finite samples. DDS IDs must be unique and within 1 to 20. Each internal channel you use needs a row. Missing files or rows, duplicate IDs, invalid samples or a failed fit block the request. A row of zero errors leaves the frequency unchanged.

The repository data belongs to specific modules. If you change a module's DDS ID, reference clock or setup, its row may no longer apply. Keep the measurements for your installation. The current reference points end at 400 MHz. Above that, the code extends the fitted line; this file has no measured calibration point at 499 MHz. The GUI allows those requests, so measure the frequency error across the range you plan to use.

### 6.3 Fit and the 1 kHz join

NumPy fits a straight line to each channel's reference frequencies f and measured errors. It uses an unweighted first-degree least-squares fit:

```text
error(f) ≈ k*f + b
k: dimensionless; b: Hz
```

At and above 1 kHz, use the linear inverse of the fitted error model. Below 1 kHz, keep the straight line from (0,0) to the rounded corrected 1 kHz point:

```text
R(f) = (f - b) / (1 + k)
anchor_Hz = round_to_nearest_even(R(1000))

F(0) = 0
F(f) = round_to_nearest_even(f * anchor_Hz / 1000)  for 0 < f < 1000 Hz
F(f) = round_to_nearest_even(R(f))                 for f >= 1000 Hz
```

The 1 kHz anchor is the linear correction result already rounded to integer Hz. The low-frequency line uses that integer anchor and exact rational scaling before its final nearest-even rounding. This avoids floating-point errors at half-Hz ties. Both branches meet at the same rounded 1 kHz value.

For k=0 and b=-10 Hz, F(1000)=1010 Hz, so F(500)=505 Hz and F(100000000)=100000010 Hz. With b=100 Hz instead, F(1000)=900 Hz and F(500)=450 Hz. External channels keep their requested values unchanged.

The fitted model predicts measured output as `(1+k)*programmed_Hz+b`. Solving for the programmed frequency gives `(f-b)/(1+k)`. This is the algebraic inverse of that model; real accuracy still depends on how well the measured data follows the fitted line. A zero request stays zero. For other requests, the gain `1+k` must be finite and positive. The final rounded value must be within 0 to 499999999 Hz. Invalid results are rejected rather than clamped or sent without correction.

### 6.4 Manual data flow and functions

```mermaid
flowchart TD
    A[GUI requested frequency] --> B[Convert to integer Hz; enforce 0..499 MHz]
    B --> C{Confirmed clock mode}
    C -->|INTERNAL| D[Read CSV; select DDS ID; fit error k and b]
    D --> E[Apply piecewise GUI correction; check programmed range]
    C -->|EXTERNAL| F[Use requested Hz unchanged]
    E --> G[F command contains programmed Hz]
    F --> G
    G --> H[Arduino computes FTW at nominal 1 GHz SYSCLK]
    H --> I[Write Profile 0 over SPI]
    I --> J[Shared IO_UPDATE applies buffered values]
```

`FTW = round(programmed_Hz * 2^32 / 1000000000)` uses the firmware's integer rounding. Nominal FTW resolution is about 0.233 Hz; application commands use integer Hz. A saved change to the calibration file takes effect on the next manual request. Finish saving before sending a request.

| Function in frequency_corr.py | Job |
| --- | --- |
| load_correction | Read and check the CSV data; no fitting |
| fit_channel | Fit the selected DDS once and return error k/b |
| corrected_with_coefficients | Apply the piecewise correction and check its result |
| corrected_frequency | Read, fit and correct in one call for other scripts |
| corrected_sweep_endpoints | Correct the two endpoints and reject equal programmed results |

The old freq_corr validation call and validate_sweep_range function are removed. Reading the file no longer fits every DDS row. Endpoint sweeps do not need to check intermediate points of the old correction curve because Arduino never evaluates that curve.

## 7. Arduino-timed sweep with programmed endpoints

Use the Ext10MHz firmware that advertises `SWEEP_FORMAT=RAW_V1`. The GUI corrects only the start and end values. Arduino then uses integer steps between those programmed frequencies. It has no frequency-calibration code or coefficients.

The sweep uses an Arduino hardware timer to update Profile 0. It does not use the AD9910 digital ramp generator, RAM playback or a GUI timer. The GUI sends one command, without sending each point separately.

| Setting | Meaning |
| --- | --- |
| DDS | One enabled channel |
| Start / End in GUI | Requested frequencies in Hz/kHz/MHz, each 0 to 499 MHz |
| Endpoints sent to Arduino | Corrected integer Hz for INTERNAL; unchanged Hz for EXTERNAL; each 0 to 499999999 Hz |
| Step time | s or ms; minimum 0.05 ms, maximum 1 s; integer-microsecond resolution |
| Total steps N | Number of timed updates; a positive integer |
| Calculated GUI step | (End-Start)/N on the requested grid; magnitude at least 1 Hz |
| Total time | N times step time, at most 3600 s |
| Frequency points | N+1: the start point plus N updates |

For 100 to 110 MHz, a 0.05 ms step time and N=2000 give a nominal step of +5 kHz, a total time of 0.1 s and 2001 points. Descending sweeps also work. The programmed step can differ from the displayed requested step. Rounding can produce repeated programmed points when the corrected span is smaller than the number of steps. Equal corrected endpoints are rejected before starting.

### 7.1 Data flow

1. The GUI checks the channel, requested endpoints, time, count and confirmed clock mode. Set the amplitude and APPLY before starting.
2. For INTERNAL, it reads the CSV once, fits k/b and corrects only the two endpoints with the piecewise method. For EXTERNAL, it keeps the endpoints unchanged without reading the file.
3. It checks the programmed endpoints against the serial limit, then sends `SWEEP START <dds> <programStartHz> <programEndHz> <stepUs> <steps>`.
4. Arduino applies the first endpoint immediately. TC6 (TC2 channel 0) then triggers N updates. The timer runs at 42 MHz, with RC = 42 times stepUs on the 84 MHz Due.
5. Each interrupt calculates the next integer programmed frequency, converts it to FTW, writes Profile 0 and pulses IO_UPDATE. The interrupt does not read a file, fit data, allocate memory or print to serial.
6. The main loop reports progress about every 200 ms. `F` is the programmed frequency. Firmware reports no nominal or user-frequency field.

The GUI keeps its original requested endpoints and uses the reported step index to show the requested grid beside the programmed value. It does not put the programmed frequency back into a field that will be corrected again. If it discovers a running sweep whose requested endpoints it does not know, it shows programmed progress and leaves the existing user targets unchanged.

Changing the CSV during a run does not change the programmed endpoints. Stop and start again to use new data.

### 7.2 Interpolation is an approximation

Only the endpoints are corrected. The programmed points between them lie on one straight line. Within either side of the 1 kHz join, this follows the same continuous linear correction; the requested and programmed integer grids can still differ because each uses integer steps. A sweep crossing 1 kHz uses one line across two different branches, so intermediate values are an approximation. The software does not split the sweep or change its time/count.

For k=0, b=-10 Hz and a requested 500 to 2000 Hz sweep with N=3:

| Point | Requested grid, Hz | Programmed sweep, Hz | GUI correction of that point alone, Hz |
| --- | --- | --- | --- |
| Start | 500 | 505 | 505 |
| 1 | 1000 | 1006 | 1010 |
| 2 | 1500 | 1508 | 1510 |
| End | 2000 | 2010 | 2010 |

The intermediate column shows the actual endpoint interpolation, including integer-step rounding. Verify whether this approximation meets the experiment's accuracy needs. Applying Set to a displayed requested grid point after stopping can change the programmed frequency by this approximation difference; it does not mean the GUI has corrected the old programmed value twice.

### 7.3 Exact programmed endpoints and timing

Arduino divides the programmed frequency difference into integer steps and carries the remainder forward. It stores no full point table. For raw endpoints 100 and 110 Hz with N=3, the programmed points are 100, 103, 106, 110 Hz. Update N reaches the exact programmed endpoint.

The start point takes effect immediately. Total time is N timer intervals from that point. Completion and Stop keep the last programmed frequency, amplitude, phase and shutter state. Programmed F=0 forces the effective amplitude to zero. Run IDs prevent delayed reports from an older run from changing the current run. Closing shutters keeps restart blocked until the stop is confirmed; Reset keeps profile edits blocked until its acknowledgement or timeout.

During a sweep, manual F/A/P/APPLY edits are disabled in the GUI and rejected by firmware. Stop, reset, reconfiguration and disconnect request stopping first. IO_UPDATE at sweep start can also apply buffered values on other channels; apply or clear those values first. Stop is handled by the main loop, not a separate hardware emergency stop.

The accepted minimum is still 50 microseconds. This does not guarantee RF settling, jitter or a reliable period on every setup. If a write runs into the next timer period, firmware stops with OVERRUN and keeps the last output. Increase step time if needed and measure IO_UPDATE/RF timing. The Due core turns the requested 10 MHz SPI clock into about 9.33 MHz; the legacy sketch requests 2 MHz.

A local sweep runs without receiving each point from the computer. Unplugging USB does not send Stop; reset or power loss can interrupt operation separately.

## 8. Serial and register reference

Serial uses 115200 baud and ASCII commands, each ending with a newline. DDS IDs are 1 to 20. Replies begin with READY, OK, ERR or DATA. Protocol 3 sends a separate I/E choice for each DDS. The old protocol 2 firmware uses one clock choice for all channels and cannot be used with this GUI.

```text
HELLO
CONFIG 3 IEI
F 1 100000010
A 1 0.1
P 1 90
APPLY ALL
SHUTTER 1 0
STATUS
SWEEP START 1 100000010 110000010 50 2000
SWEEP STATUS
SWEEP STOP
RESET
```

CONFIG needs exactly N clock letters. Raw F commands and raw SWEEP endpoints contain the exact Hz values to program, within 0 to 499999999 Hz. The GUI uses the smaller request range described above. Firmware treats raw frequencies the same in INTERNAL and EXTERNAL modes; it performs no calibration.

Typical sweep report:

```text
DATA SWEEP STATE=RUNNING RUN=1 CH=1 START_HZ=100000010 END_HZ=110000010 INDEX=1 STEPS=3 STEP_US=50 F=103333343
```

The final states are DONE, STOPPED and OVERRUN. The primary sketch includes `SWEEP=LOCAL SWEEP_FORMAT=RAW_V1 MIN_STEP_US=50` in HELLO/READY. New GUI versions enable sweep only with RAW_V1. Firmware strictly rejects the old extra k/b arguments instead of ignoring them. Older coefficient-based sweep firmware remains usable for manual control, but its sweep is disabled by the new GUI. The legacy direct-1-GHz sketch still has no local sweep support. Use matching RAW_V1 primary firmware. If RAW_V1 is already installed, changing this GUI correction formula does not require another firmware upload.

Backups made before this update are kept in the project root `backups/`. The update keeps your existing calibration table and initialization config; the repository samples do not overwrite measured data.

| Register/clock | Value |
| --- | --- |
| CFR1 | `0x00000002` |
| CFR2 | `0x01000020` |
| CFR3, internal 40 MHz ×25 | `0x0538C132` |
| CFR3, external 10 MHz ×100 | `0x0538C1C8` |
| CFR3, legacy direct external 1 GHz | `0x073FC000` |
| Profile | Profile 0, PF0/PF1/PF2 grounded |
| SPI | Mode 0; separate CS for each DDS |

PLL initialization waits a fixed 10 ms. The firmware does not check a lock pin. Register and status reports cannot confirm that an external clock is present or that the PLL has locked.

## 9. Troubleshooting and verification

| Symptom | Check |
| --- | --- |
| Missing Python module | Install requirements with the Python interpreter that runs the GUI |
| Sketch/folder mismatch | `.ino` basename must match its immediate folder |
| No serial port / upload failure | Check the Programming Port, USB cable, Arduino CLI and board core. Close other serial monitors. |
| No RF after initialization/reset | Amplitude starts at zero. Set it and click APPLY. Check module power, the clock switch and the shutter control source. |
| Correction failed | Check the internal DDS ID and CSV values. Check that the gain 1+k is positive and that the result fits the serial frequency limit. External channels do not need the CSV. |
| GUI and F-command frequencies differ | The GUI keeps requested values; F is programmed Hz. Internal correction and endpoint interpolation can make them differ. |
| External channel appears calibrated | Click Configure to apply the selected clock map. Changing a selector alone does not change hardware settings. |
| Clock choices revert | Settings are saved after the firmware confirms CONFIG. Check the log for file-saving errors. |
| Sweep disabled | Upload Ext10MHz RAW_V1 firmware. Older coefficient-based sweep firmware is incompatible with the new sweep packet. |
| Sweep rejected | Check requested/programmed limits, the 1 kHz anchor for low-frequency correction, distinct programmed endpoints and a nominal step of at least 1 Hz. |
| OVERRUN | Increase step time and measure hardware timing |

Run the Python behavior tests with `python -m unittest discover -v`. The firmware tests in `tests/firmware_host.cpp` use the stubs in `tests/stubs/` and build with a C++11 compiler. They check raw endpoint packets, rejection of old packets, integer updates, Stop/OVERRUN and the unchanged serial limit. Compile both sketches with Arduino CLI before uploading. Compilation and simulation do not measure timing, PLL lock, spectral purity or calibration accuracy on the actual board.

## Appendix: module header labels

| Board label | Chip/function |
| --- | --- |
| DC barrel | Module 5 V supply. The original notes recommend a supply above 1 A; check your module's needs. |
| PWR | EXT_PWR_DWN, active HIGH; ground if unused in this installation |
| SDIO | Serial data input/output |
| DPH | DRHOLD, digital-ramp hold, active HIGH |
| DRO | DROVER, digital-ramp completion output |
| IOUP | IO_UPDATE |
| PF0/PF1/PF2 | Profile-select inputs, grounded here |
| RST | MASTER RESET, active HIGH |
| SCK | Serial clock |
| DRC | DRCTL, digital-ramp control |
| OSK | Output shift-keying control |
| CSB | Active-low chip select |
| GND | Common module/controller ground |

Check your module's schematic or datasheet before leaving unused pins floating or connecting them to ground.
