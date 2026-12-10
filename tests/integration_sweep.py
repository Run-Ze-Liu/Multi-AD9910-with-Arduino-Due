"""Run after compiling firmware_host.cpp: python tests/integration_sweep.py EXE."""
from pathlib import Path
import subprocess
import sys
import tempfile
import tkinter as tk
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import ad9910_gui as gui


class FirmwareTransport:
    is_open = True

    def __init__(self, executable):
        self.process = subprocess.Popen([executable, '--session'], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, text=True, creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self.commands = []
        self.read_packet()

    def read_packet(self):
        lines = []
        while True:
            line = self.process.stdout.readline()
            if not line:
                raise RuntimeError('Firmware simulator stopped')
            line = line.strip()
            if line == '__END__':
                return lines
            if line:
                lines.append(line)

    def exchange(self, command):
        self.process.stdin.write(command+'\n')
        self.process.stdin.flush()
        for line in self.read_packet():
            self.app.rx_queue.put(line)

    def write(self, data):
        command = data.decode('ascii').strip()
        self.commands.append(command)
        self.exchange(command)
        return len(data)

    def flush(self):
        pass


def run(executable):
    root = tk.Tk()
    root.withdraw()
    transport = None
    try:
        with tempfile.TemporaryDirectory(dir=ROOT, prefix='.test-') as folder, \
             patch.object(gui.list_ports,'comports',return_value=[]), \
             patch.object(gui.messagebox,'showerror',side_effect=AssertionError('Unexpected GUI error')):
            path = Path(folder) / 'calibration.txt'
            path.write_text('0,0,100000000\n1,-10,-10\n')
            gui.CORRECTION_PATH = path
            app = gui.AD9910App(root)
            app.settings_path = Path(folder) / 'settings.json'
            for timer in root.tk.call('after','info'):
                root.after_cancel(timer)
            transport = FirmwareTransport(executable)
            transport.app = app
            app.serial_port = transport

            def drain():
                while not app.rx_queue.empty():
                    app._handle_received_line(app.rx_queue.get_nowait())

            transport.exchange('HELLO')
            drain()
            app.count_var.set(2)
            app.clock_vars[0].set('INTERNAL')
            app.clock_vars[1].set('EXTERNAL')
            app.configure_channels()
            drain()
            assert app.active_map == 'IE'
            app.channel_rows[0].amplitude.set('4096')
            app.apply_all()
            drain()
            assert transport.commands[-7] == 'F 1 100000010'
            app.sweep_steps_var.set('3')
            transport.commands.clear()
            app.start_sweep()
            drain()
            assert app.sweep_state.run_id == 1
            assert transport.commands == ['SWEEP START 1 100000010 110000010 50 3']
            transport.exchange('@TICK 1')
            transport.exchange('SWEEP STATUS')
            drain()
            assert app.channel_rows[0].frequency.get() == '103.333333'
            transport.exchange('@TICK 2')
            drain()
            assert app.sweep_state is None
            assert app.channel_rows[0].frequency.get() == '110'
            assert len(transport.commands) == 1  # GUI sends no per-point updates.
            path.unlink()
            app.sweep_channel_var.set('2')
            app.start_sweep()
            drain()
            assert app.sweep_state.run_id == 2
            assert transport.commands[-1] == 'SWEEP START 2 100000000 110000000 50 3'
            transport.exchange('@TICK 1')
            app.stop_sweep()
            drain()
            assert app.sweep_state is None
            assert app.channel_rows[1].frequency.get() == '103.333333'
            path.write_text('0,0,100000000\n1,-10,-10\n')
            app.sweep_channel_var.set('1')
            app.sweep_start_var.set('0.0005')
            app.sweep_end_var.set('0.002')
            app.start_sweep()
            drain()
            assert transport.commands[-1] == 'SWEEP START 1 505 2010 50 3'
            transport.exchange('@TICK 1')
            transport.exchange('SWEEP STATUS')
            drain()
            assert app.channel_rows[0].frequency.get() == '0.001'
            assert 'programmed 1006 Hz' in app.sweep_status_var.get()
            transport.exchange('@TICK 2')
            drain()
            assert app.sweep_state is None
            assert app.channel_rows[0].frequency.get() == '0.002'
            path.write_text('0,0,100000000\n1,100,10000100\n')
            app.sweep_start_var.set('100')
            app.sweep_end_var.set('110')
            app.start_sweep()
            drain()
            assert transport.commands[-1] == 'SWEEP START 1 90909000 99999909 50 3'
            transport.exchange('@TICK 1')
            transport.exchange('SWEEP STATUS')
            drain()
            assert app.channel_rows[0].frequency.get() == '103.333333'
            assert 'programmed 93939303 Hz' in app.sweep_status_var.get()
            app.stop_sweep()
            drain()
            assert app.stage_channel(0)
            assert transport.commands[-3] == 'F 1 93939303'
            print('PASS: linear inverse endpoints, RAW_V1 firmware, low join, target/programmed separation, DONE/STOP.')
    finally:
        if transport:
            transport.process.stdin.close()
            transport.process.wait(timeout=3)
        for timer in root.tk.call('after','info'):
            root.after_cancel(timer)
        root.destroy()


if __name__ == '__main__':
    run(str(Path(sys.argv[1]).resolve()))
