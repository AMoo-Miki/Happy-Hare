# Happy Hare test harness - the bypass as a slicer tool (slicer_bypass_tool).
#
# Slicers only send T<n> numbered from 0, so with slicer_bypass_tool the tool one past the last
# gate (T4 on a 4-gate MMU) selects the bypass. Off by default, so nothing changes without it.
#
#   ./venv/bin/python -m unittest test.test_mmu_slicer_bypass_tool
#
# This file may be distributed under the terms of the GNU GPLv3 license.

import logging
import unittest

from test.hh import profiles, session

logging.getLogger().setLevel(logging.CRITICAL)

FILAMENT_POS_UNLOADED = 0
FILAMENT_POS_IN_EXTRUDER = 9
FILAMENT_POS_LOADED = 10
TOOL_GATE_BYPASS = -2
TIP_AT_GATE = -40.0

PLUS4_BYPASS = profiles.QIDI_PLUS4.derive('qidi_plus4_slicer_bypass', syms={'PARAM_HAS_BYPASS': True})


class SlicerBypassCase(unittest.TestCase):

    slicer_bypass_tool = 1

    def setUp(self):
        self.hh = session(PLUS4_BYPASS)
        self.addCleanup(self.hh.close)
        self.hh.boot(calibrate=True)
        self.assertEqual(self.hh.errors, [], 'bootup was not clean')
        self.mmu = self.hh.mmu
        self.gcode('MMU_TEST_CONFIG slicer_bypass_tool=%d bypass_autoload=0' % self.slicer_bypass_tool)
        for macro in ('MMU_START_SETUP', 'MMU_START_CHECK', 'MMU_START_LOAD_INITIAL_TOOL', 'MMU_END'):
            self.hh.printer.harness_macro_effects[macro] = lambda macro, gcmd: macro.run_body(gcmd)
        self.hh.heat_extruder(220)
        for gate in range(4):
            self.hh.place_filament(gate, position=TIP_AT_GATE)
            self.gcode('MMU_PRELOAD GATE=%d' % gate)
        self.assertEqual(self.hh.errors, [], 'preload was not clean')

    def gcode(self, script, settle=0.5):
        self.hh.run_gcode(script)
        self.hh.settle(settle)

    def status(self):
        return self.mmu.get_status(0)

    def load_bypass(self):
        """Bypass selected with filament through the toolhead, as after a manual bypass load"""
        self.mmu.select_bypass()
        with self.hh.quiet_sensors():
            self.hh.sensor('extruder').set(True)
        self.mmu.set_filament_pos_state(FILAMENT_POS_LOADED, silent=True)

    def feed_bypass_when_selected(self):
        """Bypass filament waiting at the extruder sensor once the gate's filament has left"""
        select_bypass = self.mmu.select_bypass
        def select_and_feed():
            select_bypass()
            with self.hh.quiet_sensors():
                self.hh.sensor('extruder').set(True)
        self.mmu.select_bypass = select_and_feed

    def set_entry_sensor(self, value):
        with self.hh.quiet_sensors():
            self.hh.sensor('extruder').set(value)

    def count_bypass_unloads(self):
        """Counts bypass unloads (each one fires the cutter on this toolhead)"""
        calls = []
        unload_bypass = self.mmu._unload_bypass
        def counted(*args, **kwargs):
            calls.append(1)
            return unload_bypass(*args, **kwargs)
        self.mmu._unload_bypass = counted
        return calls

    def start_print(self):
        self.hh.printer.lookup_object('print_stats').set_state('printing')
        self.gcode('MMU_PRINT_START', settle=1.0)
        self.assertTrue(self.mmu.is_printing())

    def assert_gate_loaded(self, gate):
        self.assertEqual(self.mmu.gate_selected, gate)
        self.assertEqual(self.mmu.tool_selected, gate)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def assert_bypass_loaded(self):
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)
        self.assertEqual(self.mmu.tool_selected, TOOL_GATE_BYPASS)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)


