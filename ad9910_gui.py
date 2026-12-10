"""AD9910 Main: saved per-DDS clocks, internal-reference correction and sweep."""

from __future__ import annotations

import queue
import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from frequency_corr import (CORRECTION_PATH, corrected_with_coefficients,
                            fit_channel, corrected_sweep_endpoints)

try:
    import serial
    from serial.tools import list_ports
except ImportError as exc:  # pragma: no cover - gives a useful launch error
    raise SystemExit("pyserial is required: python -m pip install pyserial") from exc


BAUD_RATE = 115200
CHANNEL_COUNT = 20
MAX_FREQUENCY = 499_000_000  # Operator request limit (Hz).
MAX_PROGRAMMED_FREQUENCY = 499_999_999  # Serial/firmware range stays unchanged.
MAX_AMPLITUDE_ASF = 16383  # 14-bit amplitude scale factor: 0 .. 2^N_am - 1.
INITIAL_FREQUENCY = 100_000_000
PROGRAMMING_PORT_FQBN = "arduino:sam:arduino_due_x_dbg"
FREQUENCY_UNITS = {"Hz": 1, "kHz": 1000, "MHz": 1000000}
TIME_UNITS = {"s": 1000000, "ms": 1000}
AMPLITUDE_UNITS = ("ASF", "%")


def scaled_integer(text: str, scale: int, label: str) -> int:
    try:
        value = Decimal(text.strip()) * scale
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{label}: enter a numeric value.") from exc
    if not value.is_finite() or value != value.to_integral_value():
        raise ValueError(f"{label}: value must resolve to an integer base unit.")
    return int(value)


