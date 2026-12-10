"""Behavior tests at GUI/serial and calibration boundaries; no DDS required."""
import json
from pathlib import Path
import sys
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import ad9910_gui as gui
import frequency_corr as calibration


class Transport:
    is_open = True

    def __init__(self):
        self.commands = []

    def write(self, data):
        self.commands.append(data.decode('ascii').strip())
        return len(data)

    def flush(self):
        pass

    def close(self):
        self.is_open = False


class ControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tk.Tk()
        cls.root.withdraw()

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='.test-', dir=ROOT)
        self.cal_path = Path(self.temp.name) / 'frequency_correction.txt'
        self.cal_path.write_text('0,0,100000000\n1,-10,-10\n2,-20,-20\n')
        self.errors = []
        self.patches = [patch.object(gui.messagebox, 'showerror', lambda *a: self.errors.append(a)),
                        patch.object(gui.list_ports, 'comports', return_value=[])]
        for p in self.patches:
            p.start()
        self.app = gui.AD9910App(self.root)
        for timer in self.root.tk.call('after', 'info'):
            self.root.after_cancel(timer)
        self.app.settings_path = Path(self.temp.name) / 'initialization_config.json'
        gui.CORRECTION_PATH = self.cal_path
        self.transport = Transport()
        self.app.serial_port = self.transport
        self.app.ready_seen = True
        self.app.configured_count = 2
        self.app.active_map = 'IE'
        self.app.requested_map = 'IE'
        self.app.local_sweep_supported = True
        for row in self.app.channel_rows:
            row.frequency.set('100')
            row.frequency_unit.set('MHz')
        self.app._set_controls_enabled(True)

    def tearDown(self):
        for timer in self.root.tk.call('after', 'info'):
            self.root.after_cancel(timer)
        for child in self.root.winfo_children():
            child.destroy()
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()

    def test_external_manual_bypasses_missing_calibration(self):
        self.cal_path.unlink()
        self.assertTrue(self.app.stage_channel(1))
        self.assertEqual(self.transport.commands[0], 'F 2 100000000')
        self.assertFalse(self.errors)

    def test_internal_manual_sends_corrected_hz_and_retains_request(self):
        self.assertTrue(self.app.stage_channel(0))
        self.assertEqual(self.transport.commands[0], 'F 1 100000010')
        self.assertEqual(self.app.channel_rows[0].frequency.get(), '100')

    def test_affine_fit_applies_to_manual_and_sweep_endpoints(self):
        self.cal_path.write_text('0,0,100000000\n1,100,10000100\n')
        self.assertTrue(self.app.stage_channel(0))
        self.assertEqual(self.transport.commands[0],'F 1 90909000')
        self.transport.commands.clear()
        self.app.sweep_steps_var.set('3')
        self.app.start_sweep()
        self.assertEqual(self.transport.commands,['SWEEP START 1 90909000 99999909 50 3'])

    def test_editable_selectors_do_not_override_confirmed_clock_map(self):
        self.app.clock_vars[0].set('EXTERNAL')
        self.app.clock_vars[1].set('INTERNAL')
        self.assertTrue(self.app.stage_channel(0))
        self.assertTrue(self.app.stage_channel(1))
        self.assertEqual(self.transport.commands[0], 'F 1 100000010')
        self.assertEqual(self.transport.commands[3], 'F 2 100000000')

    def test_internal_missing_calibration_blocks_all_serial_writes(self):
        self.cal_path.unlink()
        self.assertFalse(self.app.stage_channel(0))
        self.assertEqual(self.transport.commands, [])
        self.assertTrue(self.errors)

    def test_internal_correction_may_exceed_gui_limit_within_serial_limit(self):
        self.app.channel_rows[0].frequency.set('499')
        self.assertTrue(self.app.stage_channel(0))
        self.assertEqual(self.transport.commands[0], 'F 1 499000010')

    def test_internal_correction_above_serial_limit_blocks_submission(self):
        self.cal_path.write_text('0,0,100000000\n1,-2000000,-2000000\n')
        self.app.channel_rows[0].frequency.set('499')
        self.assertFalse(self.app.stage_channel(0))
        self.assertEqual(self.transport.commands, [])

    def test_manual_nominal_limit_in_all_units(self):
        row = self.app.channel_rows[1]
        for unit, top, over in [('Hz','499000000','499000001'),
                                ('kHz','499000','499000.001'),
                                ('MHz','499','499.000001')]:
            row.frequency_unit.set(unit)
            row.frequency.set(top)
            self.assertTrue(self.app.stage_channel(1), (unit, self.errors))
            self.assertEqual(self.transport.commands[-3], 'F 2 499000000')
            self.transport.commands.clear()
            row.frequency.set(over)
            self.assertFalse(self.app.stage_channel(1))
            self.assertEqual(self.transport.commands, [])

    def test_internal_sweep_sends_only_corrected_endpoints(self):
        self.app.sweep_channel_var.set('1')
        self.app.sweep_start_var.set('100')
        self.app.sweep_end_var.set('110')
        self.app.sweep_steps_var.set('3')
        self.app.start_sweep()
        self.assertFalse(self.errors)
        self.assertEqual(self.transport.commands,
            ['SWEEP START 1 100000010 110000010 50 3'])

    def test_external_sweep_uses_identity_without_calibration_file(self):
        self.cal_path.unlink()
        self.app.sweep_channel_var.set('2')
        self.app.sweep_start_var.set('100')
        self.app.sweep_end_var.set('110')
        self.app.sweep_steps_var.set('3')
        self.app.start_sweep()
        self.assertEqual(self.transport.commands, ['SWEEP START 2 100000000 110000000 50 3'])
        self.assertFalse(self.errors)

    def test_sweep_corrected_endpoint_above_limit_rejected_before_start(self):
        self.cal_path.write_text('0,0,100000000\n1,-2000000,-2000000\n')
        self.app.sweep_channel_var.set('1')
        self.app.sweep_end_var.set('499')
        self.app.start_sweep()
        self.assertEqual(self.transport.commands, [])
        self.assertIsNone(self.app.sweep_state)
        self.assertTrue(self.errors)

    def test_sweep_corrected_endpoint_can_exceed_gui_limit(self):
        self.app.sweep_channel_var.set('1')
        self.app.sweep_end_var.set('499')
        self.app.start_sweep()
        self.assertTrue(self.transport.commands[-1].startswith('SWEEP START 1 '))
        self.assertFalse(self.errors)

    def test_sweep_nominal_limit_and_minimum_step_are_enforced(self):
        for end, interval, steps in [('499.000001','0.05','3'),
                                     ('110','0.049','3'), ('100.000001','0.05','2')]:
            self.app.sweep_end_var.set(end)
            self.app.sweep_interval_var.set(interval)
            self.app.sweep_steps_var.set(steps)
            self.app.start_sweep()
            self.assertEqual(self.transport.commands, [])

    def test_saved_mixed_clock_choices_restore_instead_of_forcing_internal(self):
        self.app.settings_path.write_text(json.dumps(dict(version=1, clock_modes=['EXTERNAL','INTERNAL'],
                                                         dds_count=2, port='COM_TEST')))
        self.app._load_settings()
        self.assertEqual(self.app._clock_map(2), 'EI')
        self.assertEqual(self.app.port_var.get(), 'COM_TEST')

    def test_saved_legacy_sketch_and_clock_choices_are_remembered(self):
        sketch = ROOT / 'AD9910_Due_Mixed' / 'AD9910_Due_Mixed.ino'
        self.app.settings_path.write_text(json.dumps(dict(version=1,
            firmware_path=str(sketch),clock_modes=['EXTERNAL','EXTERNAL'])))
        self.app._load_settings()
        self.assertEqual(Path(self.app.ino_var.get()), sketch)
        self.assertEqual(self.app._clock_map(2), 'EE')

    def test_invalid_saved_map_never_applies_partial_clock_changes(self):
        before = self.app._clock_map(20)
        self.app.settings_path.write_text(json.dumps(dict(version=1,
            clock_modes=['EXTERNAL','TYPO'])))
        self.app._load_settings()
        self.assertEqual(self.app._clock_map(20), before)

    def test_confirmed_snapshot_is_saved_even_if_selectors_change(self):
        self.app.count_var.set(2)
        self.app.clock_vars[0].set('EXTERNAL')
        self.app.clock_vars[1].set('INTERNAL')
        self.app.configure_channels()
        self.app.clock_vars[0].set('INTERNAL')
        self.app.clock_vars[1].set('EXTERNAL')
        self.app._handle_received_line('OK CONFIG ACTIVE=2 CLOCKS=EI')
        saved = json.loads(self.app.settings_path.read_text())
        self.assertEqual(saved['clock_modes'][:2], ['EXTERNAL','INTERNAL'])
        self.assertEqual(self.app.active_map, 'EI')
        self.app._load_settings()
        self.assertEqual(self.app._clock_map(2), 'EI')

    def test_configuration_pending_blocks_manual_frequency(self):
        self.app.configure_channels()
        self.transport.commands.clear()
        self.assertFalse(self.app.stage_channel(0))
        self.assertEqual(self.transport.commands, [])

    def test_ready_after_device_reset_clears_confirmed_map(self):
        self.app._handle_received_line('READY AD9910_DUE_MIXED PROTOCOL=3 SWEEP=LOCAL MIN_STEP_US=50')
        self.assertEqual(self.app.active_map, '')
        self.assertEqual(self.app.configured_count, 0)

    def test_rejected_manual_config_can_be_retried(self):
        self.app.configure_channels()
        self.app._handle_received_line('ERR CLOCK configuration rejected')
        self.app.configure_channels()
        self.assertEqual(len([c for c in self.transport.commands if c.startswith('CONFIG ')]), 2)

    def test_config_mismatch_and_timeout_allow_retry(self):
        self.app.count_var.set(2)
        self.app.configure_channels()
        self.app._handle_received_line('OK CONFIG ACTIVE=2 CLOCKS=EE')
        self.assertFalse(self.app.config_sent)
        self.app.configure_channels()
        self.app._config_timeout()
        self.assertFalse(self.app.config_sent)
        self.assertIsNone(self.app.pending_settings)
        self.app.configure_channels()
        self.assertEqual(len([c for c in self.transport.commands if c.startswith('CONFIG ')]), 3)

    def test_config_write_failure_preserves_old_shutter_shutdown_targets(self):
        original_write = self.transport.write
        def fail_config(data):
            if data.startswith(b'CONFIG '):
                raise gui.serial.SerialException('transport failed')
            return original_write(data)
        self.transport.write = fail_config
        self.app.configure_channels()
        self.assertEqual(self.app.active_map, '')
        self.app.close_all_shutters()
        self.assertIn('SHUTTER 1 0', self.transport.commands)
        self.assertIn('SHUTTER 2 0', self.transport.commands)
        self.transport.commands.clear()
        self.app.disconnect()
        self.assertIn('SHUTTER 1 0', self.transport.commands)
        self.assertIn('SHUTTER 2 0', self.transport.commands)

    def test_programmed_progress_above_gui_limit_keeps_requested_grid(self):
        self.app.sweep_state = gui.SweepState(2,498000000,499000000,50,3,7,
            program_start_hz=499000000,program_end_hz=499999999)
        self.app._handle_received_line('DATA SWEEP STATE=RUNNING RUN=7 CH=2 START_HZ=499000000 '
            'END_HZ=499999999 INDEX=1 STEPS=3 STEP_US=50 F=499333333')
        self.assertEqual(self.app.channel_rows[1].frequency.get(), '498.333333')
        self.assertIn('499333333',self.app.sweep_status_var.get())

    def test_cross_1khz_sweep_corrects_endpoints_without_splitting(self):
        self.app.sweep_start_var.set('0.0005')
        self.app.sweep_end_var.set('0.002')
        self.app.sweep_steps_var.set('3')
        self.app.start_sweep()
        self.assertEqual(self.transport.commands,['SWEEP START 1 505 2010 50 3'])

    def test_coefficient_firmware_is_not_enabled_for_raw_sweep_gui(self):
        self.app._handle_received_line('OK HELLO AD9910_DUE_MIXED PROTOCOL=3 SWEEP=LOCAL MIN_STEP_US=50')
        self.assertFalse(self.app.local_sweep_supported)
        self.app._handle_received_line('OK HELLO AD9910_DUE_MIXED PROTOCOL=3 SWEEP=LOCAL '
            'SWEEP_FORMAT=RAW_V1 MIN_STEP_US=50')
        self.assertTrue(self.app.local_sweep_supported)

    def test_progress_and_stop_do_not_double_correct_requested_frequency(self):
        self.app.sweep_steps_var.set('3')
        self.app.start_sweep()
        self.app._handle_received_line('OK SWEEP START RUN=7')
        self.app._handle_received_line('DATA SWEEP STATE=STOPPED RUN=7 CH=1 START_HZ=100000010 '
            'END_HZ=110000010 INDEX=1 STEPS=3 STEP_US=50 F=103333343')
        self.assertIsNone(self.app.sweep_state)
        self.assertEqual(self.app.channel_rows[0].frequency.get(),'103.333333')
        self.transport.commands.clear()
        self.assertTrue(self.app.stage_channel(0))
        self.assertEqual(self.transport.commands[0],'F 1 103333343')

    def test_adopted_raw_sweep_does_not_replace_unknown_user_targets(self):
        self.app._handle_received_line('DATA SWEEP STATE=RUNNING RUN=9 CH=1 START_HZ=1000 '
            'END_HZ=2000 INDEX=1 STEPS=2 STEP_US=50 F=1500')
        self.assertIsNotNone(self.app.sweep_state)
        self.assertEqual(self.app.channel_rows[0].frequency.get(),'100')
        self.assertIn('1500',self.app.sweep_status_var.get())

    def test_close_shutters_before_start_ack_blocks_restart_until_stopped(self):
        self.app.sweep_steps_var.set('3')
        self.app.start_sweep()
        self.app.close_all_shutters()
        self.app.start_sweep()
        starts = [c for c in self.transport.commands if c.startswith('SWEEP START ')]
        self.assertEqual(len(starts),1)
        self.app._handle_received_line('OK SWEEP START RUN=7')
        self.app._handle_received_line('DATA SWEEP STATE=STOPPED RUN=7 CH=1 START_HZ=100000010 '
            'END_HZ=110000010 INDEX=0 STEPS=3 STEP_US=50 F=100000010')
        self.app.start_sweep()
        self.app._handle_received_line('OK SWEEP START RUN=8')
        self.assertEqual(self.app.sweep_state.run_id,8)
        self.assertTrue(self.app.sweep_state.requested_known)

    def test_reset_keeps_restart_blocked_until_reset_ack(self):
        self.app.sweep_steps_var.set('3')
        self.app.start_sweep()
        self.app.reset_firmware()
        self.app._handle_received_line('OK SWEEP START RUN=7')
        self.app._handle_received_line('DATA SWEEP STATE=STOPPED RUN=7 CH=1 START_HZ=100000010 '
            'END_HZ=110000010 INDEX=0 STEPS=3 STEP_US=50 F=100000010')
        self.app.start_sweep()
        self.assertEqual(len([c for c in self.transport.commands if c.startswith('SWEEP START ')]),1)
        self.app._handle_received_line('OK RESET ACTIVE=2')
        self.app.start_sweep()
        self.assertEqual(len([c for c in self.transport.commands if c.startswith('SWEEP START ')]),2)

    def test_missing_reset_ack_requires_configuration_without_losing_shutters(self):
        self.app.reset_firmware()
        self.app._reset_timeout(self.app.profile_reset_attempt)
        self.assertFalse(self.app.profile_reset_pending)
        self.assertEqual(self.app.configured_count,0)
        self.assertEqual(self.app.active_map,'')
        self.app.close_all_shutters()
        self.assertIn('SHUTTER 1 0',self.transport.commands)
        self.assertIn('SHUTTER 2 0',self.transport.commands)

    def map_frequency_controls(self):
        self.root.attributes('-alpha',0)
        self.root.geometry('1200x900')
        self.root.deiconify()
        self.root.update()

    def select_frequency_unit(self, index, unit):
        self.app.channel_rows[index].frequency_unit.set(unit)
        self.app.change_frequency_unit(index)

    def test_frequency_keys_step_one_selected_unit_and_keep_fractional_hz(self):
        self.map_frequency_controls()
        row = self.app.channel_rows[0]
        row.frequency.set('100.000001')
        row.frequency_spin.focus_force()
        self.root.update()
        for unit, step in [('MHz',1000000),('kHz',1000),('Hz',1)]:
            self.select_frequency_unit(0,unit)
            row.frequency_spin.event_generate('<Up>')
            self.root.update()
            self.assertEqual(gui.frequency_in_hz(row.frequency.get(),unit),100000001+step)
            row.frequency_spin.event_generate('<Down>')
            self.root.update()
            self.assertEqual(gui.frequency_in_hz(row.frequency.get(),unit),100000001)
        self.assertEqual(self.transport.commands,[])

    def test_frequency_wheel_follows_unit_without_scrolling_table(self):
        self.map_frequency_controls()
        row = self.app.channel_rows[0]
        row.frequency.set('100.000001')
        self.app.dds_canvas.yview_moveto(0)
        before = self.app.dds_canvas.yview()
        for unit, step in [('MHz',1000000),('kHz',1000),('Hz',1)]:
            self.select_frequency_unit(0,unit)
            row.frequency_spin.event_generate('<MouseWheel>',delta=120)
            self.root.update()
            self.assertEqual(gui.frequency_in_hz(row.frequency.get(),unit),100000001+step)
            row.frequency_spin.event_generate('<MouseWheel>',delta=-120)
            self.root.update()
            self.assertEqual(gui.frequency_in_hz(row.frequency.get(),unit),100000001)
            self.assertEqual(self.app.dds_canvas.yview(),before)
        self.assertEqual(self.transport.commands,[])

    def test_frequency_spinbox_increment_steps_one_selected_unit(self):
        self.map_frequency_controls()
        row = self.app.channel_rows[0]
        for unit, step in [('MHz',1000000),('kHz',1000),('Hz',1)]:
            self.select_frequency_unit(0,unit)
            row.frequency_spin.event_generate('<<Increment>>')
            self.root.update()
            self.assertEqual(gui.frequency_in_hz(row.frequency.get(),unit),100000000+step)
            row.frequency_spin.event_generate('<<Decrement>>')
            self.root.update()
            self.assertEqual(gui.frequency_in_hz(row.frequency.get(),unit),100000000)

    @unittest.skipIf(sys.platform=='darwin','Windows/Linux high-resolution delta accumulation')
    def test_partial_wheel_ticks_reset_when_frequency_unit_changes(self):
        self.map_frequency_controls()
        row = self.app.channel_rows[0]
        row.frequency_spin.event_generate('<MouseWheel>',delta=60)
        self.root.update()
        self.assertEqual(row.frequency.get(),'100')
        row.frequency_spin.event_generate('<MouseWheel>',delta=60)
        self.root.update()
        self.assertEqual(gui.frequency_in_hz(row.frequency.get(),'MHz'),101000000)
        row.frequency_spin.event_generate('<MouseWheel>',delta=60)
        self.select_frequency_unit(0,'kHz')
        row.frequency_spin.event_generate('<MouseWheel>',delta=60)
        self.root.update()
        self.assertEqual(gui.frequency_in_hz(row.frequency.get(),'kHz'),101000000)
        row.frequency_spin.event_generate('<MouseWheel>',delta=60)
        self.root.update()
        self.assertEqual(gui.frequency_in_hz(row.frequency.get(),'kHz'),101001000)

    def test_frequency_wheel_respects_limits_and_disabled_controls(self):
        self.map_frequency_controls()
        row = self.app.channel_rows[0]
        for value,delta,want in [('499',120,499000000),('0',-120,0)]:
            row.frequency.set(value)
            row.frequency_spin.event_generate('<MouseWheel>',delta=delta)
            self.root.update()
            self.assertEqual(gui.frequency_in_hz(row.frequency.get(),'MHz'),want)
        row.frequency.set('100')
        row.frequency_spin.state(['disabled'])
        row.frequency_spin.event_generate('<MouseWheel>',delta=-120)
        self.root.update()
        self.assertEqual(row.frequency.get(),'100')
        self.assertEqual(self.transport.commands,[])

    def test_frequency_steps_obey_auto_apply(self):
        self.map_frequency_controls()
        row = self.app.channel_rows[0]
        self.app.auto_apply_var.set(True)
        row.frequency_spin.event_generate('<MouseWheel>',delta=120)
        self.root.update()
        self.assertEqual(self.transport.commands,['F 1 101000010','A 1 0','P 1 0','APPLY ALL'])
        self.transport.commands.clear()
        row.frequency_spin.focus_force()
        self.root.update()
        row.frequency_spin.event_generate('<Down>')
        self.root.update()
        self.assertEqual(self.transport.commands,['F 1 100000010','A 1 0','P 1 0','APPLY ALL'])
        self.transport.commands.clear()
        self.app.auto_apply_var.set(False)
        row.frequency_spin.event_generate('<Up>')
        self.root.update()
        self.assertEqual(self.transport.commands,[])

    def test_unit_and_amplitude_wheels_still_scroll_without_editing(self):
        self.map_frequency_controls()
        row = self.app.channel_rows[0]
        unit_combo = next(w for w in row.widgets if isinstance(w,gui.ttk.Combobox))
        amplitude_spin = next(w for w in row.widgets if isinstance(w,gui.ttk.Spinbox)
                              and w is not row.frequency_spin)
        for widget in (unit_combo,amplitude_spin):
            self.app.dds_canvas.yview_moveto(0)
            widget.event_generate('<MouseWheel>',delta=-120)
            self.root.update()
            self.assertGreater(self.app.dds_canvas.yview()[0],0)
        self.assertEqual(row.frequency_unit.get(),'MHz')
        self.assertEqual(row.amplitude.get(),'0')
        self.assertEqual(self.transport.commands,[])

    def test_amplitude_unit_switch_keeps_integer_asf(self):
        row = self.app.channel_rows[0]
        row.amplitude.set('4096')
        row.amplitude_unit.set('%')
        self.app.change_amplitude_unit(0)
        self.assertEqual(row.amplitude_unit.get(),'%')
        self.assertEqual(row.amplitude.get(),'25.0015')
        self.assertEqual(float(row.amplitude_spin.cget('to')),100)
        self.assertTrue(self.app.stage_channel(0),(row.amplitude.get(),self.errors))
        self.assertEqual(self.transport.commands[1],'A 1 4096')
        row.amplitude_unit.set('ASF')
        self.app.change_amplitude_unit(0)
        self.assertEqual(row.amplitude.get(),'4096')
        self.assertEqual(int(float(row.amplitude_spin.cget('to'))),gui.MAX_AMPLITUDE_ASF)

    def test_percent_amplitude_rounds_to_nearest_asf(self):
        row = self.app.channel_rows[0]
        row.amplitude_unit.set('%')
        self.app.change_amplitude_unit(0)
        for percent,asf in (('0','0'),('50','8192'),('12.34','2022'),('100','16383')):
            row.amplitude.set(percent)
            self.transport.commands.clear()
            self.assertTrue(self.app.stage_channel(0),(percent,self.errors))
            self.assertEqual(self.transport.commands[1],f'A 1 {asf}')

    def test_amplitude_range_is_checked_in_the_selected_unit(self):
        row = self.app.channel_rows[0]
        for value in ('16384','25.5','-1','abc'):
            row.amplitude.set(value)
            self.assertFalse(self.app.stage_channel(0),value)
        row.amplitude.set('0')
        row.amplitude_unit.set('%')
        self.app.change_amplitude_unit(0)
        for value in ('100.01','-1','abc'):
            row.amplitude.set(value)
            self.assertFalse(self.app.stage_channel(0),value)
        self.assertEqual(self.transport.commands,[])
        self.assertTrue(self.errors)

    def test_sweep_endpoint_wheel_and_keys_step_by_unit_without_sending(self):
        self.map_frequency_controls()
        entries = {str(w.cget('textvariable')):w for w in self.app.sweep_input_widgets
                   if isinstance(w,gui.ttk.Entry)}
        start = entries[str(self.app.sweep_start_var)]
        end = entries[str(self.app.sweep_end_var)]
        self.app.sweep_unit_var.set('kHz')
        self.app.change_sweep_frequency_unit()
        self.app.auto_apply_var.set(True)
        start.focus_force()
        self.root.update()
        start.event_generate('<Up>')
        end.event_generate('<MouseWheel>',delta=-120)
        self.root.update()
        self.assertEqual(self.app.sweep_start_var.get(),'100001')
        self.assertEqual(self.app.sweep_end_var.get(),'109999')
        self.assertEqual(self.transport.commands,[])
        self.app.start_sweep()
        before = self.app.sweep_start_var.get()
        start.event_generate('<MouseWheel>',delta=120)
        self.root.update()
        self.assertEqual(self.app.sweep_start_var.get(),before)
        self.assertEqual(len(self.transport.commands),1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