class TestDefaultIsUnchanged(SlicerBypassCase):

    slicer_bypass_tool = 0

    def test_status_reports_no_bypass_tool(self):
        self.assertEqual(self.status()['bypass_tool'], -1)

    def test_no_command_past_the_last_gate(self):
        self.assertNotIn('T4', self.hh.gcode.ready_gcode_handlers)

    def test_change_tool_rejects_the_tool_past_the_last_gate(self):
        with self.assertRaises(Exception):
            self.hh.run_gcode('MMU_CHANGE_TOOL TOOL=4')

    def test_slicer_tool_map_rejects_the_tool_past_the_last_gate(self):
        with self.assertRaises(Exception):
            self.hh.run_gcode('MMU_SLICER_TOOL_MAP TOOL=4 MATERIAL=PLA')

    def test_the_bypass_temperature_is_unchanged(self):
        self.mmu.bypass_filament = {'temperature': 250}
        self.assertIsNone(self.mmu.bypass_slicer_temp())

    def test_a_tool_change_from_a_loaded_bypass_is_still_refused(self):
        self.load_bypass()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=3.0)
        self.assert_bypass_loaded()


class TestBypassTool(SlicerBypassCase):

    def test_status_reports_the_tool_after_the_last_gate(self):
        self.assertEqual(self.status()['bypass_tool'], 4)

    def test_turning_it_on_registers_the_command(self):
        self.assertIn('T4', self.hh.gcode.ready_gcode_handlers)
        self.load_bypass()
        n = len(self.hh.gcode.executed)
        self.gcode('T4')
        self.assertIn('MMU_CHANGE_TOOL TOOL=4', self.hh.gcode.executed[n:])

    def test_gate_to_bypass_unloads_the_gate_and_loads_the_bypass(self):
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.assertEqual(self.mmu.gate_selected, 0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)
        self.assertEqual(self.hh.errors, [])

        self.feed_bypass_when_selected()
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0)
        self.assertEqual(self.hh.errors, [])
        self.assert_bypass_loaded()

    def test_an_empty_bypass_stops_after_unloading_the_gate(self):
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0)
        self.assertTrue(any('Bypass is empty' in e for e in self.hh.errors), self.hh.errors)
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_bypass_already_loaded_is_a_no_op(self):
        self.load_bypass()
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=2.0)
        self.assertEqual(self.hh.errors, [])
        self.assert_bypass_loaded()

    def test_bypass_to_gate_unloads_the_bypass_and_stops_for_the_filament_to_be_pulled(self):
        self.load_bypass()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertTrue(any('Pull the bypass filament out' in e for e in self.hh.errors), self.hh.errors)
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

        # With the bypass filament pulled out, the same tool change loads the gate
        self.set_entry_sensor(False)
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_gate_loaded(1)

    def test_a_gate_never_loads_while_bypass_filament_still_fills_the_path(self):
        self.load_bypass()
        unloads = self.count_bypass_unloads()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertEqual(len(unloads), 1)

        # Run again without pulling the filament: refused, with no motion and no second cut
        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertTrue(any('still in the toolhead path' in e for e in self.hh.errors), self.hh.errors)
        self.assertEqual(len(unloads), 1)
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)

    def test_after_pause_recovery_the_bypass_is_not_cut_again(self):
        # In a print, recovery sees the stub on the sensor and marks the bypass IN_EXTRUDER
        self.load_bypass()
        unloads = self.count_bypass_unloads()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.mmu.set_filament_pos_state(FILAMENT_POS_IN_EXTRUDER, silent=True)

        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertTrue(any('still in the toolhead path' in e for e in self.hh.errors), self.hh.errors)
        self.assertEqual(len(unloads), 1)

        self.mmu.set_filament_pos_state(FILAMENT_POS_IN_EXTRUDER, silent=True)
        self.set_entry_sensor(False)
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertEqual(len(unloads), 1, 'the pulled bypass was cut again')
        self.assert_gate_loaded(1)

    def test_in_a_print_bypass_to_gate_loads_the_gate_once_the_filament_is_pulled(self):
        self.load_bypass()
        self.start_print()
        unloads = self.count_bypass_unloads()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertTrue(self.mmu.is_mmu_paused())
        self.set_entry_sensor(False)
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertEqual(len(unloads), 1, 'the bypass was cut again after the pause')
        self.assert_gate_loaded(1)

    def test_recover_does_not_mark_a_cut_bypass_loaded(self):
        self.load_bypass()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertTrue(self.mmu.bypass_stranded)
        self.gcode('MMU_RECOVER', settle=1.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_the_cut_bypass_is_remembered_across_restarts(self):
        self.load_bypass()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertTrue(self.mmu.var_manager.get('mmu_state_bypass_stranded', False))

    def test_a_cut_bypass_is_not_reloaded_until_its_end_is_pulled(self):
        self.load_bypass()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0)
        self.assertTrue(any('cut above the extruder gears' in e for e in self.hh.errors), self.hh.errors)
        self.assertNotEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

        self.set_entry_sensor(False) # Pulled out
        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0)
        self.assertTrue(any('Bypass is empty' in e for e in self.hh.errors), self.hh.errors)
        self.assertFalse(self.mmu.bypass_stranded)

        self.set_entry_sensor(True) # Fed to the gears
        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0)
        self.assertEqual(self.hh.errors, [])
        self.assert_bypass_loaded()

    def test_a_disabled_entry_sensor_stops_before_any_motion(self):
        self.load_bypass()
        unloads = self.count_bypass_unloads()
        check_sensor = self.mmu.sensor_manager.check_sensor
        self.mmu.sensor_manager.check_sensor = lambda name, *a, **k: None if name == 'extruder' else check_sensor(name, *a, **k)
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertTrue(any('sensor is disabled' in e for e in self.hh.errors), self.hh.errors)
        self.assertEqual(len(unloads), 0)
        self.assert_bypass_loaded()

    def test_resume_is_refused_until_the_bypass_tool_change_finishes(self):
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.start_print()
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0) # Empty bypass: pauses with the gate unloaded
        self.assertTrue(self.mmu.is_mmu_paused())
        self.set_entry_sensor(True) # Fed by hand, but T4 not run
        self.hh.gcode.errors.clear()
        self.gcode('RESUME', settle=2.0)
        self.assertTrue(any("bypass isn't loaded" in e for e in self.hh.errors), self.hh.errors)
        self.assertTrue(self.mmu.is_mmu_paused())

    def test_a_single_color_print_ignores_its_tool_on_a_loaded_bypass(self):
        self.load_bypass()
        unloads = self.count_bypass_unloads()
        self.gcode(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0 '
            'TOOL_COLORS=ffffff TOOL_TEMPS=220 TOOL_MATERIALS=PLA FILAMENT_NAMES=a', settle=2.0)
        self.start_print()
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=3.0)
        self.assertEqual(len(unloads), 0)
        self.assert_bypass_loaded()

    def test_an_uncertain_bypass_is_not_cut_and_reloaded(self):
        self.load_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_IN_EXTRUDER, silent=True)
        unloads = self.count_bypass_unloads()
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0)
        self.assertTrue(any('uncertain' in e for e in self.hh.errors), self.hh.errors)
        self.assertEqual(len(unloads), 0)
        self.assertNotEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def test_slicer_tool_map_takes_the_bypass_tool(self):
        self.gcode('MMU_SLICER_TOOL_MAP RESET=1 NUM_SLICER_TOOLS=5 INITIAL_TOOL=4')
        self.gcode('MMU_SLICER_TOOL_MAP TOOL=4 MATERIAL=PETG COLOR=ff0000 TEMP=240 AUTOMAP=filament_name')
        stm = self.mmu.slicer_tool_map
        self.assertEqual(stm['initial_tool'], 4)
        self.assertIn(4, stm['referenced_tools'])
        self.assertEqual(stm['tools']['4']['material'], 'PETG')
        self.assertEqual(list(self.mmu.ttg_map), [0, 1, 2, 3], 'the bypass tool must not be automapped to a gate')
        self.gcode('MMU_SLICER_TOOL_MAP DETAIL=1')
        self.assertEqual(self.hh.errors, [])

    def test_a_five_filament_purge_matrix_is_accepted(self):
        volumes = ','.join(str(v) for v in range(25))
        self.gcode('MMU_SLICER_TOOL_MAP RESET=1 NUM_SLICER_TOOLS=5 PURGE_VOLUMES=%s' % volumes)
        pv = self.mmu.slicer_tool_map['purge_volumes']
        self.assertEqual(len(pv), 5)
        self.assertEqual(len(pv[4]), 5)
        self.assertEqual(pv[1][2], 1 * 5 + 2) # [from_tool][to_tool], as for gate tools

    def test_purges_to_and_from_the_bypass_use_its_slicer_volumes(self):
        volumes = ','.join(str(100 + v) for v in range(25))
        self.gcode('MMU_SLICER_TOOL_MAP RESET=1 NUM_SLICER_TOOLS=5 PURGE_VOLUMES=%s' % volumes)
        pv = self.mmu.slicer_tool_map['purge_volumes']
        self.assertEqual(self.mmu._calc_purge_volume(0, TOOL_GATE_BYPASS)[1], pv[0][4])
        self.assertEqual(self.mmu._calc_purge_volume(TOOL_GATE_BYPASS, 2)[1], pv[4][2])

    def test_the_slicer_temperature_heats_the_bypass(self):
        self.gcode('MMU_SLICER_TOOL_MAP RESET=1 NUM_SLICER_TOOLS=5')
        self.gcode('MMU_SLICER_TOOL_MAP TOOL=4 MATERIAL=PETG TEMP=245')
        self.assertEqual(self.mmu.bypass_slicer_temp(), 245)

    def test_turning_it_off_drops_the_command(self):
        self.gcode('MMU_SLICER_TOOL_MAP RESET=1 NUM_SLICER_TOOLS=5')
        self.gcode('MMU_SLICER_TOOL_MAP TOOL=4 MATERIAL=PETG TEMP=245')
        self.gcode('MMU_TEST_CONFIG slicer_bypass_tool=0')
        self.assertNotIn('T4', self.hh.gcode.ready_gcode_handlers)
        self.gcode('MMU_SLICER_TOOL_MAP DETAIL=1')
        self.assertEqual(self.hh.errors, [])

    def test_bypass_autoload_waits_for_the_tool_change_in_a_print(self):
        self.gcode('MMU_TEST_CONFIG bypass_autoload=1')
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.start_print()
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0) # Empty bypass: pauses with the gate unloaded
        self.assertTrue(self.mmu.is_mmu_paused())
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)
        self.hh.printer.lookup_object('print_stats').set_state('paused') # As Klipper's PAUSE leaves it
        self.assertFalse(self.mmu.is_printing())
        self.hh.sensor('extruder').set(True)
        self.hh.settle(3.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED, 'autoload loaded without the purge')

    def test_print_start_with_the_bypass_as_initial_tool(self):
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.gcode(
            'MMU_START_SETUP INITIAL_TOOL=4 REFERENCED_TOOLS=0,4 '
            'TOOL_COLORS=ffffff,000000,000000,000000,ff0000 TOOL_TEMPS=220,220,220,220,240 '
            'TOOL_MATERIALS=PLA,PLA,PLA,PLA,PETG FILAMENT_NAMES=a,b,c,d,e', settle=2.0)
        self.gcode('MMU_START_CHECK', settle=5.0)
        self.feed_bypass_when_selected()
        self.gcode('MMU_START_LOAD_INITIAL_TOOL', settle=5.0)
        self.assertEqual(self.hh.errors, [])
        self.assertFalse(self.mmu.is_mmu_paused())
        self.assert_bypass_loaded()

    def test_a_single_color_file_prints_from_a_loaded_bypass(self):
        self.load_bypass()
        unloads = self.count_bypass_unloads()
        self.gcode(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0 '
            'TOOL_COLORS=ffffff TOOL_TEMPS=220 TOOL_MATERIALS=PLA FILAMENT_NAMES=a', settle=2.0)
        self.gcode('MMU_START_CHECK', settle=3.0)
        self.gcode('MMU_START_LOAD_INITIAL_TOOL', settle=3.0)
        self.assertEqual(self.hh.errors, [])
        self.assertEqual(len(unloads), 0)
        self.assertFalse(self.mmu.is_mmu_paused())
        self.assert_bypass_loaded()

    def test_print_end_keeps_a_loaded_bypass(self):
        self.load_bypass()
        self.gcode('SET_GCODE_VARIABLE MACRO=_MMU_SOFTWARE_VARS VARIABLE=unload_tool VALUE=True')
        self.gcode('MMU_END', settle=3.0)
        self.assert_bypass_loaded()

    def test_print_end_still_unloads_a_gate(self):
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.gcode('SET_GCODE_VARIABLE MACRO=_MMU_SOFTWARE_VARS VARIABLE=unload_tool VALUE=True')
        self.gcode('MMU_END', settle=5.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)