def format_scaled(value: int, scale: int) -> str:
    text = format(Decimal(value) / scale, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def frequency_in_hz(text: str, unit: str) -> int:
    """Accept decimal kHz/MHz while retaining exact 1 Hz resolution."""
    if unit not in FREQUENCY_UNITS:
        raise ValueError("Unknown frequency unit")
    hz = scaled_integer(text, FREQUENCY_UNITS[unit], "Frequency")
    if not 0 <= hz <= MAX_FREQUENCY:
        raise ValueError("GUI frequency must be 0..499 MHz, with minimum resolution 1 Hz.")
    return hz


def convert_frequency(text: str, old_unit: str, new_unit: str) -> str:
    hz = frequency_in_hz(text, old_unit)
    if new_unit not in FREQUENCY_UNITS:
        raise ValueError("Unknown frequency unit")
    return format_scaled(hz, FREQUENCY_UNITS[new_unit])


def amplitude_in_asf(text: str, unit: str) -> int:
    """Convert an amplitude entered in ASF or percent into the 14-bit ASF."""
    if unit == "ASF":
        asf = scaled_integer(text, 1, "Amplitude")
        if not 0 <= asf <= MAX_AMPLITUDE_ASF:
            raise ValueError(f"Amplitude must be 0..{MAX_AMPLITUDE_ASF} ASF.")
        return asf
    if unit != "%":
        raise ValueError("Unknown amplitude unit")
    try:
        percent = Decimal(text.strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Amplitude: enter a numeric value.") from exc
    if not percent.is_finite() or not 0 <= percent <= 100:
        raise ValueError("Amplitude must be 0..100 %.")
    return int((percent * MAX_AMPLITUDE_ASF / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def format_amplitude(asf: int, unit: str) -> str:
    """Display one ASF value in the selected unit, without trailing zeros."""
    if unit == "ASF":
        return str(asf)
    if unit != "%":
        raise ValueError("Unknown amplitude unit")
    percent = (Decimal(asf) * 100 / MAX_AMPLITUDE_ASF).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )
    text = format(percent, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def convert_amplitude(text: str, old_unit: str, new_unit: str) -> str:
    """Four percent decimals keep ASF -> percent -> ASF exact for all 0..16383."""
    return format_amplitude(amplitude_in_asf(text, old_unit), new_unit)


def amplitude_spin_options(unit: str) -> dict:
    """Spinbox range and display for the selected amplitude unit."""
    if unit == "ASF":
        return {"from_": 0, "to": MAX_AMPLITUDE_ASF, "increment": 1, "format": "%.0f"}
    if unit == "%":
        return {"from_": 0, "to": 100, "increment": 1, "format": "%.4f"}
    raise ValueError("Unknown amplitude unit")


@dataclass
class ChannelWidgets:
    frequency: tk.StringVar
    amplitude: tk.StringVar
    phase: tk.StringVar
    shutter: tk.BooleanVar
    widgets: list[tk.Widget]
    frequency_unit: tk.StringVar
    frequency_spin: ttk.Spinbox
    amplitude_unit: tk.StringVar
    amplitude_spin: ttk.Spinbox
    previous_unit: str = "MHz"
    previous_amplitude_unit: str = "ASF"


@dataclass
class SweepState:
    channel: int
    start_hz: int
    end_hz: int
    interval_us: int
    steps: int
    run_id: int | None = None
    stopping: bool = False
    program_start_hz: int | None = None
    program_end_hz: int | None = None
    requested_known: bool = True


class AD9910App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("AD9910 Main Controller")
        self.root.minsize(900, 650)

        self.serial_port: serial.Serial | None = None
        self.serial_lock = threading.Lock()
        self.reader_stop = threading.Event()
        self.reader_thread: threading.Thread | None = None
        self.rx_queue: queue.Queue[str] = queue.Queue()
        self.ready_seen = False
        self.configured_count = 0
        self.shutter_channel_count = 0
        self.config_attempt_id = 0
        self.profile_reset_pending = False
        self.profile_reset_attempt = 0
        self.frequency_wheel_remainders: dict[tk.Widget, float] = {}
        self.config_sent = False
        self.pending_initialization = False
        self.connect_attempts = 0
        self.initializer: tk.Toplevel | None = None

        # First-launch defaults; a saved configuration overrides these below.
        self.cli_var = tk.StringVar(value="")
        self.ino_var = tk.StringVar(value=str(
            Path(__file__).resolve().parent / "AD9910_Due_Mixed_Ext10MHz" / "AD9910_Due_Mixed_Ext10MHz.ino"
        ))
        self.firmware_clock_note_var = tk.StringVar()
        self.ino_var.trace_add("write", self._update_firmware_clock_note)
        self._update_firmware_clock_note()
        self.init_status_var = tk.StringVar(value="Select the firmware, port, and DDS count.")

        self.port_var = tk.StringVar()
        self.count_var = tk.IntVar(value=20)
        self.clock_vars = [tk.StringVar(value="INTERNAL") for _ in range(CHANNEL_COUNT)]
        self.requested_map = ""
        self.active_map = ""
        self.auto_apply_var = tk.BooleanVar(value=False)
        self.connection_var = tk.StringVar(value="Disconnected")
        self.channel_rows: list[ChannelWidgets] = []
        self.sweep_state: SweepState | None = None
        self.sweep_after_id: str | None = None
        self.local_sweep_supported = False
        self.local_sweep_min_us = 50
        self.sweep_channel_var = tk.StringVar(value="1")
        self.sweep_start_var = tk.StringVar(value="100")
        self.sweep_end_var = tk.StringVar(value="110")
        self.sweep_unit_var = tk.StringVar(value="MHz")
        self.sweep_steps_var = tk.StringVar(value="2000")
        self.sweep_interval_var = tk.StringVar(value="0.05")
        self.sweep_time_unit_var = tk.StringVar(value="ms")
        self.sweep_step_unit_var = tk.StringVar(value="kHz")
        self.sweep_previous_unit = "MHz"
        self.sweep_previous_time_unit = "ms"
        self.sweep_summary_var = tk.StringVar()
        for variable in (self.sweep_start_var, self.sweep_end_var, self.sweep_unit_var,
                         self.sweep_steps_var, self.sweep_interval_var,
                         self.sweep_time_unit_var, self.sweep_step_unit_var):
            variable.trace_add("write", self._update_sweep_summary)
        self._update_sweep_summary()
        self.sweep_status_var = tk.StringVar(value="Local sweep requires updated Ext10MHz firmware.")
        self.sweep_progress_var = tk.DoubleVar(value=0)

        self.settings_path = Path(__file__).resolve().parent / "initialization_config.json"
        self.pending_settings = None
        self._build_ui()
        self._load_settings()
        self.refresh_ports()
        self._set_controls_enabled(False)
        self.root.after(50, self._drain_rx_queue)
        self.root.after(0, self.show_initialization_dialog)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _unit_combo(self, parent, variable: tk.StringVar, units, width: int = 6) -> ttk.Combobox:
        combo = ttk.Combobox(parent, textvariable=variable, values=tuple(units), state="readonly", width=width)
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            combo.bind(sequence, self._block_unit_wheel)
        return combo

    def _bind_frequency_steps(self, widget, variable, unit, on_change=None) -> None:
        for sequence,direction in (("<Up>",1),("<Down>",-1)):
            widget.bind(sequence,lambda event,d=direction:
                self._frequency_key(event,variable,unit,d,on_change))
        for sequence in ("<MouseWheel>","<Button-4>","<Button-5>"):
            widget.bind(sequence,lambda event:
                self._frequency_wheel(event,variable,unit,on_change))

    def _step_frequency_value(self, variable, unit, steps: int) -> bool:
        try:
            selected = unit.get()
            current = frequency_in_hz(variable.get(),selected)
            scale = FREQUENCY_UNITS[selected]
        except ValueError as exc:
            messagebox.showerror("Frequency step",str(exc))
            return False
        value = max(0,min(MAX_FREQUENCY,current + steps * scale))
        if value == current:
            return False
        variable.set(format_scaled(value,scale))
        return True

    def _frequency_key(self, event, variable, unit, direction, on_change) -> str:
        if event.widget.instate(["disabled"]) or event.widget.instate(["readonly"]):
            return "break"
        if self._step_frequency_value(variable,unit,direction) and on_change is not None:
            on_change()
        return "break"

    def _frequency_wheel(self, event, variable, unit, on_change) -> str:
        widget = event.widget
        if widget.instate(["disabled"]) or widget.instate(["readonly"]):
            self.frequency_wheel_remainders.pop(widget,None)
            return self._block_unit_wheel(event)
        number = getattr(event,"num",None)
        if number in (4,5):
            steps = 1 if number == 4 else -1
        elif sys.platform == "darwin":
            steps = int(event.delta)
        else:
            remainder = self.frequency_wheel_remainders.get(widget,0.0) + event.delta / 120
            steps = int(remainder)
            self.frequency_wheel_remainders[widget] = remainder - steps
        if steps and self._step_frequency_value(variable,unit,steps) and on_change is not None:
            on_change()
        return "break"

    def _block_unit_wheel(self, event) -> str:
        # Unit selectors never cycle on wheel input. Inside the DDS table the
        # same gesture scrolls the table, including when the selector has focus.
        widget = event.widget
        canvas = getattr(self, "dds_canvas", None)
        while widget is not None:
            if canvas is not None and widget is canvas:
                return self._scroll_dds(event)
            widget = getattr(widget, "master", None)
        return "break"

    def _scroll_dds(self, event) -> str:
        number = getattr(event, "num", None)
        if number in (4, 5):
            units = -1 if number == 4 else 1
        elif sys.platform == "darwin":
            units = -int(event.delta)
        else:
            self.dds_wheel_remainder += -event.delta / 120
            units = int(self.dds_wheel_remainder)
            self.dds_wheel_remainder -= units
        if units:
            self.dds_canvas.yview_scroll(units * 3, "units")
        return "break"

    def _bind_dds_scroll(self, widget) -> None:
        tags = widget.bindtags()
        if self.dds_scroll_tag not in tags:
            widget.bindtags((tags[0], self.dds_scroll_tag, *tags[1:]))
        for child in widget.winfo_children():
            self._bind_dds_scroll(child)

    def _build_ui(self) -> None:
        top = ttk.Frame(self.root, padding=10)
        top.pack(fill=tk.X)

        ttk.Label(top, text="Programming Port:").grid(row=0, column=0, sticky="w")
        self.port_combo = ttk.Combobox(top, textvariable=self.port_var, width=30)
        self.port_combo.grid(row=0, column=1, padx=5, sticky="ew")
        ttk.Button(top, text="Refresh", command=self.refresh_ports).grid(row=0, column=2, padx=3)
        self.connect_button = ttk.Button(top, text="Connect", command=self.toggle_connection)
        self.connect_button.grid(row=0, column=3, padx=3)
        ttk.Label(top, textvariable=self.connection_var).grid(row=0, column=4, padx=10)

        ttk.Label(top, text="Enabled DDS:").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.count_spin = ttk.Spinbox(
            top, from_=1, to=20, textvariable=self.count_var, width=6
        )
        self.count_spin.grid(row=1, column=1, sticky="w", padx=5, pady=(8, 0))
        self.configure_button = ttk.Button(top, text="Configure", command=self.configure_channels)
        self.configure_button.grid(row=1, column=2, padx=3, pady=(8, 0))
        self.auto_check = ttk.Checkbutton(top, text="Auto apply", variable=self.auto_apply_var)
        self.auto_check.grid(row=1, column=3, padx=3, pady=(8, 0))
        top.columnconfigure(1, weight=1)

        toolbar = ttk.Frame(self.root, padding=(10, 0, 10, 8))
        toolbar.pack(fill=tk.X)
        self.stage_all_button = ttk.Button(toolbar, text="Set all", command=self.stage_all)
        self.stage_all_button.pack(side=tk.LEFT, padx=(0, 5))
        self.apply_button = ttk.Button(toolbar, text="APPLY ALL", command=self.apply_all)
        self.apply_button.pack(side=tk.LEFT, padx=5)
        self.status_button = ttk.Button(toolbar, text="Read status", command=lambda: self.send("STATUS"))
        self.status_button.pack(side=tk.LEFT, padx=5)
        self.reset_button = ttk.Button(
            toolbar, text="Reset to defaults", command=self.reset_firmware
        )
        self.reset_button.pack(side=tk.LEFT, padx=5)
        self.close_all_button = ttk.Button(
            toolbar, text="Close all Internal Shutters", command=self.close_all_shutters
        )
        self.close_all_button.pack(side=tk.LEFT, padx=5)
        ttk.Button(toolbar, text="Initialization...", command=self.show_initialization_dialog).pack(
            side=tk.RIGHT, padx=5
        )

        self._build_sweep_ui()

        table_container = ttk.Frame(self.root, padding=(10, 0))
        table_container.pack(fill=tk.BOTH, expand=True)
        canvas = tk.Canvas(table_container, highlightthickness=0, yscrollincrement=20)
        self.dds_canvas = canvas
        self.dds_wheel_remainder = 0.0
        self.dds_scroll_tag = f"DDSScroll{id(self)}"
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.root.bind_class(self.dds_scroll_tag, sequence, self._scroll_dds)
        scrollbar = ttk.Scrollbar(table_container, orient=tk.VERTICAL, command=canvas.yview)
        self.table = ttk.Frame(canvas)
        self.table.bind(
            "<Configure>", lambda event: canvas.configure(scrollregion=canvas.bbox("all"))
        )
        canvas_window = canvas.create_window((0, 0), window=self.table, anchor="nw")
        canvas.bind(
            "<Configure>", lambda event: canvas.itemconfigure(canvas_window, width=event.width)
        )
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        headings = (
            "DDS", "Frequency", "Amplitude", "Phase (deg)",
            "Internal Shutter", "Set"
        )
        for column, heading in enumerate(headings):
            ttk.Label(self.table, text=heading, anchor="center").grid(
                row=0, column=column, padx=4, pady=4, sticky="ew"
            )
        for column in (1, 2, 3):
            self.table.columnconfigure(column, weight=1)

        for index in range(CHANNEL_COUNT):
            self._create_channel_row(index)
        self._bind_dds_scroll(table_container)

        log_frame = ttk.LabelFrame(self.root, text="Serial log", padding=5)
        log_frame.pack(fill=tk.BOTH, padx=10, pady=10)
        self.log = tk.Text(log_frame, height=9, state=tk.DISABLED, wrap=tk.NONE)
        log_scroll = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=self.log.yview)
        self.log.configure(yscrollcommand=log_scroll.set)
        self.log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        log_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    def _build_sweep_ui(self) -> None:
        frame = ttk.LabelFrame(self.root, text="Frequency sweep (Arduino timer, one DDS)", padding=8)
        frame.pack(fill=tk.X, padx=10, pady=(0, 8))
        self.sweep_input_widgets: list[tk.Widget] = []
        ttk.Label(frame, text="DDS:").grid(row=0, column=0, sticky="w")
        self.sweep_channel_combo = ttk.Combobox(
            frame, textvariable=self.sweep_channel_var, width=5, state="readonly",
        )
        self.sweep_channel_combo.grid(row=0, column=1, padx=(4, 12), sticky="w")
        self.sweep_input_widgets.append(self.sweep_channel_combo)
        for column, label, variable in (
            (2, "Start:", self.sweep_start_var), (4, "End:", self.sweep_end_var),
        ):
            ttk.Label(frame, text=label).grid(row=0, column=column, sticky="w")
            entry = ttk.Entry(frame, textvariable=variable, width=14)
            entry.grid(row=0, column=column + 1, padx=(4, 12), sticky="w")
            self._bind_frequency_steps(entry,variable,self.sweep_unit_var)
            self.sweep_input_widgets.append(entry)
        units = self._unit_combo(frame, self.sweep_unit_var, FREQUENCY_UNITS)
        units.grid(row=0, column=6, sticky="w")
        units.bind("<<ComboboxSelected>>", self.change_sweep_frequency_unit)
        self.sweep_input_widgets.append(units)
        ttk.Label(frame, text="Step time:").grid(row=1, column=0, pady=(6, 0), sticky="w")
        timing = ttk.Frame(frame)
        timing.grid(row=1, column=1, padx=(4, 12), pady=(6, 0), sticky="w")
        time_entry = ttk.Entry(timing, textvariable=self.sweep_interval_var, width=8)
        time_entry.pack(side=tk.LEFT)
        time_units = self._unit_combo(timing, self.sweep_time_unit_var, TIME_UNITS, width=4)
        time_units.pack(side=tk.LEFT, padx=(4, 0))
        time_units.bind("<<ComboboxSelected>>", self.change_sweep_time_unit)
        ttk.Label(frame, text="Total steps:").grid(row=1, column=2, pady=(6, 0), sticky="w")
        count_entry = ttk.Entry(frame, textvariable=self.sweep_steps_var, width=12)
        count_entry.grid(row=1, column=3, padx=(4, 12), pady=(6, 0), sticky="w")
        self.sweep_input_widgets.extend((time_entry, time_units, count_entry))
        self.sweep_start_button = ttk.Button(frame, text="Start sweep", command=self.start_sweep)
        self.sweep_start_button.grid(row=1, column=4, columnspan=2, pady=(6, 0), sticky="w")
        self.sweep_stop_button = ttk.Button(frame, text="Stop sweep", command=self.stop_sweep)
        self.sweep_stop_button.grid(row=1, column=6, pady=(6, 0), sticky="w")
        summary = ttk.Frame(frame)
        summary.grid(row=2, column=0, columnspan=7, sticky="ew", pady=(6, 0))
        ttk.Label(summary, textvariable=self.sweep_summary_var, foreground="#205080",
                  wraplength=650, justify=tk.LEFT).pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.sweep_step_unit_combo = self._unit_combo(summary, self.sweep_step_unit_var, ("Hz", "kHz"))
        self.sweep_step_unit_combo.pack(side=tk.RIGHT)
        ttk.Label(summary, text="Step unit:").pack(side=tk.RIGHT, padx=(8, 4))
        ttk.Label(
            frame, wraplength=850, justify=tk.LEFT,
            text=("Updated Ext10MHz firmware required. Minimum step time: 0.05 ms; maximum: 1 s. "
                  "Minimum frequency step: 1 Hz (0.001 kHz). "
                  "Total steps = timed updates; frequency points = steps + 1. Maximum total time 3600 s. "
                  "Stop holds the last output. "
                  "Apply amplitude/open shutter first; starting also applies pending edits."),
        ).grid(row=3, column=0, columnspan=7, sticky="w", pady=(6, 0))
        ttk.Label(frame, textvariable=self.sweep_status_var, foreground="#205080", wraplength=750).grid(
            row=4, column=0, columnspan=6, sticky="w", pady=(6, 0),
        )
        ttk.Progressbar(frame, variable=self.sweep_progress_var, maximum=100, length=100).grid(
            row=4, column=6, sticky="ew", pady=(6, 0),
        )

    def _read_sweep_parameters(self) -> tuple[int, int, int, int]:
        start = frequency_in_hz(self.sweep_start_var.get(), self.sweep_unit_var.get())
        end = frequency_in_hz(self.sweep_end_var.get(), self.sweep_unit_var.get())
        unit = self.sweep_time_unit_var.get()
        if unit not in TIME_UNITS:
            raise ValueError("Select s or ms for step time.")
        interval = scaled_integer(self.sweep_interval_var.get(), TIME_UNITS[unit], "Step time")
        try:
            steps = int(self.sweep_steps_var.get())
        except ValueError as exc:
            raise ValueError("Total steps must be an integer.") from exc
        if start == end:
            raise ValueError("Start and end frequencies must differ.")
        if not self.local_sweep_min_us <= interval <= 1000000:
            raise ValueError(f"Step time must be {self.local_sweep_min_us / 1000:g}..1000 ms (maximum 1 s).")
        if steps < 1:
            raise ValueError("Total steps must be a positive integer.")
        if steps > abs(end - start):
            raise ValueError("Frequency step must be at least 1 Hz (0.001 kHz); reduce total steps.")
        if steps * interval > 3600000000:
            raise ValueError("Calculated total time exceeds 3600 seconds.")
        return start, end, interval, steps

    def _update_sweep_summary(self, *_args: str) -> None:
        if self.sweep_state is not None and not self.sweep_state.requested_known:
            sweep = self.sweep_state
            self.sweep_summary_var.set(
                f"Device sweep: programmed {sweep.program_start_hz} to {sweep.program_end_hz} Hz; "
                "requested endpoints are unknown."
            )
            return
        try:
            start, end, interval, steps = self._read_sweep_parameters()
        except ValueError as exc:
            self.sweep_summary_var.set(f"Sweep calculation: {exc}")
            return
        distance = abs(end - start)
        quotient, remainder = divmod(distance, steps)
        sign = 1 if end > start else -1
        unit = self.sweep_step_unit_var.get()
        scale = FREQUENCY_UNITS[unit]
        average = (end - start) / steps / scale
        if remainder:
            increment = (f"Frequency step (average): {average:+.9g} {unit} "
                         f"(actual: {sign * quotient / scale:+.9g} or {sign * (quotient + 1) / scale:+.9g} {unit})")
        else:
            increment = f"Frequency step: {average:+.9g} {unit}"
        total_us = interval * steps
        self.sweep_summary_var.set(
            f"{increment}\nTotal time: {total_us / 1000000:.12g} s "
            f"({total_us / 1000:.12g} ms) | Frequency points: {steps + 1:,}"
        )

    def change_sweep_frequency_unit(self, _event=None) -> None:
        selected = self.sweep_unit_var.get()
        try:
            start = convert_frequency(self.sweep_start_var.get(), self.sweep_previous_unit, selected)
            end = convert_frequency(self.sweep_end_var.get(), self.sweep_previous_unit, selected)
        except ValueError as exc:
            self.sweep_unit_var.set(self.sweep_previous_unit)
            messagebox.showerror("Frequency conversion", str(exc))
            return
        self.sweep_start_var.set(start)
        self.sweep_end_var.set(end)
        self.sweep_previous_unit = selected
        self.frequency_wheel_remainders.clear()

    def change_sweep_time_unit(self, _event=None) -> None:
        selected = self.sweep_time_unit_var.get()
        try:
            microseconds = scaled_integer(self.sweep_interval_var.get(), TIME_UNITS[self.sweep_previous_time_unit], "Step time")
            value = format_scaled(microseconds, TIME_UNITS[selected])
        except (ValueError, KeyError) as exc:
            self.sweep_time_unit_var.set(self.sweep_previous_time_unit)
            messagebox.showerror("Time conversion", str(exc))
            return
        self.sweep_interval_var.set(value)
        self.sweep_previous_time_unit = selected

    def start_sweep(self) -> None:
        if self.sweep_state is not None or self.profile_reset_pending:
            return
        if not self.serial_port or not self.serial_port.is_open or not self.configured_count:
            messagebox.showerror("Frequency sweep", "Connect and configure DDS channels first.")
            return
        if not self.local_sweep_supported:
            messagebox.showerror("Frequency sweep", "Upload Ext10MHz firmware with RAW_V1 sweep support.")
            return
        try:
            channel = int(self.sweep_channel_var.get())
            start, end, interval, steps = self._read_sweep_parameters()
            if not 1 <= channel <= self.configured_count:
                raise ValueError("Choose an enabled DDS channel.")
            k, b = self._calibration_coefficients(channel - 1)
            program_start, program_end = corrected_sweep_endpoints(
                start, end, k, b, MAX_PROGRAMMED_FREQUENCY)
        except (ValueError, OSError, UnicodeError) as exc:
            messagebox.showerror("Frequency sweep", str(exc))
            return
        self.sweep_state = SweepState(channel, start, end, interval, steps,
            program_start_hz=program_start,program_end_hz=program_end)
        self.sweep_progress_var.set(0)
        actual_duration = steps * interval / 1000000
        self.sweep_status_var.set(f"Starting DDS {channel}: {actual_duration:g} s, {interval / 1000:g} ms/step...")
        self._set_controls_enabled(True)
        # One parameter command; no GUI timer sends F/APPLY commands per point.
        # Firmware receives programmed endpoints only and has no correction model.
        command = f"SWEEP START {channel} {program_start} {program_end} {interval} {steps}"
        if not self.send(command):
            self._finish_local_sweep("Start command failed")
            return
        self._cancel_sweep_timeout()
        self.sweep_after_id = self.root.after(3000, self._local_sweep_timeout)

    def _cancel_sweep_timeout(self) -> None:
        if self.sweep_after_id is not None:
            self.root.after_cancel(self.sweep_after_id)
            self.sweep_after_id = None

    def _local_sweep_timeout(self) -> None:
        self.sweep_after_id = None
        if self.sweep_state is not None:
            self.stop_sweep("No acknowledgement; disconnecting")
            self.disconnect()
            self.sweep_status_var.set("No sweep acknowledgement. Reconnect to verify the device state.")

    def _display_sweep_frequency(self, channel: int, frequency: int) -> None:
        row = self.channel_rows[channel - 1]
        unit = row.frequency_unit.get()
        row.frequency.set(format_scaled(frequency, FREQUENCY_UNITS[unit]))

    def _handle_sweep_reply(self, line: str) -> bool:
        if line.startswith("OK SWEEP START "):
            if self.sweep_state is not None:
                fields = dict(token.split("=", 1) for token in line.split() if "=" in token)
                try:
                    run_id = int(fields["RUN"])
                    if run_id <= 0:
                        raise ValueError("invalid run identifier")
                except (KeyError, ValueError):
                    return True  # The pending command timeout handles invalid acknowledgements.
                self.sweep_state.run_id = run_id
                if not self.sweep_state.stopping:
                    self._cancel_sweep_timeout()
                    self.sweep_status_var.set("Sweep running on Arduino; waiting for progress...")
            return True
        if line == "OK SWEEP STOP":
            return True  # Wait for the accompanying final frequency/status report.
        if not line.startswith("DATA SWEEP "):
            return False
        try:
            fields = dict(token.split("=", 1) for token in line.split() if "=" in token)
            result = fields["STATE"]
            run_id = int(fields["RUN"])
            channel = int(fields["CH"])
            index, steps = int(fields["INDEX"]), int(fields["STEPS"])
            interval = int(fields["STEP_US"])
            frequency = int(fields["F"])
            if not 1 <= channel <= CHANNEL_COUNT or not 0 <= frequency <= MAX_PROGRAMMED_FREQUENCY:
                raise ValueError("invalid frequency/channel")
            if result == "IDLE":
                if self.sweep_state is not None and self.sweep_state.stopping:
                    self._finish_local_sweep("Device idle")
                return True
            if steps <= 0 or not 0 <= index <= steps or not 50 <= interval <= 1000000:
                raise ValueError("invalid sweep progress")
            program_start, program_end = int(fields["START_HZ"]), int(fields["END_HZ"])
            if (run_id <= 0 or not 0 <= program_start <= MAX_PROGRAMMED_FREQUENCY
                    or not 0 <= program_end <= MAX_PROGRAMMED_FREQUENCY
                    or program_start == program_end):
                raise ValueError("invalid programmed endpoints")
            direction = 1 if program_end > program_start else -1
            expected = program_start + direction * (abs(program_end-program_start) * index // steps)
            if frequency != expected:
                raise ValueError("frequency does not match the programmed sweep")
            if self.sweep_state is None:
                if result != "RUNNING" or not self.local_sweep_supported:
                    return True
                # An autonomous sweep can still be running when a GUI reconnects.
                self.sweep_state = SweepState(
                    channel, program_start, program_end, interval, steps, run_id,
                    program_start_hz=program_start,program_end_hz=program_end,requested_known=False,
                )
                self.sweep_channel_var.set(str(channel))
                self._update_sweep_summary()
                self._set_controls_enabled(bool(self.configured_count))
            sweep = self.sweep_state
            if (sweep.run_id != run_id or sweep.channel != channel or sweep.steps != steps
                    or sweep.interval_us != interval
                    or (sweep.program_start_hz is not None and sweep.program_start_hz != program_start)
                    or (sweep.program_end_hz is not None and sweep.program_end_hz != program_end)):
                return True  # Ignore delayed reports from another run.
            if result not in ("RUNNING", "DONE", "STOPPED", "OVERRUN"):
                raise ValueError("unknown sweep state")
        except (KeyError, ValueError):
            self._append_log(f"# Invalid sweep report: {line}")
            return True
        if sweep.requested_known:
            direction = 1 if sweep.end_hz > sweep.start_hz else -1
            requested = sweep.start_hz + direction * (abs(sweep.end_hz-sweep.start_hz) * index // steps)
            self._display_sweep_frequency(channel, requested)
            display = f"requested grid {requested} Hz; programmed {frequency} Hz"
        else:
            display = f"programmed {frequency} Hz; requested endpoints unknown"
        self.sweep_progress_var.set(index / steps * 100)
        if result == "RUNNING":
            if not sweep.stopping:
                self.sweep_status_var.set(
                    f"DDS {channel}: {display} | {index}/{steps} steps, {interval / 1000:g} ms/step"
                )
        else:
            if result == "DONE":
                self.sweep_progress_var.set(100)
            message = {"DONE": "Completed", "STOPPED": "Stopped", "OVERRUN": "Timing overrun: increase step interval"}[result]
            self._finish_local_sweep(f"DDS {channel}: {message}; {display}")
            if result == "OVERRUN":
                messagebox.showerror("Sweep stopped", message)
        return True

    def _finish_local_sweep(self, message: str) -> None:
        self._cancel_sweep_timeout()
        self.sweep_state = None
        self._update_sweep_summary()
        self.sweep_status_var.set(message)
        self._append_log(f"# {message}")
        self._set_controls_enabled(bool(self.configured_count))

    def stop_sweep(self, reason: str = "Stopped") -> None:
        sweep = self.sweep_state
        if sweep is None:
            return
        if not sweep.stopping:
            try:
                self._write_line("SWEEP STOP")
            except serial.SerialException as exc:
                self._finish_local_sweep(f"Stop command failed: {exc}")
                return
            sweep.stopping = True
            self._set_controls_enabled(bool(self.configured_count))
        self._cancel_sweep_timeout()
        if reason != "Stopped":
            # Lifecycle operations send STOP before RESET/CONFIG/shutter closure.
            self._finish_local_sweep(reason)
        else:
            self.sweep_status_var.set("Stopping on Arduino; waiting for final frequency...")
            self.sweep_after_id = self.root.after(3000, self._local_sweep_timeout)


    def _create_channel_row(self, index: int) -> None:
        row = index + 1
        frequency = tk.StringVar(value=format_scaled(INITIAL_FREQUENCY, FREQUENCY_UNITS["MHz"]))
        amplitude = tk.StringVar(value="0")
        phase = tk.StringVar(value="0")
        shutter = tk.BooleanVar(value=False)
        widgets: list[tk.Widget] = []

        label = ttk.Label(self.table, text=str(row), anchor="center")
        label.grid(row=row, column=0, padx=4, pady=2, sticky="ew")
        widgets.append(label)
        frequency_frame = ttk.Frame(self.table)
        frequency_frame.grid(row=row, column=1, padx=4, pady=2, sticky="ew")
        frequency_frame.columnconfigure(0, weight=1)
        # Native spinbox arrows repeat while held; values do not wrap at limits.
        frequency_entry = ttk.Spinbox(
            frequency_frame, textvariable=frequency, justify=tk.RIGHT,
            from_=0, to=MAX_FREQUENCY / 1000000, increment=1, format="%.6f",
            command=lambda ch=index: self._arrow_changed(ch),
        )
        frequency_entry.grid(row=0, column=0, sticky="ew")
        frequency_entry.bind("<Return>", lambda _event, ch=index: self.stage_channel(ch))
        unit = tk.StringVar(value="MHz")
        self._bind_frequency_steps(frequency_entry,frequency,unit,
            lambda ch=index: self._arrow_changed(ch))
        unit_selector = self._unit_combo(frequency_frame, unit, FREQUENCY_UNITS, width=5)
        unit_selector.grid(row=0, column=1, padx=(4, 0))
        unit_selector.bind("<<ComboboxSelected>>", lambda _event, ch=index: self.change_frequency_unit(ch))
        widgets.extend((frequency_entry, unit_selector))
        # Amplitude has its own unit selector: raw ASF or percent of full scale.
        amplitude_frame = ttk.Frame(self.table)
        amplitude_frame.grid(row=row, column=2, padx=4, pady=2, sticky="ew")
        amplitude_frame.columnconfigure(0, weight=1)
        amplitude_unit = tk.StringVar(value="ASF")
        amplitude_entry = ttk.Spinbox(
            amplitude_frame, textvariable=amplitude, justify=tk.RIGHT,
            **amplitude_spin_options("ASF"),
            command=lambda ch=index: self._arrow_changed(ch),
        )
        amplitude_entry.grid(row=0, column=0, sticky="ew")
        amplitude_entry.bind("<Return>", lambda _event, ch=index: self.stage_channel(ch))
        amplitude_unit_selector = self._unit_combo(
            amplitude_frame, amplitude_unit, AMPLITUDE_UNITS, width=5,
        )
        amplitude_unit_selector.grid(row=0, column=1, padx=(4, 0))
        amplitude_unit_selector.bind(
            "<<ComboboxSelected>>", lambda _event, ch=index: self.change_amplitude_unit(ch)
        )
        widgets.extend((amplitude_entry, amplitude_unit_selector))
        phase_entry = ttk.Spinbox(
            self.table, textvariable=phase, justify=tk.RIGHT,
            from_=0, to=359.999999, increment=1, format="%.6f",
            command=lambda ch=index: self._arrow_changed(ch),
        )
        phase_entry.grid(row=row, column=3, padx=4, pady=2, sticky="ew")
        phase_entry.bind("<Return>", lambda _event, ch=index: self.stage_channel(ch))
        widgets.append(phase_entry)
        shutter_button = ttk.Checkbutton(
            self.table,
            text="Open",
            variable=shutter,
            command=lambda ch=index: self.set_shutter(ch),
        )
        shutter_button.grid(row=row, column=4, padx=4, pady=2)
        widgets.append(shutter_button)
        set_button = ttk.Button(
            self.table, text="Set", command=lambda ch=index: self.stage_channel(ch)
        )
        set_button.grid(row=row, column=5, padx=4, pady=2)
        widgets.append(set_button)
        self.channel_rows.append(
            ChannelWidgets(
                frequency, amplitude, phase, shutter, widgets, unit,
                frequency_entry, amplitude_unit, amplitude_entry,
            )
        )

    def _arrow_changed(self, index: int) -> None:
        """Each arrow/repeat updates hardware only when Auto apply is checked."""
        if self.auto_apply_var.get():
            self.stage_channel(index)

    def change_frequency_unit(self, index: int) -> None:
        """Convert the editable value only; Set/APPLY controls hardware updates."""
        row = self.channel_rows[index]
        selected = row.frequency_unit.get()
        try:
            value = convert_frequency(row.frequency.get(), row.previous_unit, selected)
        except ValueError as exc:
            row.frequency_unit.set(row.previous_unit)
            messagebox.showerror("Frequency conversion", str(exc))
            return
        row.frequency.set(value)
        row.previous_unit = selected
        row.frequency_spin.configure(
            to=MAX_FREQUENCY / FREQUENCY_UNITS[selected],
            increment=1,
            format={"Hz": "%.0f", "kHz": "%.3f", "MHz": "%.6f"}[selected],
        )
        self.frequency_wheel_remainders.clear()

    def change_amplitude_unit(self, index: int) -> None:
        """Convert the editable value only; Set/APPLY controls hardware updates."""
        row = self.channel_rows[index]
        selected = row.amplitude_unit.get()
        try:
            value = convert_amplitude(
                row.amplitude.get(), row.previous_amplitude_unit, selected
            )
            options = amplitude_spin_options(selected)
        except ValueError as exc:
            row.amplitude_unit.set(row.previous_amplitude_unit)
            messagebox.showerror("Amplitude conversion", str(exc))
            return
        row.amplitude.set(value)
        row.previous_amplitude_unit = selected
        row.amplitude_spin.configure(**options)

    def _settings_snapshot(self) -> dict:
        """Capture initialization inputs before asynchronous upload/configuration."""
        return {
            "version": 1,
            "cli_path": self.cli_var.get(),
            "firmware_path": self.ino_var.get(),
            "port": self.port_var.get(),
            "dds_count": int(self.count_var.get()),
            "clock_modes": [v.get() for v in self.clock_vars],
        }

    def _load_settings(self) -> None:
        """Invalid or missing saved settings leave the built-in defaults intact."""
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != 1:
                raise ValueError("Unsupported settings format")
            for key, variable in (("cli_path", self.cli_var), ("firmware_path", self.ino_var),
                                  ("port", self.port_var)):
                value = data.get(key)
                if isinstance(value, str) and value.strip():
                    if key == "firmware_path":
                        saved_path = Path(value)
                        if (saved_path.name.lower() == "ad9910_due_multi.ino"
                                or any(part.lower() in ("ad9910_gui", "ad9910_gui_mixedclock")
                                       for part in saved_path.parts)):
                            # Migrate old folder paths and protocol-2 settings
                            # to the matching firmware bundled with Main.
                            continue
                    variable.set(value)
            count = data.get("dds_count")
            if type(count) is int and 1 <= count <= CHANNEL_COUNT:
                self.count_var.set(count)
            modes = data.get("clock_modes")
            if modes is not None:
                if (not isinstance(modes, list) or not 1 <= len(modes) <= CHANNEL_COUNT
                        or any(mode not in ("INTERNAL", "EXTERNAL") for mode in modes)):
                    raise ValueError("Saved clock_modes must contain INTERNAL or EXTERNAL selections.")
                for variable, mode in zip(self.clock_vars, modes):
                    variable.set(mode)
            # Clock choices are restored; output values and units are session-only.
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError) as exc:
            self._append_log(f"# Could not load initialization settings: {exc}")

    def _save_settings(self) -> None:
        """Only a successful CONFIG acknowledgement commits the last attempt."""
        if self.pending_settings is None:
            return
        try:
            # Replace atomically so interrupted writes cannot corrupt the previous config.
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.settings_path.parent,
                prefix=".initialization-", suffix=".tmp", delete=False,
            ) as handle:
                temp_path = Path(handle.name)
                json.dump(self.pending_settings, handle, indent=2)
                handle.write("\n")
            temp_path.replace(self.settings_path)
            self._append_log(f"# Saved settings: {self.settings_path}")
        except OSError as exc:
            self._append_log(f"# Settings could not be saved: {exc}")
        finally:
            self.pending_settings = None

    def refresh_ports(self) -> None:
        ports = [port.device for port in list_ports.comports()]
        current = self.port_var.get()
        self.port_combo["values"] = ports
        if current:
            self.port_var.set(current)
        elif ports:
            self.port_var.set(ports[0])
        else:
            self.port_var.set("")
        if hasattr(self, "init_port_combo") and self.init_port_combo.winfo_exists():
            self.init_port_combo["values"] = ports

    def _update_firmware_clock_note(self, *_args: str) -> None:
        filename = Path(self.ino_var.get().strip()).name.lower()
        if filename == "ad9910_due_mixed_ext10mhz.ino":
            note = "Primary firmware: INTERNAL 40 MHz + PLL x25; EXTERNAL 10 MHz + PLL x100. Clock choices are restored from config."
        elif filename == "ad9910_due_mixed.ino":
            note = "Selected firmware: original - EXTERNAL requires 1 GHz; PLL disabled."
        elif filename:
            note = "Other firmware selected: check its EXTERNAL reference clock requirements."
        else:
            note = "Select a firmware file to see its EXTERNAL reference clock requirements."
        self.firmware_clock_note_var.set(note)

    def show_initialization_dialog(self) -> None:
        self.stop_sweep()
        if self.initializer and self.initializer.winfo_exists():
            self.initializer.lift()
            self.initializer.focus_force()
            return

        dialog = tk.Toplevel(self.root)
        self.initializer = dialog
        dialog.title("Initialize AD9910 system")
        dialog.resizable(True, False)
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.protocol("WM_DELETE_WINDOW", self._close_initializer)

        frame = ttk.Frame(dialog, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)
        frame.columnconfigure(1, weight=1)

        ttk.Label(frame, text="Arduino CLI:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(frame, textvariable=self.cli_var, width=65).grid(
            row=0, column=1, sticky="ew", padx=6, pady=4
        )
        ttk.Button(frame, text="Browse...", command=self._browse_cli).grid(row=0, column=2, pady=4)

        ttk.Label(frame, text="Firmware (.ino):").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(frame, textvariable=self.ino_var).grid(
            row=1, column=1, sticky="ew", padx=6, pady=4
        )
        ttk.Button(frame, text="Browse...", command=self._browse_ino).grid(row=1, column=2, pady=4)

        ttk.Label(frame, text="Programming Port:").grid(row=2, column=0, sticky="w", pady=4)
        self.init_port_combo = ttk.Combobox(frame, textvariable=self.port_var, width=25)
        self.init_port_combo.grid(row=2, column=1, sticky="w", padx=6, pady=4)
        ttk.Button(frame, text="Refresh", command=self.refresh_ports).grid(row=2, column=2, pady=4)

        ttk.Label(frame, text="Enabled DDS:").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Spinbox(frame, from_=1, to=20, textvariable=self.count_var, width=8).grid(
            row=3, column=1, sticky="w", padx=6, pady=4
        )

        # Two columns keep the full 20-channel clock map visible.
        clocks = ttk.LabelFrame(frame, text="Per-DDS clock (only DDS 1..N are used)", padding=6)
        clocks.grid(row=4, column=0, columnspan=3, sticky="ew", pady=6)
        clock_buttons = ttk.Frame(clocks)
        clock_buttons.grid(row=10, column=0, columnspan=4, sticky="w", padx=8, pady=(8, 0))
        ttk.Button(
            clock_buttons, text="All INTERNAL", command=lambda: self._set_all_clocks("INTERNAL")
        ).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(
            clock_buttons, text="All EXTERNAL", command=lambda: self._set_all_clocks("EXTERNAL")
        ).pack(side=tk.LEFT)
        for index, variable in enumerate(self.clock_vars):
            column = (index // 10) * 2
            ttk.Label(clocks, text=f"DDS {index + 1}").grid(row=index % 10, column=column, padx=8)
            ttk.Combobox(
                clocks, textvariable=variable, values=("INTERNAL", "EXTERNAL"),
                state="readonly", width=16,
            ).grid(row=index % 10, column=column + 1, padx=8, pady=1)

        clock_help = ttk.Frame(frame)
        clock_help.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(10, 4))
        ttk.Label(
            clock_help, textvariable=self.firmware_clock_note_var,
            foreground="#205080", wraplength=650, justify=tk.LEFT,
        ).pack(anchor="w", pady=(0, 6))
        ttk.Label(
            clock_help,
            text=(
                "Target: Arduino Due (Programming Port)\n"
                "INTERNAL: module 40 MHz reference + PLL x25.\n"
                "Optional EXTERNAL: 10 MHz reference + PLL x100 (Ext10MHz firmware).\n"
                "Legacy AD9910_Due_Mixed.ino: EXTERNAL requires direct 1 GHz.\n"
                "SYSCLK is 1 GHz. Match each module's physical clock setup.\n"
                "Saved clock choices are restored. Frequency correction: INTERNAL only; EXTERNAL bypasses it.\n"
                "GUI limit: 499 MHz. Serial/programmed limit: 499,999,999 Hz.\n"
                "Arduino-timed sweep: updated Ext10MHz firmware, minimum step time 0.05 ms.\n"
                "Initialization: F=100 MHz, A=0, P=0; enabled Internal Shutters open."
            ),
            wraplength=650, justify=tk.LEFT,
        ).pack(anchor="w")
        ttk.Label(frame, textvariable=self.init_status_var, foreground="#205080").grid(
            row=6, column=0, columnspan=3, sticky="w", pady=4
        )

        buttons = ttk.Frame(frame)
        buttons.grid(row=7, column=0, columnspan=3, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="Cancel", command=self._close_initializer).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        self.initialize_button = ttk.Button(
            buttons, text="Compile, upload & initialize", command=self.start_initialization
        )
        self.initialize_button.pack(side=tk.RIGHT)
        self.refresh_ports()

    def _set_all_clocks(self, mode: str) -> None:
        """Change all selections; hardware is configured only on submission."""
        for variable in self.clock_vars:
            variable.set(mode)

    def _close_initializer(self) -> None:
        if self.pending_initialization:
            messagebox.showinfo("Initialization", "Wait for initialization to finish.")
            return
        if self.initializer and self.initializer.winfo_exists():
            self.initializer.grab_release()
            self.initializer.destroy()
        self.initializer = None

    def _browse_cli(self) -> None:
        path = filedialog.askopenfilename(
            parent=self.initializer,
            title="Select arduino-cli executable",
            filetypes=(("Executable", "*.exe"), ("All files", "*.*")),
        )
        if path:
            self.cli_var.set(path)

    def _browse_ino(self) -> None:
        path = filedialog.askopenfilename(
            parent=self.initializer,
            title="Select Arduino firmware",
            filetypes=(("Arduino sketch", "*.ino"), ("All files", "*.*")),
        )
        if path:
            self.ino_var.set(path)

    def start_initialization(self) -> None:
        cli_text = self.cli_var.get().strip()
        cli_path = shutil.which(cli_text) or cli_text
        ino_path = Path(self.ino_var.get().strip()).expanduser()
        port = self.port_var.get().strip()
        try:
            count = int(self.count_var.get())
        except (ValueError, tk.TclError):
            count = 0

        if not cli_text or (not shutil.which(cli_text) and not Path(cli_text).is_file()):
            messagebox.showerror("Arduino CLI", "Select a valid arduino-cli executable.")
            return
        if not ino_path.is_file() or ino_path.suffix.lower() != ".ino":
            messagebox.showerror("Firmware", "Select a valid .ino file.")
            return
        if ino_path.parent.name != ino_path.stem:
            messagebox.showerror(
                "Firmware",
                "Arduino requires the .ino filename to match its containing folder name.",
            )
            return
        if not port:
            messagebox.showerror("Programming Port", "Select the Arduino Due Programming Port.")
            return
        if not 1 <= count <= CHANNEL_COUNT:
            messagebox.showerror("DDS count", "Enabled DDS count must be 1..20.")
            return
        if any(v.get() not in ("INTERNAL", "EXTERNAL") for v in self.clock_vars[:count]):
            messagebox.showerror("Clock mode", "Select INTERNAL or EXTERNAL clock mode.")
            return

        if self.serial_port and self.serial_port.is_open:
            self.disconnect()
        self.requested_map = self._clock_map(count)
        self.pending_settings = self._settings_snapshot()
        self.pending_initialization = True
        self.config_sent = False
        self.init_status_var.set("Compiling firmware...")
        self.initialize_button.configure(state=tk.DISABLED)
        worker = threading.Thread(
            target=self._compile_and_upload,
            args=(str(cli_path), ino_path, port, count),
            daemon=True,
        )
        worker.start()

    def _run_cli_command(self, command: list[str]) -> None:
        self.rx_queue.put("# CLI " + " ".join(command))
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert process.stdout is not None
        for line in process.stdout:
            self.rx_queue.put("# CLI " + line.rstrip())
        return_code = process.wait()
        if return_code != 0:
            raise RuntimeError(f"arduino-cli exited with status {return_code}")

    def _compile_and_upload(self, cli: str, ino_path: Path, port: str, count: int) -> None:
        sketch_dir = str(ino_path.parent)
        try:
            with tempfile.TemporaryDirectory(prefix="ad9910_build_") as build_dir:
                self._run_cli_command(
                    [
                        cli, "compile", "--fqbn", PROGRAMMING_PORT_FQBN,
                        "--output-dir", build_dir, sketch_dir,
                    ]
                )
                self.root.after(0, lambda: self.init_status_var.set("Uploading firmware..."))
                self._run_cli_command(
                    [
                        cli, "upload", "--port", port, "--fqbn",
                        PROGRAMMING_PORT_FQBN, "--input-dir", build_dir, sketch_dir,
                    ]
                )
        except (OSError, RuntimeError) as exc:
            self.root.after(0, lambda error=str(exc): self._initialization_failed(error))
            return
        self.root.after(0, lambda: self._after_upload(port, count))

    def _initialization_failed(self, error: str) -> None:
        self.pending_initialization = False
        self.init_status_var.set("Initialization failed; see the serial/CLI log.")
        if self.initializer and self.initializer.winfo_exists():
            self.initialize_button.configure(state=tk.NORMAL)
        messagebox.showerror(
            "Compile/upload failed",
            error + "\n\nConfirm Arduino CLI and the arduino:sam core are installed.",
        )

    def _after_upload(self, port: str, count: int) -> None:
        self.port_var.set(port)
        self.count_var.set(count)
        self.init_status_var.set("Upload complete; waiting for firmware READY...")
        # Allow Windows time to re-enumerate the Programming Port after reset.
        self.connect_attempts = 0
        self.root.after(1000, self.connect)

    def toggle_connection(self) -> None:
        if self.serial_port and self.serial_port.is_open:
            self.disconnect()
        else:
            self.connect()

    def connect(self) -> None:
        port = self.port_var.get().strip()
        if not port:
            messagebox.showerror("Connection", "Select the Arduino Due Programming Port.")
            return
        try:
            connection = serial.Serial(port, BAUD_RATE, timeout=0.2, write_timeout=1)
        except serial.SerialException as exc:
            if self.pending_initialization:
                self.connect_attempts += 1
                if self.connect_attempts < 6:
                    self.init_status_var.set(
                        f"Waiting for Programming Port ({self.connect_attempts}/5)..."
                    )
                    self.root.after(1000, self.connect)
                    return
                self._initialization_failed(str(exc))
                return
            messagebox.showerror("Connection failed", str(exc))
            return
        self.serial_port = connection
        self.local_sweep_supported = False
        self.connect_attempts = 0
        self.ready_seen = False
        self.configured_count = 0
        self.config_sent = False
        self.reader_stop.clear()
        self.reader_thread = threading.Thread(target=self._reader_loop, daemon=True)
        self.reader_thread.start()
        self.connection_var.set(f"Connected: {port}; waiting for READY")
        self.connect_button.configure(text="Disconnect")
        self._set_controls_enabled(False)
        self._append_log(f"# Connected to {port} at {BAUD_RATE}")
        # Programming Port normally resets the Due. HELLO is a fallback if READY
        # was emitted before the host opened the port.
        self.root.after(1800, self._request_handshake)

    def _request_handshake(self) -> None:
        if self.serial_port and self.serial_port.is_open and not self.ready_seen:
            self.send("HELLO")

    def disconnect(self) -> None:
        self.stop_sweep("Disconnected")
        # Best effort safety action before closing the transport.
        if self.serial_port and self.serial_port.is_open:
            for number in range(1, max(self.configured_count, self.shutter_channel_count) + 1):
                try:
                    self._write_line(f"SHUTTER {number} 0", log=False)
                except serial.SerialException:
                    break
        self.reader_stop.set()
        connection = self.serial_port
        self.serial_port = None
        if connection:
            try:
                connection.close()
            except serial.SerialException:
                pass
        self.configured_count = 0
        self.shutter_channel_count = 0
        self.profile_reset_pending = False
        self.ready_seen = False
        self.local_sweep_supported = False
        self.connection_var.set("Disconnected")
        self.connect_button.configure(text="Connect")
        self._set_controls_enabled(False)
        self._append_log("# Disconnected")

    def _reader_loop(self) -> None:
        connection = self.serial_port
        if connection is None:
            return
        try:
            while not self.reader_stop.is_set() and connection.is_open:
                raw = connection.readline()
                if raw:
                    self.rx_queue.put(raw.decode("utf-8", errors="replace").strip())
        except serial.SerialException as exc:
            self.rx_queue.put(f"# SERIAL_ERROR {exc}")

    def _drain_rx_queue(self) -> None:
        try:
            while True:
                line = self.rx_queue.get_nowait()
                self._handle_received_line(line)
        except queue.Empty:
            pass
        self.root.after(50, self._drain_rx_queue)

    def _handle_received_line(self, line: str) -> None:
        if not line:
            return
        if self._handle_sweep_reply(line):
            return
        self._append_log(f"< {line}")
        if line.startswith("# SERIAL_ERROR"):
            was_initializing = self.pending_initialization
            self.disconnect()
            if was_initializing:
                self._initialization_failed(line)
            else:
                messagebox.showerror("Serial connection", line)
            return
        if line.startswith("READY") or line.startswith("OK HELLO"):
            if line.startswith("READY"):
                self.stop_sweep("Stopped: firmware restarted")
                self.configured_count = 0
                self.ready_seen = False
                self.active_map = ""
                self.shutter_channel_count = 0
                self.profile_reset_pending = False
                self.config_sent = False
                self._set_controls_enabled(False)
            # Reject the older global-clock firmware before configuring hardware.
            if "AD9910_DUE_MIXED" not in line or "PROTOCOL=3" not in line:
                if self.pending_initialization:
                    self._initialization_failed("Select the mixed-clock PROTOCOL=3 firmware.")
                return
            fields = dict(token.split("=", 1) for token in line.split() if "=" in token)
            self.local_sweep_supported = (fields.get("SWEEP") == "LOCAL"
                and fields.get("SWEEP_FORMAT") == "RAW_V1")
            try:
                self.local_sweep_min_us = max(50, int(fields.get("MIN_STEP_US", "50")))
            except ValueError:
                self.local_sweep_supported = False
            self._update_sweep_summary()
            if self.sweep_state is None:
                self.sweep_status_var.set("Arduino-timed sweep ready." if self.local_sweep_supported
                                          else "Local sweep requires Ext10MHz RAW_V1 firmware.")
            if not self.ready_seen:
                self.ready_seen = True
                self.connection_var.set("Connected; configure DDS count")
                self.configure_button.configure(state=tk.NORMAL)
                self.count_spin.configure(state=tk.NORMAL)
                self.send("HELLO") if line.startswith("READY") else None
            self._set_controls_enabled(bool(self.configured_count))
            if self.pending_initialization and not self.config_sent:
                self.init_status_var.set("Firmware ready; configuring DDS channels...")
                self._send_configuration()
        elif line.startswith("OK CONFIG"):
            self.stop_sweep("Stopped: DDS configuration changed")
            fields = dict(token.split("=", 1) for token in line.split() if "=" in token)
            try:
                count = int(fields.get("ACTIVE", "0"))
            except ValueError:
                count = 0
            if (not self.requested_map or fields.get("CLOCKS") != self.requested_map
                    or count != len(self.requested_map) or not 1 <= count <= CHANNEL_COUNT):
                self._configuration_failed("Firmware did not confirm the requested clock map/count.")
                return
            self.active_map = fields["CLOCKS"]
            self.configured_count = count
            self.shutter_channel_count = count
            self.config_sent = False
            self._save_settings()
            self._reset_gui_values()
            self._set_controls_enabled(True)
            self.connection_var.set(
                f"Ready: DDS 1-{self.configured_count}; clocks={self.active_map}; correction: I only"
            )
            if self.pending_initialization:
                self.pending_initialization = False
                self.config_sent = False
                self.init_status_var.set("Initialization complete.")
                self._close_initializer()
        elif line.startswith("OK RESET"):
            self.profile_reset_pending = False
            if self.sweep_state is not None:
                self._finish_local_sweep("Stopped: DDS reset")
            self._reset_gui_values()
            self._set_controls_enabled(bool(self.configured_count))
        elif line.startswith("ERR"):
            self.stop_sweep(f"Stopped: {line}")
            if self.config_sent or self.profile_reset_pending:
                self._configuration_failed(line)
                return
            self.connection_var.set(line)
            if self.pending_initialization:
                self.pending_initialization = False
                self.config_sent = False
                self.init_status_var.set("Firmware configuration failed; see log.")
                if self.initializer and self.initializer.winfo_exists():
                    self.initialize_button.configure(state=tk.NORMAL)

    def _write_line(self, command: str, *, log: bool = True) -> None:
        connection = self.serial_port
        if connection is None or not connection.is_open:
            raise serial.SerialException("Serial port is not connected")
        with self.serial_lock:
            connection.write((command + "\n").encode("ascii"))
            connection.flush()
        if log:
            self._append_log(f"> {command}")

    def send(self, command: str) -> bool:
        try:
            self._write_line(command)
            return True
        except serial.SerialException as exc:
            messagebox.showerror("Serial write failed", str(exc))
            return False

    def _config_timeout(self, attempt: int | None = None) -> None:
        if self.config_sent and (attempt is None or attempt == self.config_attempt_id):
            self._configuration_failed("No CONFIG acknowledgement within 5 seconds. Retry Configure.")

    def _configuration_failed(self, message: str) -> None:
        self.profile_reset_pending = False
        self.config_sent = False
        self.pending_settings = None
        self.pending_initialization = False
        self.configured_count = 0
        self.active_map = ""
        self.connection_var.set(message)
        self.init_status_var.set(message)
        self._append_log(f"# {message}")
        self._set_controls_enabled(False)
        if self.initializer and self.initializer.winfo_exists():
            self.initialize_button.configure(state=tk.NORMAL)

    def _clock_map(self, count: int) -> str:
        """Encode user-visible choices into one atomic CONFIG command."""
        return "".join("I" if v.get() == "INTERNAL" else "E" for v in self.clock_vars[:count])

    def configure_channels(self) -> None:
        if self.config_sent or self.profile_reset_pending:
            return
        self.stop_sweep("Stopped for configuration")
        try:
            count = int(self.count_var.get())
        except (ValueError, tk.TclError):
            messagebox.showerror("Configuration", "Enabled DDS count must be 1..20.")
            return
        if not 1 <= count <= CHANNEL_COUNT:
            messagebox.showerror("Configuration", "Enabled DDS count must be 1..20.")
            return
        # CONFIG closes all shutters, resets every DDS, initializes the selected
        # prefix to F=100 MHz/A=0/P=0, then opens their Internal Shutters.
        self.requested_map = self._clock_map(count)
        self.pending_settings = self._settings_snapshot()
        self._send_configuration()

    def _send_configuration(self) -> None:
        # A failed write can leave the previous hardware configuration active.
        # Retain shutdown targets while blocking frequency edits until ACK.
        self.shutter_channel_count = max(self.shutter_channel_count,
                                         self.configured_count, len(self.requested_map))
        self.configured_count = 0
        self.active_map = ""
        self._set_controls_enabled(False)
        self.config_attempt_id += 1
        self.config_sent = self.send(f"CONFIG {len(self.requested_map)} {self.requested_map}")
        if self.config_sent:
            attempt = self.config_attempt_id
            self.root.after(5000, lambda: self._config_timeout(attempt))
        else:
            self._configuration_failed("CONFIG write failed; retry or close shutters.")

    def _calibration_coefficients(self, index: int) -> tuple[float, float]:
        if not 0 <= index < self.configured_count or len(self.active_map) != self.configured_count:
            raise ValueError("Wait for successful clock configuration before setting frequency.")
        mode = self.active_map[index]
        if mode == "E":
            return 0.0, 0.0
        if mode != "I":
            raise ValueError("Firmware clock mode is not confirmed.")
        return fit_channel(index + 1, CORRECTION_PATH)

    def _validated_values(self, index: int) -> tuple[int, int, float] | None:
        row = self.channel_rows[index]
        try:
            frequency = frequency_in_hz(row.frequency.get(), row.frequency_unit.get())
            amplitude = amplitude_in_asf(row.amplitude.get(), row.amplitude_unit.get())
        except ValueError as exc:
            messagebox.showerror("Invalid value", f"DDS {index + 1}: {exc}")
            return None
        try:
            phase = float(row.phase.get())
        except ValueError:
            messagebox.showerror("Invalid phase", f"DDS {index + 1}: enter a numeric value.")
            return None
        if not 0.0 <= phase < 360.0:
            messagebox.showerror("Invalid phase", f"DDS {index + 1}: use 0..359.999999 degrees.")
            return None
        try:
            # Editable selectors may differ from the last configured hardware.
            k, b = self._calibration_coefficients(index)
            if self.active_map[index] == "I":
                frequency = corrected_with_coefficients(frequency, k, b, MAX_PROGRAMMED_FREQUENCY)
        except (ValueError, OSError, UnicodeError) as exc:
            messagebox.showerror("Frequency correction failed", f"DDS {index + 1}: {exc}")
            return None
        return frequency, amplitude, phase

    def stage_channel(self, index: int, *, apply_if_enabled: bool = True) -> bool:
        if self.sweep_state is not None or self.profile_reset_pending:
            return False
        if index >= self.configured_count:
            return False
        values = self._validated_values(index)
        if values is None:
            return False
        frequency, amplitude, phase = values
        number = index + 1
        commands = (
            f"F {number} {frequency}",
            f"A {number} {amplitude}",
            f"P {number} {phase:.9g}",
        )
        if not all(self.send(command) for command in commands):
            return False
        if apply_if_enabled and self.auto_apply_var.get():
            return self.send("APPLY ALL")
        return True

    def stage_all(self, *, apply_if_enabled: bool = True) -> bool:
        for index in range(self.configured_count):
            if not self.stage_channel(index, apply_if_enabled=False):
                return False
        if apply_if_enabled and self.auto_apply_var.get():
            return self.send("APPLY ALL")
        return True

    def apply_all(self) -> None:
        # Synchronize every GUI field into the DDS buffers, then issue exactly
        # one common IO_UPDATE pulse.
        if self.stage_all(apply_if_enabled=False):
            self.send("APPLY ALL")

    def set_shutter(self, index: int) -> None:
        if index >= self.configured_count:
            self.channel_rows[index].shutter.set(False)
            return
        value = 1 if self.channel_rows[index].shutter.get() else 0
        if not self.send(f"SHUTTER {index + 1} {value}"):
            self.channel_rows[index].shutter.set(not bool(value))

    def close_all_shutters(self) -> None:
        self.stop_sweep()
        for index in range(max(self.configured_count, self.shutter_channel_count)):
            self.channel_rows[index].shutter.set(False)
            if not self.send(f"SHUTTER {index + 1} 0"):
                break

    def reset_firmware(self) -> None:
        if self.profile_reset_pending or self.config_sent:
            return
        self.shutter_channel_count = max(self.shutter_channel_count,self.configured_count)
        self.profile_reset_pending = True
        self.profile_reset_attempt += 1
        self.stop_sweep()
        self._set_controls_enabled(bool(self.configured_count))
        if not self.send("RESET"):
            self._configuration_failed("RESET write failed; configure again before editing profiles.")
        else:
            attempt = self.profile_reset_attempt
            self.root.after(5000,lambda: self._reset_timeout(attempt))

    def _reset_timeout(self, attempt: int) -> None:
        if self.profile_reset_pending and attempt == self.profile_reset_attempt:
            self._configuration_failed("No RESET acknowledgement; configure again before editing profiles.")

    def _reset_gui_values(self) -> None:
        self.frequency_wheel_remainders.clear()
        for index, row in enumerate(self.channel_rows):
            row.frequency.set(format_scaled(INITIAL_FREQUENCY, FREQUENCY_UNITS[row.frequency_unit.get()]))
            row.amplitude.set(format_amplitude(0, row.amplitude_unit.get()))
            row.phase.set("0")
            row.shutter.set(index < self.configured_count)

    def _set_controls_enabled(self, configured: bool) -> None:
        connected = bool(self.serial_port and self.serial_port.is_open)
        sweeping = self.sweep_state is not None
        editable = connected and configured and not sweeping and not self.profile_reset_pending
        config_state = tk.NORMAL if connected and self.ready_seen and not sweeping and not self.profile_reset_pending else tk.DISABLED
        self.configure_button.configure(state=config_state)
        self.count_spin.configure(state=config_state)
        common_state = tk.NORMAL if connected and configured and not self.profile_reset_pending else tk.DISABLED
        for button in (
            self.stage_all_button,
            self.apply_button,
            self.status_button,
            self.reset_button,
            self.close_all_button,
            self.auto_check,
        ):
            button.configure(state=tk.NORMAL if editable else tk.DISABLED)
        for button in (self.reset_button, self.close_all_button):
            button.configure(state=common_state)
        self.close_all_button.configure(state=tk.NORMAL if connected and
            max(self.configured_count, self.shutter_channel_count) else tk.DISABLED)
        self.sweep_channel_combo.configure(values=tuple(str(ch) for ch in range(1, self.configured_count + 1)))
        if not sweeping and self.sweep_channel_var.get() not in self.sweep_channel_combo["values"]:
            self.sweep_channel_var.set("1")
        for widget in self.sweep_input_widgets:
            sweep_editable = editable and self.local_sweep_supported
            widget.configure(state="readonly" if sweep_editable and isinstance(widget, ttk.Combobox)
                             else tk.NORMAL if sweep_editable else tk.DISABLED)
        self.sweep_start_button.configure(state=tk.NORMAL if editable and self.local_sweep_supported else tk.DISABLED)
        self.sweep_stop_button.configure(state=tk.NORMAL if connected and sweeping and not self.sweep_state.stopping else tk.DISABLED)
        for index, row in enumerate(self.channel_rows):
            for widget in row.widgets:
                can_edit = not sweeping or isinstance(widget, ttk.Checkbutton)
                state = tk.NORMAL if connected and configured and not self.profile_reset_pending and index < self.configured_count and can_edit else tk.DISABLED
                widget.configure(state="readonly" if isinstance(widget, ttk.Combobox)
                                 and state == tk.NORMAL else state)

    def _append_log(self, text: str) -> None:
        timestamp = time.strftime("%H:%M:%S")
        self.log.configure(state=tk.NORMAL)
        self.log.insert(tk.END, f"[{timestamp}] {text}\n")
        self.log.see(tk.END)
        self.log.configure(state=tk.DISABLED)

    def on_close(self) -> None:
        self.disconnect()
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    AD9910App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
