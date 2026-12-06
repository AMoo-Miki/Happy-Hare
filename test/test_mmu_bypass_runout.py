# Happy Hare test harness - runout detection while printing from the bypass.
#
# bypass_runout (default 0) arms the toolhead sensors for runout when the bypass is selected.
# Only those: the MMU's gate and hub sensors are not on the bypass filament path, so pulling
# an idle spool during a bypass print must stay a plain remove event and never pause it.
#
# Uses the QIDI Box on a Plus4 with show_bypass, where the extruder sensor is the hall-effect
# filament width sensor and is the only runout sensor a bypass print has.
#
#   ./venv/bin/python -m unittest test.test_mmu_bypass_runout
#
# This file may be distributed under the terms of the GNU GPLv3 license.

import logging
import unittest

from test.hh import profiles, session

logging.getLogger().setLevel(logging.CRITICAL)

FILAMENT_POS_LOADED = 10
TOOL_GATE_BYPASS = -2
TIP_AT_GATE = -40.0

PLUS4_BYPASS = profiles.QIDI_PLUS4.derive('qidi_plus4_bypass', syms={'PARAM_HAS_BYPASS': True})

GATE_SENSORS = ('mmu_entry_0', 'mmu_entry_1', 'mmu_entry_2', 'mmu_entry_3', 'unit0:mmu_shared_exit')
EXTRUDER = 'default:extruder'


class BypassRunoutCase(unittest.TestCase):

    bypass_runout = 1

    def setUp(self):
        self.hh = session(PLUS4_BYPASS)
        self.addCleanup(self.hh.close)
        self.hh.boot(calibrate=True)
        self.assertEqual(self.hh.errors, [], 'bootup was not clean')
        self.mmu = self.hh.mmu
        self.assertIn(EXTRUDER, self.mmu.sensor_manager.all_sensors_map,
                      'profile has no extruder sensor - test is vacuous')
        self.gcode('MMU_TEST_CONFIG bypass_runout=%d bypass_autoload=0' % self.bypass_runout)
        self.assertEqual(self.mmu.p.bypass_runout, self.bypass_runout)
        self.hh.heat_extruder(220)
        for gate in range(4):
            self.hh.place_filament(gate, position=TIP_AT_GATE)
            self.gcode('MMU_PRELOAD GATE=%d' % gate)
        self.assertEqual(self.hh.errors, [], 'preload was not clean')

    def gcode(self, script, settle=0.5):
        self.hh.run_gcode(script)
        self.hh.settle(settle)

    def suspended(self, name):
        return self.mmu.sensor_manager.all_sensors_map[name].runout_helper.runout_suspended

    def load_bypass(self):
        """Bypass selected with filament through the toolhead, as after a manual bypass load"""
        self.mmu.select_bypass()
        with self.hh.quiet_sensors():
            self.hh.sensor('extruder').set(True)
        self.mmu.set_filament_pos_state(FILAMENT_POS_LOADED, silent=True)
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)

    def start_print(self):
        self.hh.printer.lookup_object('print_stats').set_state('printing')
        self.gcode('MMU_PRINT_START', settle=1.0)
        self.assertEqual(self.hh.errors, [], 'print start failed')
        self.assertTrue(self.mmu.is_printing())


class TestDefaultIsUnchanged(BypassRunoutCase):

    bypass_runout = 0

    def test_bypass_leaves_every_sensor_disarmed(self):
        self.load_bypass()
        self.mmu._enable_filament_monitoring()
        for name in GATE_SENSORS + (EXTRUDER,):
            self.assertTrue(self.suspended(name), '%s armed in bypass with bypass_runout=0' % name)

    def test_extruder_runout_in_a_bypass_print_does_not_pause(self):
        self.load_bypass()
        self.start_print()
        self.hh.sensor('extruder').set(False)
        self.hh.settle(2.0)
        self.assertFalse(self.mmu.is_mmu_paused())