class TestBypassToolSafety(SlicerBypassCase):
    """Paths around a cut or unloaded bypass that leave the tool change flow"""

    def cut_bypass(self):
        """A bypass to gate change cuts the bypass; its end stays on the entry sensor"""
        self.load_bypass()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertTrue(self.mmu.bypass_stranded)
        self.hh.gcode.errors.clear()

    def pause_on_an_empty_bypass(self):
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.start_print()
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0)
        self.assertTrue(self.mmu.is_mmu_paused())
        self.hh.gcode.errors.clear()

    def count_calls(self, name):
        calls = []
        original = getattr(self.mmu, name)
        def counted(*args, **kwargs):
            calls.append(1)
            return original(*args, **kwargs)
        setattr(self.mmu, name, counted)
        return calls

    def run_tolerant(self, script, settle=3.0):
        """Runs a command whose error may be raised rather than logged"""
        try:
            self.gcode(script, settle=settle)
            return None
        except Exception as e:
            return str(e)

    def test_a_gate_never_loads_over_a_cut_bypass_after_another_gate_is_selected(self):
        self.cut_bypass()
        self.gcode('MMU_SELECT GATE=1', settle=3.0)
        self.assertEqual(self.mmu.gate_selected, 1)
        self.gcode('MMU_LOAD', settle=5.0)
        self.assertTrue(any('toolhead path' in e for e in self.hh.errors), self.hh.errors)
        self.assertNotEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def test_a_gate_never_loads_while_the_entry_sensor_sees_filament(self):
        self.gcode('MMU_SELECT GATE=2', settle=3.0)
        self.set_entry_sensor(True) # Something already fills the shared path
        self.gcode('MMU_LOAD', settle=5.0)
        self.assertTrue(any('toolhead path' in e for e in self.hh.errors), self.hh.errors)
        self.assertNotEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def test_a_gate_loads_once_a_cut_bypass_was_pulled_while_klipper_was_off(self):
        self.cut_bypass()
        self.gcode('MMU_SELECT GATE=1', settle=3.0)
        self.set_entry_sensor(False)
        self.gcode('MMU_LOAD', settle=5.0)
        self.assertEqual(self.hh.errors, [])
        self.assertFalse(self.mmu.bypass_stranded)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def test_recover_in_a_print_does_not_mark_the_bypass_loaded_from_the_sensor(self):
        self.pause_on_an_empty_bypass()
        self.set_entry_sensor(True) # Pushed past the sensor, maybe not to the gears
        self.gcode('MMU_RECOVER', settle=1.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_resume_needs_the_bypass_tool_change_even_if_it_was_marked_loaded(self):
        self.pause_on_an_empty_bypass()
        self.set_entry_sensor(True)
        self.mmu.set_filament_pos_state(FILAMENT_POS_LOADED, silent=True) # Any route but T4
        self.gcode('RESUME', settle=2.0)
        self.assertTrue(any("bypass isn't loaded" in e for e in self.hh.errors), self.hh.errors)
        self.assertTrue(self.mmu.is_mmu_paused())

        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0)
        self.assertEqual(self.hh.errors, [])
        self.assert_bypass_loaded()
        self.gcode('RESUME', settle=2.0)
        self.assertFalse(any("bypass isn't loaded" in e for e in self.hh.errors), self.hh.errors)

    def test_load_refuses_a_cut_bypass(self):
        self.cut_bypass()
        self.gcode('MMU_LOAD', settle=5.0)
        self.assertTrue(any('cut above the extruder gears' in e for e in self.hh.errors), self.hh.errors)
        self.assertNotEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def test_unload_does_not_cut_a_cut_bypass_again(self):
        self.cut_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_IN_EXTRUDER, silent=True) # As pause recovery leaves it
        unloads = self.count_calls('unload_sequence')
        self.gcode('MMU_UNLOAD', settle=5.0)
        self.assertEqual(len(unloads), 0, 'the cut bypass was cut again')
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_refeeding_a_pulled_bypass_clears_the_cut_state(self):
        self.cut_bypass()
        self.set_entry_sensor(False) # Pulled out
        self.hh.sensor('extruder').set(True) # Fed again: an insert event
        self.hh.settle(2.0)
        self.assertFalse(self.mmu.bypass_stranded)
        self.gcode('MMU_LOAD', settle=5.0)
        self.assertEqual(self.hh.errors, [])
        self.assert_bypass_loaded()

        # A later change to a gate cuts it normally instead of asking to pull good filament
        unloads = self.count_bypass_unloads()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertEqual(len(unloads), 1)
        self.assertTrue(any('Bypass unloaded' in e for e in self.hh.errors), self.hh.errors)

    def test_the_cut_bypass_is_restored_after_a_restart(self):
        self.cut_bypass()
        self.mmu.bypass_stranded = False
        self.mmu._load_persisted_state()
        self.assertTrue(self.mmu.bypass_stranded)

    def test_a_disabled_entry_sensor_stops_a_gate_to_bypass_change_before_the_gate_unloads(self):
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        check_sensor = self.mmu.sensor_manager.check_sensor
        self.mmu.sensor_manager.check_sensor = lambda name, *a, **k: None if name == 'extruder' else check_sensor(name, *a, **k)
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0)
        self.assertTrue(any('sensor is disabled' in e for e in self.hh.errors), self.hh.errors)
        self.assert_gate_loaded(0)

    def test_a_file_sliced_for_another_gate_count_is_refused(self):
        # 2 gates plus the bypass: its T2 was the bypass, but here T2 is gate 2
        err = self.run_tolerant(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0,2 '
            'TOOL_COLORS=ffffff,000000,ff0000 TOOL_TEMPS=220,220,240 '
            'TOOL_MATERIALS=PLA,PLA,PETG FILAMENT_NAMES=a,b,c')
        errors = self.hh.errors + ([err] if err else [])
        self.assertTrue(any('slicer_bypass_tool' in e for e in errors), errors)

    def test_a_file_sliced_for_the_gates_alone_is_accepted(self):
        err = self.run_tolerant(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0,3 '
            'TOOL_COLORS=ffffff,000000,000000,ff0000 TOOL_TEMPS=220,220,220,240 '
            'TOOL_MATERIALS=PLA,PLA,PLA,PETG FILAMENT_NAMES=a,b,c,d')
        self.assertIsNone(err)
        self.assertEqual(self.hh.errors, [])

    def test_a_four_tool_file_purges_from_the_bypass_at_the_worst_case(self):
        volumes = ','.join(str(100 + v) for v in range(16))
        self.gcode('MMU_SLICER_TOOL_MAP RESET=1 NUM_SLICER_TOOLS=4 PURGE_VOLUMES=%s' % volumes)
        pv = self.mmu.slicer_tool_map['purge_volumes']
        worst = max(row[0] for row in pv)
        self.assertGreater(worst, 0)

        # Through a real change: bypass (kept loaded from the last print) to gate 0
        results = []
        calc = self.mmu._calc_purge_volume
        def recorded(*args, **kwargs):
            r = calc(*args, **kwargs)
            results.append((args, r))
            return r
        self.mmu._calc_purge_volume = recorded
        self.load_bypass()
        self.mmu._set_last_tool(TOOL_GATE_BYPASS)
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.set_entry_sensor(False)
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.assert_gate_loaded(0)
        gate_loads = [r for args, r in results if args[:2] == (TOOL_GATE_BYPASS, 0)]
        self.assertTrue(gate_loads, results)
        self.assertEqual(gate_loads[-1][1], worst)

    def test_start_check_checks_gates_when_an_empty_bypass_is_selected(self):
        self.mmu.select_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.gcode(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0,1 '
            'TOOL_COLORS=ffffff,000000,000000,000000 TOOL_TEMPS=220,220,220,220 '
            'TOOL_MATERIALS=PLA,PLA,PLA,PLA FILAMENT_NAMES=a,b,c,d', settle=2.0)
        n = len(self.hh.gcode.executed)
        self.gcode('MMU_START_CHECK', settle=5.0)
        self.assertTrue(any(c.startswith('MMU_CHECK_GATE') for c in self.hh.gcode.executed[n:]),
                        self.hh.gcode.executed[n:])

    def test_the_slicer_temperature_is_used_when_the_bypass_heats_in_a_print(self):
        self.load_bypass()
        self.start_print() # As MMU_START_SETUP: the print starts, then the tool map is set
        self.gcode('MMU_SLICER_TOOL_MAP RESET=1 NUM_SLICER_TOOLS=5')
        self.gcode('MMU_SLICER_TOOL_MAP TOOL=4 MATERIAL=PETG TEMP=245')
        self.gcode('M104 S0')
        self.mmu._ensure_safe_extruder_temperature(wait=False)
        extruder = self.hh.printer.lookup_object(self.mmu.mmu_unit().extruder_name())
        self.assertEqual(extruder.heater.target_temp, 245)


if __name__ == '__main__':
    unittest.main()