class TestBypassRunoutArming(BypassRunoutCase):

    def test_only_the_extruder_sensor_is_armed_in_bypass(self):
        self.load_bypass()
        self.mmu._enable_filament_monitoring()
        self.assertFalse(self.suspended(EXTRUDER), 'extruder sensor not armed in bypass')
        for name in GATE_SENSORS:
            self.assertTrue(self.suspended(name), '%s armed in bypass: not on the bypass path' % name)

    def test_monitoring_off_disarms_the_extruder_in_bypass(self):
        self.load_bypass()
        self.mmu._enable_filament_monitoring()
        self.mmu._disable_filament_monitoring()
        self.assertTrue(self.suspended(EXTRUDER))

    def test_gate_to_bypass_and_back_rearms_the_right_set(self):
        self.gcode('MMU_SELECT GATE=0')
        self.mmu._enable_filament_monitoring()
        self.assertFalse(self.suspended('mmu_entry_0'))

        with self.mmu.wrap_suspend_filament_monitoring():
            self.mmu.select_bypass()
        self.assertFalse(self.suspended(EXTRUDER))
        for name in GATE_SENSORS:
            self.assertTrue(self.suspended(name), '%s left armed after selecting bypass' % name)

        with self.mmu.wrap_suspend_filament_monitoring():
            self.mmu.select_gate(1)
        for name in GATE_SENSORS + (EXTRUDER,):
            self.assertFalse(self.suspended(name), '%s not re-armed after leaving bypass' % name)

    def test_a_unit_select_in_bypass_keeps_the_extruder_armed(self):
        self.load_bypass()
        self.mmu._enable_filament_monitoring()
        self.mmu.sensor_manager._handle_unit_selected(0, None)
        self.assertFalse(self.suspended(EXTRUDER))
        self.assertTrue(self.suspended('mmu_entry_0'))


class TestBypassRunoutInPrint(BypassRunoutCase):

    def test_extruder_runout_pauses_and_parks(self):
        self.load_bypass()
        self.start_print()
        self.hh.sensor('extruder').set(False)
        self.hh.settle(2.0)
        self.assertTrue(self.mmu.is_mmu_paused(), 'bypass runout did not pause the print')
        self.assertTrue(any('extruder entry' in e for e in self.hh.errors), self.hh.errors)
        self.assertEqual(self.mmu.saved_toolhead_operation, 'pause')
        self.assertFalse(self.mmu.filament_monitoring_enabled)

    def test_a_brief_hall_dropout_does_not_pause(self):
        # One noisy ADC report below hall_min_diameter used to read as a runout mid-print
        self.load_bypass()
        self.start_print()
        self.hh.sensor('extruder').set(False)
        self.hh.settle(0.2)
        self.hh.sensor('extruder').set(True)
        self.hh.settle(2.0)
        self.assertFalse(self.mmu.is_mmu_paused(), 'a dropout shorter than hall_runout_debounce paused')
        self.assertEqual(self.hh.errors, [])

    def test_runout_waits_for_the_debounce(self):
        self.load_bypass()
        self.start_print()
        self.hh.sensor('extruder').set(False)
        self.hh.settle(0.2)
        self.assertFalse(self.mmu.is_mmu_paused(), 'runout fired before hall_runout_debounce')
        self.assertFalse(self.hh.sensor('extruder').sensor.runout_helper.filament_present,
                         'the sensor state itself must not be delayed')
        self.hh.settle(2.0)
        self.assertTrue(self.mmu.is_mmu_paused(), 'a sustained runout did not pause')

    def test_pulling_an_idle_box_spool_does_not_pause_a_bypass_print(self):
        self.load_bypass()
        self.start_print()
        # A runout event pauses the virtual SD card at once and resumes it later when the
        # handler finds nothing to do: a stall that is invisible in the end state
        pause_resume = self.hh.printer.lookup_object('pause_resume')
        pauses = []
        send_pause = pause_resume.send_pause_command
        pause_resume.send_pause_command = lambda *a, **k: (pauses.append(1), send_pause(*a, **k))
        self.hh.sensor('mmu_entry_2').set(False)
        self.hh.settle(2.0)
        self.assertEqual(pauses, [], 'idle gate pull stalled a bypass print')
        self.assertFalse(self.mmu.is_mmu_paused(), 'idle gate pull paused a bypass print')
        self.assertEqual(self.hh.errors, [])


if __name__ == '__main__':
    unittest.main()
