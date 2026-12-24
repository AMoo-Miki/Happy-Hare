# Happy Hare test harness - the bypass as a slicer tool (slicer_bypass_tool).
#
# Slicers only send T<n> numbered from 0, so with slicer_bypass_tool the tool one past the last
# gate (T4 on a 4-gate MMU) selects the bypass. Off by default, so nothing changes without it.
#
# Every change that involves the bypass is confirmed by a person (Resume, MMU_BYPASS_CLEAR or
# Load): the extruder entry sensor may veto a step but never approves one.
#
#   ./venv/bin/python -m unittest test.test_mmu_slicer_bypass_tool
#
# This file may be distributed under the terms of the GNU GPLv3 license.

import logging
import unittest
from unittest import mock

from test.hh import profiles, session

logging.getLogger().setLevel(logging.CRITICAL)

FILAMENT_POS_UNLOADED = 0
FILAMENT_POS_HOMED_ENTRY = 5
FILAMENT_POS_IN_EXTRUDER = 9
FILAMENT_POS_LOADED = 10
TOOL_GATE_BYPASS = -2
TIP_AT_GATE = -40.0
FORM_TIP_NONE = 0
FORM_TIP_SLICER = 1
FORM_TIP_STANDALONE = 2
PURGE_SLICER = 1
PURGE_STANDALONE = 2

PLUS4_BYPASS = profiles.QIDI_PLUS4.derive('qidi_plus4_slicer_bypass', syms={'PARAM_HAS_BYPASS': True})

ALL_FIVE_TOOLS = 'NUM_SLICER_TOOLS=5'


class SlicerBypassCase(unittest.TestCase):

    slicer_bypass_tool = 1
    extra_config = ''

    def setUp(self):
        self.hh = session(PLUS4_BYPASS)
        self.addCleanup(self.hh.close)
        self.hh.boot(calibrate=True)
        self.assertEqual(self.hh.errors, [], 'bootup was not clean')
        self.mmu = self.hh.mmu
        self.gcode('MMU_TEST_CONFIG slicer_bypass_tool=%d bypass_autoload=0 %s' % (self.slicer_bypass_tool, self.extra_config))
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
        return self.count_calls('_unload_bypass')

    def count_calls(self, name):
        calls = []
        original = getattr(self.mmu, name)
        def counted(*args, **kwargs):
            calls.append(1)
            return original(*args, **kwargs)
        setattr(self.mmu, name, counted)
        return calls

    def start_print(self):
        self.hh.printer.lookup_object('print_stats').set_state('printing')
        self.gcode('MMU_PRINT_START', settle=1.0)
        self.assertTrue(self.mmu.is_printing())

    def slicer_map(self, bypass_temp=245, gate_temp=210):
        """As MMU_START_SETUP does after the print starts, for a file whose tool list is known to have several tools"""
        self.gcode('MMU_SLICER_TOOL_MAP RESET=1 %s SINGLE_TOOL_FILE=0' % ALL_FIVE_TOOLS)
        for tool in range(4):
            self.gcode('MMU_SLICER_TOOL_MAP TOOL=%d MATERIAL=PLA TEMP=%d' % (tool, gate_temp))
        self.gcode('MMU_SLICER_TOOL_MAP TOOL=4 MATERIAL=PETG TEMP=%d' % bypass_temp)

    def print_on_gate(self, gate=0, **temps):
        """A print is running with this gate loaded"""
        self.gcode('MMU_CHANGE_TOOL TOOL=%d' % gate, settle=5.0)
        self.assert_gate_loaded(gate)
        self.start_print()
        self.slicer_map(**temps)
        self.hh.gcode.errors.clear()

    def print_on_bypass(self, **temps):
        """A print is running with the bypass loaded (as a person fed it, then a load sequence ran)"""
        self.load_bypass()
        self.start_print()
        self.slicer_map(**temps)
        self.hh.gcode.errors.clear()

    def resume(self, settle=3.0):
        self.hh.gcode.errors.clear()
        self.gcode('RESUME', settle=settle)

    def error_text(self):
        return '\n'.join(self.hh.errors)

    def heater_target(self):
        return self.hh.printer.lookup_object(self.mmu.mmu_unit().extruder_name()).heater.target_temp

    def assert_error(self, text):
        self.assertIn(text, self.error_text())

    def assert_gate_loaded(self, gate):
        self.assertEqual(self.mmu.gate_selected, gate)
        self.assertEqual(self.mmu.tool_selected, gate)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def assert_bypass_loaded(self):
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)
        self.assertEqual(self.mmu.tool_selected, TOOL_GATE_BYPASS)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def assert_paused(self, pending=None):
        self.assertTrue(self.mmu.is_mmu_paused(), self.error_text())
        if pending is not None:
            self.assertEqual(self.mmu.bypass_pending_tool, pending)

    def assert_running(self):
        self.assertFalse(self.mmu.is_mmu_paused(), self.error_text())
        self.assertEqual(self.mmu.bypass_pending_tool, -1)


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

    def test_none_of_the_handshake_state_is_ever_set(self):
        self.load_bypass()
        self.assertFalse(self.mmu.bypass_path_unverified)
        self.assertEqual(self.mmu.bypass_pending_tool, -1)
        self.assertIsNone(self.mmu.var_manager.get('mmu_state_bypass_path_unverified', None))

    def test_the_guards_do_nothing(self):
        self.load_bypass()
        self.mmu.set_filament_pos_state(0, silent=True)
        self.set_entry_sensor(False)
        self.mmu.guard_load_sequence(True)           # An empty bypass is not refused
        self.mmu.check_gate_load_allowed(sensor_veto=True)
        self.assertFalse(self.mmu.bypass_path_unverified)

    def test_mmu_bypass_clear_has_nothing_to_confirm(self):
        self.gcode('MMU_BYPASS_CLEAR')
        self.assertEqual(self.hh.errors, [])

    def test_recover_from_the_entry_sensor_alone_does_not_claim_a_load(self):
        # Only filament at the entry sensor: it can't show that the nozzle was reached
        self.load_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.gcode('MMU_RECOVER', settle=1.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_recover_does_not_change_another_gate_when_the_bypass_is_selected(self):
        # The bypass is gate -2, and gate_status[-2] is gate 2 on a 4-gate unit. (set_gate_status() already ignores a
        # negative gate, so this only guards recovery from ever reading or writing another gate's status)
        self.load_bypass()
        self.mmu.sensor_manager.check_any_sensors_in_path = lambda *a, **k: True # Filament is seen, so gate status is "corrected"
        for status in (0, -1): # GATE_EMPTY, GATE_UNKNOWN
            self.mmu.gate_maps.set_gate_status(2, status)
            before = list(self.mmu.gate_status)
            self.mmu.recover_filament_pos()
            self.assertEqual(list(self.mmu.gate_status), before, 'gate 2 was changed by recovering the bypass')

    def test_gear_moves_with_allow_bypass_are_not_refused_by_the_option(self):
        self.load_bypass()
        mark = len(self.hh.console)
        self.gcode('MMU_TEST_MOVE MOVE=20 ALLOW_BYPASS=1')
        self.assertEqual(self.hh.errors, [])
        self.assertTrue(any('Moved 20.00mm' in line for line in self.hh.console[mark:]), 'the gear did not move')

    def help_text(self):
        mark = len(self.hh.console)
        self.gcode('MMU_HELP')
        return '\n'.join(self.hh.console[mark:])

    def test_mmu_bypass_clear_is_not_in_the_help_while_the_option_is_off(self):
        self.assertNotIn('MMU_BYPASS_CLEAR', self.help_text())

    def test_recovering_with_the_bypass_selected_never_indexes_the_gate_status_with_it(self):
        # The bypass is gate -2: it reads another gate's status, and fails outright on an MMU with a single gate
        class NoNegativeIndex(list):
            def __getitem__(self, index):
                if isinstance(index, int) and index < 0:
                    raise IndexError('gate_status[%d]' % index)
                return super().__getitem__(index)
        self.mmu.select_bypass()
        self.mmu.gate_maps.gate_status = NoNegativeIndex(self.mmu.gate_maps.gate_status)
        self.mmu.sensor_manager.check_any_sensors_in_path = lambda *a, **k: True # Filament is detected
        self.mmu.recover_filament_pos(can_heat=False, silent=True)


class TestBypassTool(SlicerBypassCase):

    def test_mmu_bypass_clear_is_in_the_help_while_the_option_is_on(self):
        mark = len(self.hh.console)
        self.gcode('MMU_HELP')
        self.assertIn('MMU_BYPASS_CLEAR', '\n'.join(self.hh.console[mark:]))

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
        self.assert_error('Bypass is empty')
        self.assert_error('run T4 (or press Load) again')
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_bypass_already_loaded_is_a_no_op(self):
        self.load_bypass()
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=2.0)
        self.assertEqual(self.hh.errors, [])
        self.assert_bypass_loaded()

    def test_t4_out_of_a_print_loads_the_bypass_the_person_fed(self):
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.feed_bypass_when_selected()
        self.gcode('T4', settle=5.0)
        self.assertEqual(self.hh.errors, [])
        self.assert_bypass_loaded()
        self.assertTrue(self.mmu.bypass_path_unverified)

    def test_bypass_to_gate_out_of_a_print_unloads_once_then_waits_for_the_person(self):
        self.load_bypass()
        unloads = self.count_bypass_unloads()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertEqual(len(unloads), 1)
        self.assert_error('Pull the bypass filament all the way out of the toolhead, then run MMU_BYPASS_CLEAR and T1 again')
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

        # Pulled out but not confirmed: still refused, and never cut again
        self.set_entry_sensor(False)
        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_error('MMU_BYPASS_CLEAR')
        self.assertEqual(len(unloads), 1)
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)

        # A person's confirmation lets the gate load
        self.gcode('MMU_BYPASS_CLEAR')
        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertEqual(self.hh.errors, [])
        self.assertEqual(len(unloads), 1, 'the pulled bypass was cut again')
        self.assert_gate_loaded(1)

    def test_a_gate_never_loads_while_bypass_filament_still_fills_the_path(self):
        self.load_bypass()
        unloads = self.count_bypass_unloads()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertEqual(len(unloads), 1)

        # Run again without pulling the filament: refused, with no motion and no second cut
        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_error('MMU_BYPASS_CLEAR')
        self.assertEqual(len(unloads), 1)
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)

    def test_after_pause_recovery_the_bypass_is_not_cut_again(self):
        # Recovery used to leave the bypass IN_EXTRUDER: it is never cut again. The gears release what the sensor
        # still sees (no cut) and the path stays unverified until a person confirms it
        self.load_bypass()
        unloads = self.count_bypass_unloads()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.mmu.set_filament_pos_state(FILAMENT_POS_IN_EXTRUDER, silent=True)

        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_error('MMU_BYPASS_CLEAR')
        self.assertEqual(len(unloads), 1)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)
        self.assertTrue(self.mmu.bypass_path_unverified)

        self.set_entry_sensor(False)
        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_error('MMU_BYPASS_CLEAR')
        self.assertEqual(len(unloads), 1)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_recover_does_not_mark_an_unloaded_bypass_loaded(self):
        self.load_bypass()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.gcode('MMU_RECOVER', settle=1.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_a_disabled_entry_sensor_stops_before_any_motion(self):
        self.load_bypass()
        unloads = self.count_bypass_unloads()
        check_sensor = self.mmu.sensor_manager.check_sensor
        self.mmu.sensor_manager.check_sensor = lambda name, *a, **k: None if name == 'extruder' else check_sensor(name, *a, **k)
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_error('sensor is disabled')
        self.assertEqual(len(unloads), 0)
        self.assert_bypass_loaded()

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

    def test_the_slicer_temperature_beats_the_bypass_filaments_own(self):
        self.gcode('MMU_SLICER_TOOL_MAP RESET=1 NUM_SLICER_TOOLS=5')
        self.gcode('MMU_SLICER_TOOL_MAP TOOL=4 MATERIAL=PETG TEMP=245')
        self.gcode('MMU_SELECT_BYPASS')
        heater = self.hh.printer.lookup_object('extruder').get_heater()
        for printing in (False, True):
            with self.subTest(printing=printing), mock.patch.object(self.mmu, 'is_printing', lambda *a, **k: printing):
                self.mmu.bypass_filament = {'temperature': 200}
                self.mmu._set_extruder_temperature(0)
                self.mmu._ensure_safe_extruder_temperature(wait=False)
                self.assertEqual(heater.target_temp, 245)

    def test_testing_the_cut_on_the_bypass_never_moves_the_gear(self):
        # The gear holds a gate's filament, not the bypass's
        self.load_bypass()
        moves = []
        real = self.mmu.move_filament

        def spy(trace, dist, *args, **kwargs):
            moves.append((trace, dist, kwargs.get('motor', 'gear')))
            return real(trace, dist, *args, **kwargs)
        with mock.patch.object(self.mmu, 'move_filament', spy):
            self.gcode('MMU_TEST_FORM_TIP')
        self.assertEqual([m for m in moves if 'gear' in m[2]], [])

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

    def test_print_start_with_the_bypass_as_initial_tool_pauses_for_the_person(self):
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.gcode(
            'MMU_START_SETUP INITIAL_TOOL=4 REFERENCED_TOOLS=0,4 '
            'TOOL_COLORS=ffffff,000000,000000,000000,ff0000 TOOL_TEMPS=220,220,220,220,240 '
            'TOOL_MATERIALS=PLA,PLA,PLA,PLA,PETG FILAMENT_NAMES=a,b,c,d,e', settle=2.0)
        self.gcode('MMU_START_CHECK', settle=5.0)
        self.gcode('MMU_START_LOAD_INITIAL_TOOL', settle=5.0)
        self.assert_error('Feed the bypass filament down until the extruder gears grip it, then press Resume')
        self.assert_paused(pending=4)
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)

        # The initial tool is a standalone change (its tip and purge are the MMU's): Resume does the same
        self.set_entry_sensor(True)
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assert_bypass_loaded()
        self.assert_running()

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


class TestHandshakeInAPrint(SlicerBypassCase):
    """Every in-print change that involves the bypass pauses for a person, and Resume finishes exactly that change"""

    def test_gate_to_bypass_to_gate_with_resume_completing_each_step(self):
        self.print_on_gate(0)
        unloads = self.count_bypass_unloads()

        # Gate -> bypass: the gate is unloaded by the machine, then the person feeds the bypass
        self.gcode('T4', settle=5.0)
        self.assert_error('Feed the bypass filament down until the extruder gears grip it, then press Resume')
        self.assert_paused(pending=4)
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)
        self.assertTrue(self.mmu.bypass_path_unverified)

        # Resume without feeding is vetoed by the sensor: still paused, still pending
        self.resume()
        self.assert_error('Feed the bypass filament')
        self.assert_paused(pending=4)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

        self.set_entry_sensor(True)
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assert_bypass_loaded()
        self.assert_running()
        self.assertTrue(self.mmu.bypass_path_unverified, 'a loaded bypass is never "verified clear"')

        # Bypass -> gate: separated from the nozzle once, then the person pulls it out
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_error('Pull the bypass filament all the way out of the toolhead, then press Resume')
        self.assertEqual(len(unloads), 1)
        self.assert_paused(pending=1)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

        # Resume without pulling is vetoed: no second cut, nothing confirmed
        self.resume()
        self.assert_error('still in the toolhead')
        self.assert_paused(pending=1)
        self.assertEqual(len(unloads), 1)
        self.assertTrue(self.mmu.bypass_path_unverified)
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)

        self.set_entry_sensor(False)
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assert_gate_loaded(1)
        self.assert_running()
        self.assertFalse(self.mmu.bypass_path_unverified)
        self.assertEqual(len(unloads), 1)

    def test_t1_typed_in_a_pause_sets_the_pending_tool_instead_of_loading(self):
        self.print_on_gate(0)
        self.gcode('T4', settle=5.0)
        self.assert_paused(pending=4)
        loads = self.count_calls('load_sequence')

        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=3.0)
        self.assert_error('Pull out any bypass filament you can reach')
        self.assert_paused(pending=1)
        self.assertEqual(loads, [])
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)

        # And back: a person's T4 replaces it again
        self.gcode('T4', settle=3.0)
        self.assert_paused(pending=4)
        self.assertEqual(loads, [])

    def test_a_bypass_that_is_not_loaded_is_not_cut_for_a_gate(self):
        self.print_on_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        unloads = self.count_bypass_unloads()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertEqual(len(unloads), 0)
        self.assert_error('Pull out any bypass filament you can reach. A short end inside the toolhead is pushed out through the nozzle on Resume')
        self.assert_paused(pending=1)

    def test_a_gate_to_gate_change_in_a_print_is_unchanged(self):
        self.print_on_gate(0)
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertEqual(self.hh.errors, [])
        self.assert_gate_loaded(1)
        self.assert_running()

    def test_a_gate_to_gate_change_typed_in_a_pause_is_unchanged(self):
        self.print_on_gate(0)
        self.mmu.handle_mmu_error(__import__('extras.mmu.mmu_utils', fromlist=['MmuError']).MmuError('some other problem'))
        self.assertTrue(self.mmu.is_mmu_paused())
        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertEqual(self.mmu.bypass_pending_tool, -1)
        self.assert_gate_loaded(1)

    def test_screen_load_of_the_bypass_in_a_pause_that_waits_for_a_gate_ends_on_the_gate(self):
        self.print_on_bypass()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_paused(pending=1)

        # The person presses Load (the bypass is fed again) instead of pulling it out
        self.gcode('MMU_LOAD', settle=5.0)
        self.assert_bypass_loaded()
        self.resume()
        self.assert_error('still in the toolhead')
        self.assert_paused(pending=1)

        # They press Unload and pull it out: Resume now ends on the gate, not the bypass
        self.hh.gcode.errors.clear()
        self.gcode('MMU_UNLOAD', settle=5.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)
        self.set_entry_sensor(False)
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assert_gate_loaded(1)
        self.assert_running()

    def test_screen_load_of_the_bypass_while_it_is_pending_just_ends_the_pause(self):
        self.print_on_gate(0)
        self.gcode('T4', settle=5.0)
        self.set_entry_sensor(True)
        self.gcode('MMU_LOAD', settle=5.0) # The person's own load, with its own purge
        self.assert_bypass_loaded()
        loads = self.count_calls('load_sequence')
        self.resume()
        self.assertEqual(loads, [], 'the bypass was loaded twice')
        self.assert_bypass_loaded()
        self.assert_running()

    def test_the_bypass_load_in_resume_uses_the_slicers_bypass_temperature(self):
        self.print_on_gate(0, bypass_temp=245, gate_temp=210)
        self.gcode('T4', settle=5.0)
        self.set_entry_sensor(True)
        targets = []
        load_sequence = self.mmu.load_sequence
        def recorded(*args, **kwargs):
            targets.append(self.heater_target())
            return load_sequence(*args, **kwargs)
        self.mmu.load_sequence = recorded
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assertEqual(targets, [245])
        self.assertEqual(self.heater_target(), 245)

    def test_a_failed_bypass_load_in_resume_keeps_the_pause_and_leaves_the_bypass_unloaded(self):
        self.print_on_gate(0)
        self.gcode('T4', settle=5.0)
        self.set_entry_sensor(True)
        from extras.mmu.mmu_utils import MmuError
        load_sequence = self.mmu.load_sequence
        def failing(*args, **kwargs):
            raise MmuError('load failed')
        self.mmu.load_sequence = failing
        self.resume()
        self.assert_error('load failed')
        self.assert_paused(pending=4)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)
        self.assertTrue(self.mmu.is_mmu_paused_and_locked(), 'the pause must be locked again')

        # Resume retries the same change
        self.mmu.load_sequence = load_sequence
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assert_bypass_loaded()

    def test_a_failed_resume_locks_the_pause_again_and_rearms_the_heater_timer(self):
        self.print_on_gate(0)
        self.gcode('T4', settle=5.0)
        self.assertTrue(self.mmu.is_mmu_paused_and_locked())
        self.resume() # The sensor vetoes
        self.assertTrue(self.mmu.is_mmu_paused_and_locked())
        timer = self.mmu.hotend_off_timer
        self.assertNotEqual(timer.waketime, self.hh.reactor.NEVER, 'the heater-off timer was not armed again')

    def test_the_pending_change_remembers_the_tip_and_purge_modes_of_the_original(self):
        self.gcode('MMU_TEST_CONFIG force_form_tip_standalone=0 force_purge_standalone=0') # The profile's own are standalone
        self.print_on_gate(0)
        self.gcode('T4', settle=5.0)
        pending = self.mmu._bypass_pending
        self.assertEqual((pending['form_tip'], pending['purge']), (FORM_TIP_SLICER, PURGE_SLICER))

        self.resume()
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.hh.gcode.errors.clear()
        self.mmu.clear_bypass_pending()
        self.gcode('MMU_CHANGE_TOOL TOOL=4 STANDALONE=1 RESTORE=0', settle=5.0)
        pending = self.mmu._bypass_pending
        self.assertEqual((pending['form_tip'], pending['purge']), (FORM_TIP_STANDALONE, PURGE_STANDALONE))

    def test_resume_without_a_pending_tool_on_an_unloaded_bypass_waits_for_the_bypass(self):
        self.print_on_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.mmu.handle_mmu_error(__import__('extras.mmu.mmu_utils', fromlist=['MmuError']).MmuError('some other problem'))
        self.set_entry_sensor(False)
        self.resume()
        self.assert_error('Feed the bypass filament')
        self.assert_paused()
        self.set_entry_sensor(True)
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assert_bypass_loaded()
        self.assert_running()

    def test_a_single_color_file_on_an_unloaded_bypass_waits_for_the_bypass_not_the_gate(self):
        self.mmu.select_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.start_print()
        self.gcode('MMU_SLICER_TOOL_MAP RESET=1 NUM_SLICER_TOOLS=1 INITIAL_TOOL=0 SINGLE_TOOL_FILE=1') # As MMU_START_SETUP does for a file with one real tool
        self.gcode('MMU_SLICER_TOOL_MAP TOOL=0 MATERIAL=PLA TEMP=215')
        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.assert_error('Feed the bypass filament')
        self.assert_paused(pending=4)
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)

        self.set_entry_sensor(True)
        self.resume()
        self.assert_bypass_loaded()
        self.assertEqual(self.heater_target(), 215, 'the single tool\'s own temperature')

    def test_a_disabled_entry_sensor_refuses_before_the_gate_unloads(self):
        self.print_on_gate(0)
        check_sensor = self.mmu.sensor_manager.check_sensor
        self.mmu.sensor_manager.check_sensor = lambda name, *a, **k: None if name == 'extruder' else check_sensor(name, *a, **k)
        self.gcode('T4', settle=5.0)
        self.assert_error('sensor is disabled')
        self.assert_gate_loaded(0)

    def test_a_disabled_entry_sensor_refuses_resume(self):
        self.print_on_gate(0)
        self.gcode('T4', settle=5.0)
        check_sensor = self.mmu.sensor_manager.check_sensor
        self.mmu.sensor_manager.check_sensor = lambda name, *a, **k: None if name == 'extruder' else check_sensor(name, *a, **k)
        self.resume()
        self.assert_error('sensor is disabled')
        self.assert_paused(pending=4)

    def test_the_pending_tool_is_reset_at_print_start_and_end(self):
        self.print_on_gate(0)
        self.gcode('T4', settle=5.0)
        self.assert_paused(pending=4)
        self.mmu.psm.on_print_end('cancelled')
        self.assertEqual(self.mmu.bypass_pending_tool, -1)

        self.mmu.set_bypass_pending(4, FORM_TIP_SLICER, PURGE_SLICER)
        self.hh.printer.lookup_object('print_stats').set_state('printing')
        self.gcode('MMU_PRINT_START', settle=1.0)
        self.assertEqual(self.mmu.bypass_pending_tool, -1)


class TestBypassRunout(SlicerBypassCase):

    extra_config = 'bypass_runout=1'

    def save_pause_state(self):
        # A sensor pause only sends the pause command: this fake's PAUSE (which saves PAUSE_STATE) never runs
        self.gcode('SAVE_GCODE_STATE NAME=PAUSE_STATE')

    def test_a_bypass_runout_pauses_and_resume_reloads_the_bypass(self):
        self.print_on_bypass()
        self.hh.sensor('extruder').set(False)
        self.hh.settle(3.0)
        self.assert_error('Bypass filament ran out')
        self.assert_paused(pending=4)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)
        self.save_pause_state()

        self.resume() # Nothing fed: vetoed
        self.assert_error('Feed the bypass filament')
        self.assert_paused(pending=4)

        self.hh.sensor('extruder').set(True)
        self.hh.settle(1.0)
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assert_bypass_loaded()
        self.assert_running()

    def test_a_gates_t_command_replaces_the_pending_bypass_after_a_runout(self):
        self.print_on_bypass()
        self.hh.sensor('extruder').set(False)
        self.hh.settle(3.0)
        self.assert_paused(pending=4)
        self.save_pause_state()
        self.gcode('MMU_CHANGE_TOOL TOOL=2', settle=3.0)
        self.assert_paused(pending=2)
        self.set_entry_sensor(False)
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assert_gate_loaded(2)

    def test_pulling_the_bypass_out_in_a_pause_does_not_resume_the_print(self):
        self.print_on_bypass()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_paused(pending=1)
        self.assertTrue(self.mmu.pause_resume.is_paused)
        n = len(self.hh.gcode.executed)
        self.mmu._enable_filament_monitoring() # Monitoring is off in a pause, but anything that re-arms it (a load or unload) must not matter
        self.hh.sensor('extruder').set(False) # Pulled out: a runout event on the entry sensor
        self.hh.settle(3.0)
        self.assertTrue(any('__MMU_SENSOR_RUNOUT' in c for c in self.hh.gcode.executed[n:]), 'the runout handler never ran: the test is vacuous')
        self.assertTrue(self.mmu.pause_resume.is_paused, 'a runout handler resumed the print without Resume')
        self.assert_paused(pending=1)
        self.hh.sensor('extruder').set(True) # And fed again
        self.hh.settle(3.0)
        self.assertTrue(self.mmu.pause_resume.is_paused)

    def test_a_late_runout_event_in_a_pause_neither_resumes_the_print_nor_replaces_the_pending_tool(self):
        # A runout event raised just before the pause, delivered while it waits for a person
        self.print_on_bypass()
        raised = self.hh.reactor.monotonic()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_paused(pending=1)
        self.set_entry_sensor(False)
        for event in (raised, self.hh.reactor.monotonic()):
            self.gcode('__MMU_SENSOR_RUNOUT SENSOR=extruder EVENTTIME=%f' % event, settle=2.0)
            self.assertTrue(self.mmu.pause_resume.is_paused, 'a runout handler resumed the print without Resume')
            self.assert_paused(pending=1)


class TestUnverifiedState(SlicerBypassCase):
    """bypass_path_unverified: set by selecting or loading the bypass, cleared only by a person"""

    def test_selecting_the_bypass_sets_it_by_every_route(self):
        for select in (
            lambda: self.mmu.select_bypass(),
            lambda: self.gcode('MMU_RECOVER BYPASS=1', settle=1.0),
            lambda: self.gcode('MMU_SELECT_BYPASS', settle=1.0),
        ):
            self.mmu.set_bypass_path_unverified(False)
            self.gcode('MMU_SELECT GATE=1')
            self.assertFalse(self.mmu.bypass_path_unverified)
            select()
            self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)
            self.assertTrue(self.mmu.bypass_path_unverified)

    def test_every_bypass_load_attempt_sets_it(self):
        self.mmu.select_bypass()
        self.mmu.set_bypass_path_unverified(False)
        self.gcode('MMU_LOAD', settle=2.0) # Refused: nothing fed. It was still an attempt
        self.assertTrue(self.mmu.bypass_path_unverified)

    def test_turning_the_option_on_while_the_bypass_is_selected_sets_it(self):
        self.gcode('MMU_TEST_CONFIG slicer_bypass_tool=0')
        self.mmu.select_bypass()
        self.assertFalse(self.mmu.bypass_path_unverified)
        self.gcode('MMU_TEST_CONFIG slicer_bypass_tool=1')
        self.assertTrue(self.mmu.bypass_path_unverified)

    def test_it_survives_a_restart_a_reinit_and_mmu_reset(self):
        self.mmu.select_bypass()
        self.assertTrue(self.mmu.var_manager.get('mmu_state_bypass_path_unverified', None))
        self.gcode('MMU_SELECT GATE=1') # Selecting a gate never clears it
        self.assertTrue(self.mmu.bypass_path_unverified)

        self.mmu.bypass_path_unverified = False
        self.mmu._load_persisted_state() # Klipper restart
        self.assertTrue(self.mmu.bypass_path_unverified)

        self.mmu.reinit()
        self.assertTrue(self.mmu.bypass_path_unverified)

        self.gcode('MMU_RESET CONFIRM=1', settle=1.0)
        self.assertTrue(self.mmu.bypass_path_unverified)

    def test_a_restart_with_the_bypass_selected_sets_it(self):
        self.mmu.select_bypass()
        self.mmu.set_bypass_path_unverified(False)
        self.mmu.var_manager.set('mmu_state_gate_selected', TOOL_GATE_BYPASS, write=True)
        self.mmu.reinit()
        self.mmu._load_persisted_state()
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)
        self.assertTrue(self.mmu.bypass_path_unverified)

    def test_an_insert_event_does_not_clear_it(self):
        self.mmu.select_bypass()
        self.set_entry_sensor(False)
        self.hh.sensor('extruder').set(True) # Fed: an insert event
        self.hh.settle(2.0)
        self.assertTrue(self.mmu.bypass_path_unverified)

    def test_recover_never_infers_a_loaded_bypass_from_sensors(self):
        self.mmu.select_bypass()
        self.set_entry_sensor(True)
        self.gcode('MMU_RECOVER', settle=1.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)
        self.gcode('MMU_RECOVER BYPASS=1', settle=1.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_recover_loaded_is_honoured_but_never_clears_it(self):
        self.mmu.select_bypass()
        self.set_entry_sensor(False)
        self.gcode('MMU_RECOVER LOADED=1', settle=1.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)
        self.assertTrue(self.mmu.bypass_path_unverified)

        self.gcode('MMU_RECOVER TOOL=1 LOADED=1', settle=1.0)
        self.assertTrue(self.mmu.bypass_path_unverified)
        self.gcode('MMU_RECOVER LOADED=0', settle=1.0)
        self.assertTrue(self.mmu.bypass_path_unverified)

    def test_unloading_the_bypass_never_clears_it(self):
        self.load_bypass()
        unload_sequence = self.count_calls('unload_sequence')
        self.gcode('MMU_UNLOAD', settle=5.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)
        self.assertTrue(self.mmu.bypass_path_unverified)
        self.assertEqual(len(unload_sequence), 1)

        # An unloaded bypass is never cut again: with its end still at the sensor the extruder only releases it
        tips = []
        unload = self.mmu.unload_sequence
        def recorded(*args, **kwargs):
            tips.append(kwargs.get('form_tip'))
            return unload(*args, **kwargs)
        self.mmu.unload_sequence = recorded
        self.gcode('MMU_UNLOAD', settle=5.0)
        self.assertEqual(tips, [0])
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)
        self.set_entry_sensor(False)
        self.gcode('MMU_UNLOAD', settle=2.0)
        self.assertEqual(tips, [0], 'nothing at the sensor: nothing to release')

    def test_mmu_load_on_an_empty_bypass_is_refused(self):
        self.mmu.select_bypass()
        self.set_entry_sensor(False)
        self.gcode('MMU_LOAD', settle=3.0)
        self.assert_error('Bypass is empty')
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_mmu_load_on_a_disabled_sensor_is_refused(self):
        self.mmu.select_bypass()
        check_sensor = self.mmu.sensor_manager.check_sensor
        self.mmu.sensor_manager.check_sensor = lambda name, *a, **k: None if name == 'extruder' else check_sensor(name, *a, **k)
        self.gcode('MMU_LOAD', settle=3.0)
        self.assert_error('sensor is disabled')
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_a_failed_mmu_load_leaves_the_bypass_unloaded_not_unknown(self):
        from extras.mmu.mmu_utils import MmuError
        self.mmu.select_bypass()
        self.set_entry_sensor(True)
        def failing(*args, **kwargs):
            raise MmuError('load failed')
        self.mmu.load_sequence = failing
        self.gcode('MMU_LOAD', settle=3.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_the_load_the_person_asks_for_is_the_feed_confirmation(self):
        self.mmu.select_bypass()
        self.set_entry_sensor(True)
        self.gcode('MMU_LOAD', settle=5.0)
        self.assertEqual(self.hh.errors, [])
        self.assert_bypass_loaded()

    def test_a_bypass_is_not_loaded_directly_while_printing(self):
        self.print_on_gate(0)
        self.gcode('T4', settle=5.0)
        self.set_entry_sensor(True)
        self.hh.printer.lookup_object('print_stats').set_state('printing')
        self.mmu.psm.set_print_state('printing', call_macro=False)
        self.mmu.pause_resume.is_paused = False # Printing, not paused by Klipper either
        self.assertTrue(self.mmu.actively_printing())
        self.gcode('MMU_LOAD', settle=3.0)
        self.assert_error('Pause the print before loading the bypass')
        self.assertNotEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    # ---- V7: only LOADED or UNLOADED

    def test_a_restart_never_makes_the_bypass_loaded_from_a_sensor(self):
        self.mmu.select_bypass()
        self.set_entry_sensor(True)
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED)
        self.mmu.var_manager.set('mmu_state_gate_selected', TOOL_GATE_BYPASS, write=True)
        self.mmu.reinit()
        self.mmu._load_persisted_state()
        self.mmu.var_manager.set('mmu_state_filament_pos', FILAMENT_POS_UNLOADED, write=True)
        self.mmu.filament_pos = FILAMENT_POS_UNLOADED
        self.mmu.recover_filament_pos(can_heat=False, silent=True)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_a_loaded_bypass_whose_filament_left_is_unloaded_after_a_recovery(self):
        self.load_bypass()
        self.set_entry_sensor(False)
        self.mmu.recover_filament_pos(can_heat=False, silent=True)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_a_toolhead_sensor_never_makes_a_paused_bypass_loaded(self):
        self.print_on_gate(0)
        self.gcode('T4', settle=5.0)
        check_sensor = self.mmu.sensor_manager.check_sensor
        self.mmu.sensor_manager.check_sensor = lambda name, *a, **k: True if name == 'toolhead' else check_sensor(name, *a, **k)
        self.resume() # Nothing fed
        self.assert_error('Feed the bypass filament')
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)
        self.assert_paused(pending=4)


class TestRestartWithTheBypass(unittest.TestCase):
    """A restart never makes the bypass LOADED from a sensor, and never forgets that it needs confirming"""

    PROFILE = profiles.QIDI_PLUS4.derive('qidi_plus4_slicer_bypass_on', syms={
        'PARAM_HAS_BYPASS': True, 'PARAM_SLICER_BYPASS_TOOL': 1, 'PARAM_BYPASS_RUNOUT': 1})

    def boot(self, vars_file=None, filament_at_entry=False):
        hh = session(self.PROFILE)
        if vars_file is not None:
            hh._mmu_vars_copy = lambda: vars_file   # The previous session's mmu_vars.cfg

        def cover_entry_sensor():
            with hh.quiet_sensors():
                hh.sensor('extruder').set(True)

        hh.boot(calibrate=True, pre_bootup=cover_entry_sensor if filament_at_entry else None)
        self.addCleanup(hh.close)
        self.assertEqual(hh.errors, [], 'bootup was not clean')
        return hh

    def restart_with_bypass(self, filament_pos, filament_at_entry, unverified=None):
        hh = self.boot()
        self.assertEqual(hh.mmu.p.slicer_bypass_tool, 1, 'the profile did not turn the option on: the test is vacuous')
        hh.mmu.select_bypass()
        hh.mmu.set_filament_pos_state(FILAMENT_POS_LOADED, silent=True)
        hh.mmu.set_filament_pos_state(filament_pos, silent=True) # A change, so it is saved
        if unverified is not None:
            hh.mmu.set_bypass_path_unverified(unverified)
        hh.settle(1.0)
        return self.boot(hh.save_variables.filename, filament_at_entry=filament_at_entry)

    def test_an_unloaded_bypass_with_filament_at_the_sensor_stays_unloaded(self):
        hh = self.restart_with_bypass(FILAMENT_POS_UNLOADED, filament_at_entry=True)
        self.assertEqual(hh.mmu.gate_selected, TOOL_GATE_BYPASS)
        self.assertEqual(hh.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_a_loaded_bypass_stays_loaded_only_while_its_filament_is_at_the_sensor(self):
        hh = self.restart_with_bypass(FILAMENT_POS_LOADED, filament_at_entry=True)
        self.assertEqual(hh.mmu.filament_pos, FILAMENT_POS_LOADED)
        hh = self.restart_with_bypass(FILAMENT_POS_LOADED, filament_at_entry=False)
        self.assertEqual(hh.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_a_restart_with_the_bypass_selected_is_unverified_again_even_if_confirmed_before(self):
        hh = self.restart_with_bypass(FILAMENT_POS_UNLOADED, filament_at_entry=False, unverified=False)
        self.assertEqual(hh.mmu.gate_selected, TOOL_GATE_BYPASS)
        self.assertTrue(hh.mmu.bypass_path_unverified)

    def test_a_restart_remembers_it_with_a_gate_selected(self):
        hh = self.boot()
        hh.mmu.select_bypass()
        hh.run_gcode('MMU_SELECT GATE=1')
        self.assertTrue(hh.mmu.bypass_path_unverified)
        hh.settle(1.0)
        hh = self.boot(hh.save_variables.filename)
        self.assertEqual(hh.mmu.gate_selected, 1)
        self.assertTrue(hh.mmu.bypass_path_unverified)

    def test_a_first_start_with_the_option_on_and_a_gate_selected_asks_nothing(self):
        hh = self.boot()
        self.assertNotIn(hh.mmu.gate_selected, (-1, TOOL_GATE_BYPASS))
        self.assertFalse(hh.mmu.bypass_path_unverified)
        self.assertFalse(hh.mmu.bypass_flush_owed)

    def test_nothing_saved_is_unverified_only_when_the_bypass_is_the_selection(self):
        hh = self.boot()
        mmu = hh.mmu
        for gate, expected in ((0, False), (3, False), (TOOL_GATE_BYPASS, True), (-1, False)):
            mmu.gate_selected = gate
            self.assertEqual(mmu._bypass_flag_default(), expected, gate)

    def test_a_first_start_with_the_option_off_saves_and_sets_nothing(self):
        hh = session(PLUS4_BYPASS)
        self.addCleanup(hh.close)
        hh.boot(calibrate=True)
        self.assertFalse(hh.mmu.bypass_path_unverified)
        self.assertIsNone(hh.mmu.var_manager.get('mmu_state_bypass_path_unverified', None))


class TestMmuBypassClear(SlicerBypassCase):

    def unverified_bypass(self):
        self.load_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.assertTrue(self.mmu.bypass_path_unverified)

    def test_a_sensor_that_sees_filament_vetoes_it(self):
        self.unverified_bypass()
        self.gcode('MMU_BYPASS_CLEAR')
        self.assert_error('still sees filament')
        self.assertTrue(self.mmu.bypass_path_unverified)

    def test_a_disabled_sensor_vetoes_it(self):
        self.unverified_bypass()
        check_sensor = self.mmu.sensor_manager.check_sensor
        self.mmu.sensor_manager.check_sensor = lambda name, *a, **k: None if name == 'extruder' else check_sensor(name, *a, **k)
        self.gcode('MMU_BYPASS_CLEAR')
        self.assert_error('sensor is disabled')
        self.assertTrue(self.mmu.bypass_path_unverified)

    def test_with_the_path_empty_a_person_clears_it_and_it_selects_and_loads_nothing(self):
        self.unverified_bypass()
        self.set_entry_sensor(False)
        loads = self.count_calls('load_sequence')
        self.gcode('MMU_BYPASS_CLEAR')
        self.assertEqual(self.hh.errors, [])
        self.assertFalse(self.mmu.bypass_path_unverified)
        self.assertFalse(self.mmu.var_manager.get('mmu_state_bypass_path_unverified', None))
        self.assertEqual(loads, [])
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)
        self.assertTrue(any('Confirmed' in line for line in self.hh.console), self.hh.console[-5:])

    def test_it_is_refused_while_a_tool_change_waits_for_resume(self):
        self.print_on_gate(0)
        self.gcode('T4', settle=5.0)
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=3.0)
        self.assert_paused(pending=1)
        self.set_entry_sensor(False)
        self.hh.gcode.errors.clear()
        self.gcode('MMU_BYPASS_CLEAR')
        self.assert_error('T1 is waiting. Press Resume to finish it')
        self.assertTrue(self.mmu.bypass_path_unverified)

    def test_it_is_allowed_in_a_pause_with_no_pending_tool(self):
        self.print_on_gate(0)
        self.gcode('T4', settle=5.0)
        self.mmu.clear_bypass_pending() # e.g. the print was paused for another reason
        self.set_entry_sensor(False)
        self.gcode('MMU_BYPASS_CLEAR')
        self.assertFalse(self.mmu.bypass_path_unverified)

    def test_it_is_refused_while_printing(self):
        self.unverified_bypass()
        self.set_entry_sensor(False)
        self.start_print()
        self.hh.gcode.errors.clear()
        self.gcode('MMU_BYPASS_CLEAR')
        self.assert_error('Pause the print first')
        self.assertTrue(self.mmu.bypass_path_unverified)

    def test_the_pause_dialog_offers_it_only_without_a_pending_tool_and_keeps_offering_it(self):
        from extras.mmu.mmu_dialog import BYPASS_CLEAR_BUTTON
        self.print_on_gate(0)
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0)
        self.assert_paused(pending=4)
        self.gcode('MMU_SELECT GATE=1', settle=3.0)
        self.gcode('MMU_LOAD', settle=3.0) # Refused while unverified, but a change is pending
        self.assert_error('MMU_BYPASS_CLEAR')
        self.assertNotIn(BYPASS_CLEAR_BUTTON, self.mmu.error_dialog.buttons(), 'offered while Resume is the action')

        self.mmu.clear_bypass_pending()
        self.hh.gcode.errors.clear()
        self.gcode('MMU_LOAD', settle=3.0)
        self.assertIn(BYPASS_CLEAR_BUTTON, self.mmu.error_dialog.buttons())
        self.gcode('MMU_ERROR_DIALOG RESET=1') # As the end of MMU_START_LOAD_INITIAL_TOOL does
        self.assertIn(BYPASS_CLEAR_BUTTON, self.mmu.error_dialog.buttons())
        self.set_entry_sensor(False)
        self.gcode('MMU_BYPASS_CLEAR')
        self.assertNotIn(BYPASS_CLEAR_BUTTON, self.mmu.error_dialog.buttons())


class TestGateLoadsAreGuarded(SlicerBypassCase):
    """No gate filament enters the shared path while a person has not confirmed it clear"""

    def unverified_on_gate(self, gate=1):
        self.mmu.set_bypass_path_unverified(True)
        self.gcode('MMU_SELECT GATE=%d' % gate, settle=3.0)
        self.assertEqual(self.mmu.gate_selected, gate)

    def assert_no_gate_filament_moved(self):
        self.assertNotEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)
        self.assertEqual([g for g in range(4) if self.hh.filament().tip[g] > self.hh.filament().layout['extruder_entry']], [])

    def test_mmu_load_is_refused(self):
        self.unverified_on_gate()
        self.gcode('MMU_LOAD', settle=5.0)
        self.assert_error('MMU_BYPASS_CLEAR')
        self.assert_no_gate_filament_moved()

    def test_a_t_command_is_refused_and_a_retry_cannot_load(self):
        self.mmu.set_bypass_path_unverified(True)
        history = len(self.hh.filament().history)
        self.gcode('MMU_CHANGE_TOOL TOOL=2', settle=5.0)
        self.assert_error('MMU_BYPASS_CLEAR')
        self.assert_no_gate_filament_moved()
        self.assertEqual([h for h in self.hh.filament().history[history:] if 'homing' in h[2] and 'extruder' in h[2]], [])

    def test_an_in_print_gate_change_with_the_path_unverified_pauses_before_unloading_anything(self):
        self.print_on_gate(0)
        self.mmu.set_bypass_path_unverified(True) # Left over: e.g. a gate selected by the start gate check
        unloads = self.count_calls('_unload_tool')
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_error('Pull out any bypass filament you can reach')
        self.assert_paused(pending=1)
        self.assertEqual(unloads, [], 'the current gate was unloaded and then the change refused')
        self.assert_gate_loaded(0)

    def test_endless_spool_cannot_load_the_next_gate(self):
        # T0's gate is empty: EndlessSpool on load remaps it to gate 1 and loads that instead
        self.gcode('MMU_ENDLESS_SPOOL GROUPS=1,1,1,1 ENABLE=1')
        self.gcode('MMU_TEST_CONFIG endless_spool_on_load=1')
        self.mmu.gate_maps.set_gate_status(0, 0) # GATE_EMPTY
        self.mmu.gate_maps.validate_gate_status = lambda *a, **k: None # Its sensors would say the gate has filament
        self.mmu.set_bypass_path_unverified(True)
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.assert_error('MMU_BYPASS_CLEAR')
        self.assertNotEqual(self.mmu.ttg_map[0], 0, 'EndlessSpool did not pick another gate: the test is vacuous')
        self.assert_no_gate_filament_moved()

    def test_the_lowest_load_steps_refuse_too(self):
        from extras.mmu.mmu_utils import MmuError
        self.unverified_on_gate()
        for call in (
            lambda: self.mmu.load_sequence(),
            lambda: self.mmu.load_sequence(skip_extruder=True),
            lambda: self.mmu._load_bowden(),
            lambda: self.mmu._home_to_extruder(),
        ):
            with self.assertRaises(MmuError):
                call()

    def test_the_gcode_load_sequence_macro_is_never_reached(self):
        from extras.mmu.mmu_utils import MmuError
        self.unverified_on_gate()
        self.mmu.p.gcode_load_sequence = 1
        n = len(self.hh.gcode.executed)
        with self.assertRaises(MmuError):
            self.mmu.load_sequence()
        self.assertFalse(any(c.startswith(self.mmu.p.load_sequence_macro) for c in self.hh.gcode.executed[n:]))

    def test_raw_gear_moves_are_refused_while_unverified(self):
        self.unverified_on_gate()
        history = len(self.hh.filament().history)
        for cmd in (
            'MMU_TEST_MOVE MOVE=50',
            'MMU_TEST_HOMING_MOVE MOVE=50 MOTOR=gear ENDSTOP=default',
            '_MMU_STEP_MOVE MOVE=50',
            '_MMU_STEP_HOMING_MOVE MOVE=50 ENDSTOP=default',
            'MMU_TEST_LOAD',
            '_MMU_STEP_LOAD_BOWDEN',
            '_MMU_STEP_HOME_EXTRUDER',
        ):
            self.hh.gcode.errors.clear()
            err = None
            try:
                self.hh.run_gcode(cmd)
            except Exception as e:
                err = str(e)
            self.hh.settle(1.0)
            self.assertTrue('MMU_BYPASS_CLEAR' in self.error_text() or (err and 'MMU_BYPASS_CLEAR' in err), '%s was not refused: %r %r' % (cmd, err, self.hh.errors))
        self.assertEqual(self.hh.filament().history[history:], [], 'filament moved')

    def test_a_retraction_is_not_refused_while_unverified(self):
        self.unverified_on_gate()
        self.hh.gcode.errors.clear()
        self.hh.run_gcode('MMU_TEST_MOVE MOVE=-10')
        self.assertNotIn('MMU_BYPASS_CLEAR', self.error_text())

    def test_a_gate_with_a_loose_end_at_the_entry_sensor_is_still_refused(self):
        self.mmu.set_bypass_flush_owed(True) # The bypass was involved since the path was last confirmed clear
        self.gcode('MMU_SELECT GATE=2', settle=3.0)
        self.set_entry_sensor(True) # Something already fills the shared path
        self.gcode('MMU_LOAD', settle=5.0)
        self.assert_error('toolhead path')
        self.assertNotEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def test_a_disabled_entry_sensor_refuses_a_gate_load(self):
        self.mmu.set_bypass_flush_owed(True) # The bypass was involved since the path was last confirmed clear
        self.gcode('MMU_SELECT GATE=2', settle=3.0)
        check_sensor = self.mmu.sensor_manager.check_sensor
        self.mmu.sensor_manager.check_sensor = lambda name, *a, **k: None if name == 'extruder' else check_sensor(name, *a, **k)
        self.gcode('MMU_LOAD', settle=5.0)
        self.assert_error('sensor is disabled')
        self.assertNotEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def test_check_gate_over_the_full_bowden_is_refused_while_unverified(self):
        from extras.mmu.mmu_utils import MmuError
        self.unverified_on_gate()
        with self.assertRaises(MmuError):
            self.mmu.load_sequence(skip_extruder=True) # What MMU_CHECK_GATE does for a TD1 reading

    def test_confirming_the_path_lets_the_gate_load(self):
        self.mmu.set_bypass_path_unverified(True)
        self.gcode('MMU_SELECT GATE=1', settle=3.0)
        self.gcode('MMU_BYPASS_CLEAR')
        self.gcode('MMU_LOAD', settle=5.0)
        self.assertEqual(self.hh.errors, [])
        self.assert_gate_loaded(1)


class TestFlushBeforeAGate(SlicerBypassCase):
    """A bypass end may be gripped below the entry sensor where no person can reach it"""

    def record_events(self):
        events = []
        purge = self.mmu.purge_standalone
        def recorded_purge(extruder_only=False):
            volume = self.mmu.toolchange_purge_volume
            selected = self.mmu.gate_selected
            result = purge(extruder_only=extruder_only)
            events.append(('flush' if extruder_only else 'purge', selected, volume, self.heater_target(), extruder_only))
            return result
        self.mmu.purge_standalone = recorded_purge
        load_sequence = self.mmu.load_sequence
        def recorded_load(*args, **kwargs):
            events.append(('load', self.mmu.gate_selected))
            return load_sequence(*args, **kwargs)
        self.mmu.load_sequence = recorded_load
        return events

    def toolhead_xy(self):
        return list(self.hh.printer.lookup_object('toolhead').get_position()[:2])

    def to_gate_after_the_bypass(self, **temps):
        self.print_on_bypass(**temps)
        self.printing_at = self.toolhead_xy()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_paused(pending=1)
        self.set_entry_sensor(False)

    def test_the_flush_runs_before_the_gate_load_at_the_higher_temperature_with_the_bypass_selected(self):
        self.to_gate_after_the_bypass(bypass_temp=245, gate_temp=210)
        events = self.record_events()
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assert_gate_loaded(1)
        kinds = [e[0] for e in events]
        self.assertEqual([k for k in kinds if k != 'purge'], ['flush', 'load'], events)
        flush = events[0]
        self.assertEqual(flush[1], TOOL_GATE_BYPASS, 'a gate was selected before the flush')
        self.assertEqual(flush[3], 245, 'the flush must run at the higher of the old and new temperatures')
        self.assertTrue(flush[4], 'extruder only')
        entry_to_gears = self.mmu.mmu_unit().toolhead_wrapper.p.toolhead_entry_to_extruder or 50.
        area = 3.1415926 * (1.75 / 2) ** 2
        self.assertAlmostEqual(flush[2] / area, entry_to_gears + 20., places=1)
        self.assertEqual(self.heater_target(), 210, 'the new filament prints at its own temperature')

    def test_the_flush_is_at_the_new_filaments_temperature_when_that_is_higher(self):
        self.to_gate_after_the_bypass(bypass_temp=200, gate_temp=230)
        events = self.record_events()
        self.resume()
        self.assertEqual(events[0][0], 'flush')
        self.assertEqual(events[0][3], 230)

    def test_without_a_purge_routine_the_flush_extrudes_at_the_park_position(self):
        self.mmu.p.purge_macro = ''
        self.gcode('SET_GCODE_VARIABLE MACRO=_MMU_SEQUENCE_VARS VARIABLE=park_pause VALUE="[50, 60, 0, 0, 0]"')
        for macro in ('_MMU_SAVE_POSITION', '_MMU_PARK'):
            self.hh.printer.harness_macro_effects[macro] = lambda macro, gcmd: macro.run_body(gcmd) # The park really moves the toolhead
        self.to_gate_after_the_bypass()
        parked = self.toolhead_xy()
        self.assertEqual(parked, [50., 60.], 'the pause did not park the toolhead: the test is vacuous')
        self.assertNotEqual(parked, self.printing_at)
        moves = []
        move_filament = self.mmu.move_filament
        def recorded(trace, dist, *args, **kwargs):
            if 'Flushing' in trace:
                moves.append((dist, kwargs.get('motor'), self.mmu.gate_selected, self.toolhead_xy()))
            return move_filament(trace, dist, *args, **kwargs)
        self.mmu.move_filament = recorded
        self.resume()
        self.assertEqual(self.hh.errors, [])
        entry_to_gears = self.mmu.mmu_unit().toolhead_wrapper.p.toolhead_entry_to_extruder or 50.
        self.assertEqual(moves, [(entry_to_gears + 20., 'extruder', TOOL_GATE_BYPASS, parked)], 'the flush must extrude at the park position')
        self.assert_gate_loaded(1)

    def test_no_flush_when_the_change_is_to_the_bypass(self):
        self.print_on_gate(0)
        self.gcode('T4', settle=5.0)
        self.set_entry_sensor(True)
        events = self.record_events()
        self.resume()
        self.assertEqual([e for e in events if e[0] == 'flush'], [], 'only the bypass load purges')

    def test_a_retry_after_a_confirmed_resume_is_a_normal_gate_change_without_another_flush(self):
        from extras.mmu.mmu_utils import MmuError
        self.to_gate_after_the_bypass()
        events = self.record_events()
        select_and_load = self.mmu._select_and_load_tool
        attempts = []
        def fail_once(*args, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                # The gate filament got as far as the entry sensor before the load failed
                self.mmu.select_tool(1)
                self.mmu.set_filament_pos_state(FILAMENT_POS_HOMED_ENTRY, silent=True)
                self.set_entry_sensor(True)
                raise MmuError('gate load failed')
            return select_and_load(*args, **kwargs)
        self.mmu._select_and_load_tool = fail_once

        self.resume()
        self.assert_error('gate load failed')
        self.assert_paused(pending=1)
        self.assertFalse(self.mmu.bypass_path_unverified, 'Resume confirmed it')

        # The partly loaded gate filament sits on the sensor now: only a pending bypass needed it clear, so
        # this is a normal gate change, and it first unloads what the failed load left
        unloaded = []
        def unload_partial(*args, **kwargs):
            unloaded.append(self.mmu.gate_selected)
            self.set_entry_sensor(False)
            self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.mmu._unload_tool = unload_partial
        self.resume()
        self.assertEqual(unloaded, [1])
        self.assertEqual(self.hh.errors, [])
        self.assert_gate_loaded(1)
        self.assertEqual([e[0] for e in events].count('flush'), 1)


class TestPrintStartChecks(SlicerBypassCase):

    def run_tolerant(self, script, settle=3.0):
        """Runs a command whose error may be raised rather than logged"""
        try:
            self.gcode(script, settle=settle)
            return None
        except Exception as e:
            return str(e)

    def setup_errors(self, script):
        err = self.run_tolerant(script)
        return self.hh.errors + ([err] if err else [])

    def test_a_file_that_uses_the_bypass_tool_with_another_filament_count_is_refused(self):
        # 6 filaments: its T4 is a gate's filament, not the bypass
        errors = self.setup_errors(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0,4 '
            'TOOL_COLORS=ffffff,000000,000000,000000,ff0000,00ff00 TOOL_TEMPS=220,220,220,220,240,240 '
            'TOOL_MATERIALS=PLA,PLA,PLA,PLA,PETG,PETG FILAMENT_NAMES=a,b,c,d,e,f')
        self.assertTrue(any('slicer_bypass_tool' in e for e in errors), errors)

    def test_a_file_that_does_not_use_the_bypass_tool_passes_with_the_warning(self):
        # 3 filaments sliced for another unit: T2 is a gate here, and T4 is not used
        errors = self.setup_errors(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0,2 '
            'TOOL_COLORS=ffffff,000000,ff0000 TOOL_TEMPS=220,220,240 '
            'TOOL_MATERIALS=PLA,PLA,PETG FILAMENT_NAMES=a,b,c')
        self.assertEqual(errors, [])
        self.assertTrue(any('Warning' in line and 'T4' in line for line in self.hh.console), self.hh.console[-10:])

    def test_a_file_sliced_for_the_gates_alone_is_accepted(self):
        errors = self.setup_errors(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0,3 '
            'TOOL_COLORS=ffffff,000000,000000,ff0000 TOOL_TEMPS=220,220,220,240 '
            'TOOL_MATERIALS=PLA,PLA,PLA,PETG FILAMENT_NAMES=a,b,c,d')
        self.assertEqual(errors, [])

    def test_a_file_sliced_for_the_gates_and_the_bypass_is_accepted(self):
        errors = self.setup_errors(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0,4 '
            'TOOL_COLORS=ffffff,000000,000000,000000,ff0000 TOOL_TEMPS=220,220,220,220,240 '
            'TOOL_MATERIALS=PLA,PLA,PLA,PLA,PETG FILAMENT_NAMES=a,b,c,d,e')
        self.assertEqual(errors, [])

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
        self.gcode('MMU_BYPASS_CLEAR')
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.assert_gate_loaded(0)
        gate_loads = [r for args, r in results if args[:2] == (TOOL_GATE_BYPASS, 0)]
        self.assertTrue(gate_loads, results)
        self.assertEqual(gate_loads[-1][1], worst)

    def test_start_check_checks_gates_when_an_empty_bypass_is_selected(self):
        self.mmu.select_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.mmu.set_bypass_path_unverified(False) # Confirmed clear: the gate check may move gate filament
        self.gcode(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0,1 '
            'TOOL_COLORS=ffffff,000000,000000,000000 TOOL_TEMPS=220,220,220,220 '
            'TOOL_MATERIALS=PLA,PLA,PLA,PLA FILAMENT_NAMES=a,b,c,d', settle=2.0)
        n = len(self.hh.gcode.executed)
        self.gcode('MMU_START_CHECK', settle=5.0)
        self.assertTrue(any(c.startswith('MMU_CHECK_GATE') for c in self.hh.gcode.executed[n:]),
                        self.hh.gcode.executed[n:])
        self.assertEqual(self.hh.errors, [])

    def test_the_initial_gate_tool_after_the_bypass_pauses_for_the_person(self):
        self.load_bypass()
        self.gcode(
            'MMU_START_SETUP INITIAL_TOOL=1 REFERENCED_TOOLS=1,4 '
            'TOOL_COLORS=ffffff,000000,000000,000000,ff0000 TOOL_TEMPS=220,220,220,220,240 '
            'TOOL_MATERIALS=PLA,PLA,PLA,PLA,PETG FILAMENT_NAMES=a,b,c,d,e', settle=2.0)
        self.gcode('MMU_START_CHECK', settle=3.0)
        self.gcode('MMU_START_LOAD_INITIAL_TOOL', settle=5.0)
        self.assert_paused(pending=1)
        self.assert_error('Pull the bypass filament all the way out of the toolhead, then press Resume')
        self.set_entry_sensor(False)
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assert_gate_loaded(1)

    def test_the_slicer_temperature_is_used_when_the_bypass_heats_in_a_print(self):
        self.load_bypass()
        self.start_print() # As MMU_START_SETUP: the print starts, then the tool map is set
        self.gcode('MMU_SLICER_TOOL_MAP RESET=1 NUM_SLICER_TOOLS=5')
        self.gcode('MMU_SLICER_TOOL_MAP TOOL=4 MATERIAL=PETG TEMP=245')
        self.gcode('M104 S0')
        self.mmu._ensure_safe_extruder_temperature(wait=False)
        extruder = self.hh.printer.lookup_object(self.mmu.mmu_unit().extruder_name())
        self.assertEqual(extruder.heater.target_temp, 245)


class TestRound1Handshake(SlicerBypassCase):
    """Review round 1: gates selected while unverified, the owed flush, and failures along the way"""

    def pending_gate_pause(self, **temps):
        """A print on the bypass paused for a gate change (the bypass was unloaded, a person must pull it)"""
        self.print_on_bypass(**temps)
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_paused(pending=1)
        self.hh.gcode.errors.clear()

    def record_flushes(self):
        events = []
        purge = self.mmu.purge_standalone
        def recorded(extruder_only=False):
            if extruder_only:
                events.append(('flush', self.mmu.gate_selected, self.heater_target()))
            return purge(extruder_only=extruder_only)
        self.mmu.purge_standalone = recorded
        load_sequence = self.mmu._load_sequence # After the guard, which is where the flush for a plain load runs
        def recorded_load(*args, **kwargs):
            events.append(('load', self.mmu.gate_selected))
            return load_sequence(*args, **kwargs)
        self.mmu._load_sequence = recorded_load
        return events

    # ---- F1: a gate selected while unverified, in a print

    def test_the_start_sequence_with_the_bypass_selected_and_a_single_color_file_waits_for_the_bypass(self):
        self.mmu.select_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.gcode('SET_GCODE_VARIABLE MACRO=_MMU_SOFTWARE_VARS VARIABLE=check_gates VALUE=True')
        self.gcode(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0 '
            'TOOL_COLORS=ffffff TOOL_TEMPS=215 TOOL_MATERIALS=PLA FILAMENT_NAMES=a', settle=2.0)
        self.gcode('MMU_START_CHECK', settle=8.0)
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS, 'the gate check left a checked gate selected')
        self.gcode('MMU_START_LOAD_INITIAL_TOOL', settle=5.0)
        self.assert_error('Feed the bypass filament')
        self.assert_paused(pending=4)
        self.set_entry_sensor(True)
        self.resume()
        self.assert_bypass_loaded()
        self.assert_running()

    def test_the_start_sequence_with_the_bypass_selected_and_a_two_color_file_waits_for_the_gate(self):
        self.mmu.select_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.gcode('SET_GCODE_VARIABLE MACRO=_MMU_SOFTWARE_VARS VARIABLE=check_gates VALUE=True')
        self.gcode(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0,1 '
            'TOOL_COLORS=ffffff,000000,000000,000000 TOOL_TEMPS=220,220,220,220 '
            'TOOL_MATERIALS=PLA,PLA,PLA,PLA FILAMENT_NAMES=a,b,c,d', settle=2.0)
        self.gcode('MMU_START_CHECK', settle=8.0)
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)
        self.gcode('MMU_START_LOAD_INITIAL_TOOL', settle=5.0)
        self.assert_error('Pull out any bypass filament you can reach')
        self.assert_paused(pending=0)
        self.set_entry_sensor(False)
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assert_gate_loaded(0)
        self.assert_running()

    def test_the_start_check_does_not_check_gates_while_a_loaded_bypass_would_refuse_it(self):
        self.load_bypass()
        self.gcode('SET_GCODE_VARIABLE MACRO=_MMU_SOFTWARE_VARS VARIABLE=check_gates VALUE=True')
        self.gcode(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0,1 '
            'TOOL_COLORS=ffffff,000000,000000,000000,ff0000 TOOL_TEMPS=220,220,220,220,240 '
            'TOOL_MATERIALS=PLA,PLA,PLA,PLA,PETG FILAMENT_NAMES=a,b,c,d,e', settle=2.0)
        mark = len(self.hh.console)
        self.gcode('MMU_START_CHECK', settle=3.0)
        self.assertEqual(self.hh.errors, [])
        self.assertFalse([l for l in self.hh.console[mark:] if 'Operation not possible' in l])
        self.assert_bypass_loaded()

    def test_a_gate_check_in_a_print_reselects_the_bypass(self):
        self.mmu.select_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.mmu.set_bypass_path_unverified(False) # A gate check is refused while the path is unconfirmed
        self.start_print()
        self.gcode('MMU_CHECK_GATE TOOLS=0,1', settle=8.0)
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)
        self.assertEqual(self.mmu.tool_selected, TOOL_GATE_BYPASS)

    # ---- F2: the flush is owed, and only a flush clears it

    def test_selecting_or_loading_the_bypass_owes_a_flush_and_it_is_saved(self):
        self.mmu.set_bypass_flush_owed(False)
        self.mmu.select_bypass()
        self.assertTrue(self.mmu.bypass_flush_owed)
        self.assertTrue(self.mmu.var_manager.get('mmu_state_bypass_flush_owed', None))
        self.mmu.set_bypass_flush_owed(False)

    def test_a_person_confirming_the_path_does_not_clear_the_flush(self):
        self.load_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.set_entry_sensor(False)
        self.gcode('MMU_BYPASS_CLEAR')
        self.assertFalse(self.mmu.bypass_path_unverified)
        self.assertTrue(self.mmu.bypass_flush_owed)

    def test_the_flush_runs_before_a_gate_loads_after_mmu_bypass_clear_out_of_a_print(self):
        self.load_bypass()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0) # Unloads the bypass, refuses the gate
        self.set_entry_sensor(False)
        self.gcode('MMU_BYPASS_CLEAR')
        events = self.record_flushes()
        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=6.0)
        self.assertEqual(self.hh.errors, [])
        self.assert_gate_loaded(1)
        self.assertEqual([e[0] for e in events], ['flush', 'load'], events)
        self.assertFalse(self.mmu.bypass_flush_owed)

    def test_the_flush_runs_before_a_plain_mmu_load_of_a_gate_too(self):
        self.mmu.select_bypass()
        self.set_entry_sensor(False)
        self.gcode('MMU_BYPASS_CLEAR')
        self.gcode('MMU_SELECT GATE=2', settle=3.0)
        events = self.record_flushes()
        self.gcode('MMU_LOAD', settle=6.0)
        self.assertEqual(self.hh.errors, [])
        self.assertEqual([e[0] for e in events], ['flush', 'load'], events)

    def test_a_failed_flush_leaves_both_flags_set_and_the_second_resume_flushes_before_the_load(self):
        from extras.mmu.mmu_utils import MmuError
        self.pending_gate_pause()
        self.set_entry_sensor(False)
        events = self.record_flushes()
        purge = self.mmu.purge_standalone
        calls = []
        def fail_first(extruder_only=False):
            calls.append(1)
            if len(calls) == 1:
                raise MmuError('flush failed')
            return purge(extruder_only=extruder_only)
        self.mmu.purge_standalone = fail_first
        self.resume()
        self.assert_error('flush failed')
        self.assert_paused(pending=1)
        self.assertTrue(self.mmu.bypass_path_unverified)
        self.assertTrue(self.mmu.bypass_flush_owed)
        self.assertEqual([e for e in events if e[0] == 'load'], [])

        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assert_gate_loaded(1)
        self.assertFalse(self.mmu.bypass_path_unverified)
        self.assertFalse(self.mmu.bypass_flush_owed)
        kinds = [e[0] for e in events]
        self.assertLess(kinds.index('flush'), kinds.index('load'), events)

    def test_a_gate_selected_in_a_pause_still_flushes_on_resume(self):
        self.pending_gate_pause()
        self.gcode('MMU_SELECT GATE=3', settle=3.0) # A person's selection, instead of leaving the bypass selected
        self.assertEqual(self.mmu.gate_selected, 3)
        self.assertTrue(self.mmu.bypass_flush_owed)
        self.set_entry_sensor(False)
        events = self.record_flushes()
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assert_gate_loaded(1)
        kinds = [e[0] for e in events]
        self.assertEqual(kinds[:2], ['flush', 'load'], events)
        self.assertEqual(events[0][1], 3, 'the flush is extruder only whichever gate is selected')

    def test_runout_endless_spool_cannot_load_the_next_gate_while_unverified(self):
        from extras.mmu.mmu_utils import MmuError
        self.gcode('MMU_ENDLESS_SPOOL GROUPS=1,1,1,1 ENABLE=1')
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.assert_gate_loaded(0)
        self.mmu.set_bypass_path_unverified(True)
        def unloaded(*args, **kwargs):
            self.set_entry_sensor(False)
            self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.mmu._unload_tool = unloaded
        self.mmu._eject_from_gate = lambda *a, **k: None
        with self.assertRaises(MmuError) as ctx:
            self.mmu._runout(event_type='runout', sensor='mmu_entry_0')
        self.assertIn('MMU_BYPASS_CLEAR', str(ctx.exception))
        self.assertNotEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    # ---- F5: paused means paused

    def test_a_klipper_pause_allows_clearing_and_loading_the_bypass_and_one_resume_continues(self):
        self.print_on_bypass()
        self.gcode('PAUSE', settle=2.0)
        self.assertTrue(self.mmu.is_printer_paused())
        self.assertTrue(self.mmu.is_printing(), 'the MMU state is still printing: only Klipper paused')
        self.gcode('MMU_UNLOAD', settle=5.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)
        self.set_entry_sensor(False)
        self.set_entry_sensor(True) # New filament fed
        self.hh.gcode.errors.clear()
        self.gcode('MMU_LOAD', settle=5.0)
        self.assertEqual(self.hh.errors, [])
        self.assert_bypass_loaded()
        self.set_entry_sensor(False)
        self.gcode('MMU_BYPASS_CLEAR')
        self.assertEqual(self.hh.errors, [])
        self.assertFalse(self.mmu.bypass_path_unverified)
        self.set_entry_sensor(True)
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assertFalse(self.mmu.pause_resume.is_paused)

    # ---- F6

    def test_a_persons_t0_in_a_pause_is_not_ignored_by_a_single_color_file(self):
        self.load_bypass()
        self.gcode(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0 '
            'TOOL_COLORS=ffffff TOOL_TEMPS=220 TOOL_MATERIALS=PLA FILAMENT_NAMES=a', settle=2.0)
        self.start_print()
        self.mmu.handle_mmu_error(__import__('extras.mmu.mmu_utils', fromlist=['MmuError']).MmuError('some other problem'))
        self.assertTrue(self.mmu.is_mmu_paused())
        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.assert_paused(pending=0)
        self.assert_error('Pull the bypass filament all the way out of the toolhead')

    # ---- F7: failures

    def test_a_failed_bypass_unload_leaves_it_loaded_so_unload_still_works(self):
        from extras.mmu.mmu_utils import MmuError
        self.load_bypass()
        unload_sequence = self.mmu.unload_sequence
        def failing(*args, **kwargs):
            raise MmuError('unload failed')
        self.mmu.unload_sequence = failing
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_error('unload failed')
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)
        self.mmu.unload_sequence = unload_sequence
        self.hh.gcode.errors.clear()
        self.gcode('MMU_UNLOAD', settle=5.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_the_pending_bypass_is_set_only_after_the_gate_unloaded(self):
        from extras.mmu.mmu_utils import MmuError
        self.print_on_gate(0)
        def failing(*args, **kwargs):
            raise MmuError('gate unload failed')
        self.mmu._unload_tool = failing
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0)
        self.assert_error('gate unload failed')
        self.assertEqual(self.mmu.bypass_pending_tool, -1)

    def test_a_failed_bypass_load_leaves_it_unloaded_and_screen_unload_releases_it_without_a_cut(self):
        from extras.mmu.mmu_utils import MmuError
        self.mmu.select_bypass()
        self.set_entry_sensor(True)
        load_sequence = self.mmu.load_sequence
        def failing(*args, **kwargs):
            raise MmuError('load failed')
        self.mmu.load_sequence = failing
        self.gcode('MMU_LOAD', settle=3.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)
        self.mmu.load_sequence = load_sequence
        tips = []
        unload_sequence = self.mmu.unload_sequence
        def recorded(*args, **kwargs):
            tips.append(kwargs.get('form_tip'))
            return unload_sequence(*args, **kwargs)
        self.mmu.unload_sequence = recorded
        self.hh.gcode.errors.clear()
        self.gcode('MMU_UNLOAD', settle=5.0)
        self.assertEqual(self.hh.errors, [])
        self.assertEqual(tips, [0], 'an unloaded bypass is released with no tip forming or cut')
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    # ---- F8

    def test_a_failed_resume_relocks_a_pause_that_was_unlocked_and_rearms_the_idle_timeout(self):
        self.print_on_gate(0)
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0)
        self.gcode('MMU_UNLOCK', settle=3.0)
        self.assertFalse(self.mmu.is_mmu_paused_and_locked())
        self.assertTrue(self.mmu.is_mmu_paused())
        self.set_entry_sensor(True)
        def boom(*args, **kwargs):
            raise RuntimeError('unexpected')
        self.mmu.machine_tool_change = boom
        n = len(self.hh.gcode.executed)
        self.resume()
        self.assert_error('Resume failed: unexpected')
        self.assertTrue(self.mmu.is_mmu_paused_and_locked())
        self.assert_paused(pending=4)
        self.assertIn('SET_IDLE_TIMEOUT TIMEOUT=%d' % self.mmu.p.timeout_pause, self.hh.gcode.executed[n:])
        self.assertNotEqual(self.mmu.hotend_off_timer.waketime, self.hh.reactor.NEVER)

    # ---- F9

    def test_a_gate_runout_during_a_bypass_pause_updates_the_gate_map_without_resuming(self):
        self.print_on_bypass()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_paused(pending=1)
        self.assertNotEqual(self.mmu.gate_status[2], 0)
        resumes = []
        send_resume = self.mmu.pause_resume.send_resume_command
        self.mmu.pause_resume.send_resume_command = lambda: (resumes.append(1), send_resume())
        with self.hh.quiet_sensors():
            self.hh.sensor('mmu_entry_2').set(False) # Its filament left, raising no event of its own
        self.assertNotEqual(self.mmu.gate_status[2], 0)
        self.gcode('__MMU_SENSOR_RUNOUT SENSOR=mmu_entry_2 GATE=2 EVENTTIME=%f' % self.hh.reactor.monotonic(), settle=2.0)
        self.assertEqual(self.mmu.gate_status[2], 0, 'a clear gate entry sensor must still update the gate map')
        self.assertEqual(resumes, [])
        self.assert_paused(pending=1)

    # ---- F10, F11

    def test_a_change_finished_by_resume_counts_like_a_t_command(self):
        self.gcode('MMU_TEST_CONFIG log_m117_messages=1')
        self.print_on_gate(0)
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0)
        self.set_entry_sensor(True)
        changes = self.mmu.num_toolchanges
        swaps = self.mmu.statistics.get('total_swaps', 0)
        n = len(self.hh.gcode.executed)
        notes = []
        note = self.mmu._note_toolchange
        self.mmu._note_toolchange = lambda msg: (notes.append(msg), note(msg))
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assertEqual(self.mmu.num_toolchanges, changes + 1)
        self.assertEqual(self.mmu.statistics.get('total_swaps', 0), swaps + 1)
        self.assertEqual(notes, ['T0 > Bypass'], notes)
        self.assertIn('M117 T4', self.hh.gcode.executed[n:])

    def test_the_pause_resumes_at_the_new_filaments_temperature_from_the_start(self):
        self.print_on_gate(0, bypass_temp=245, gate_temp=210)
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0)
        self.assertEqual(self.mmu.psm.paused_extruder_temp, 245)
        self.set_entry_sensor(True)
        self.resume()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertEqual(self.mmu.psm.paused_extruder_temp, 210)

    # ---- F13

    def test_the_option_without_an_extruder_entry_sensor_is_off_and_logs_an_error(self):
        self.assertEqual(self.mmu.bypass_tool(), 4)
        sensors = self.mmu.sensor_manager.all_sensors_map
        saved = dict(sensors)
        try:
            for name in [k for k in sensors if k.endswith('extruder')]:
                del sensors[name]
            self.mmu.refresh_bypass_tool() # Computed at ready and when the option changes, not on every read
            self.assertEqual(self.mmu.bypass_tool(), -1)
            start = len(self.hh.console)
            n = len(self.hh.errors)
            self.mmu.log_bypass_startup_warnings()
            self.assertTrue(any('extruder entry sensor' in e for e in self.hh.errors[n:]), self.hh.errors)
        finally:
            sensors.update(saved)
            self.mmu.refresh_bypass_tool()

    def test_the_bypass_tool_is_not_worked_out_again_on_every_read(self):
        scans = []
        class Counting(dict):
            def __iter__(self):
                scans.append(1)
                return super().__iter__()
        sensor_manager = self.mmu.sensor_manager
        sensor_manager.all_sensors_map = Counting(sensor_manager.all_sensors_map)
        for _ in range(3):
            self.assertEqual(self.mmu.bypass_tool(), 4)
        self.assertEqual(self.mmu.get_status(0)['bypass_tool'], 4)
        self.assertEqual(scans, [])

    def test_the_option_and_bypass_tool_agree_on_whether_the_entry_sensor_exists(self):
        spec = self.mmu.p._spec_by_name['slicer_bypass_tool']
        self.assertTrue(self.mmu.p._is_available(spec))
        self.assertEqual(self.mmu.bypass_tool(), 4)
        sensors = self.mmu.sensor_manager.all_sensors_map
        saved = dict(sensors)
        try:
            for name in [k for k in sensors if k.endswith('extruder')]:
                del sensors[name]
            self.mmu.refresh_bypass_tool()
            self.assertEqual(self.mmu.bypass_tool(), -1)
            self.assertFalse(self.mmu.p._is_available(spec))
        finally:
            sensors.update(saved)
            self.mmu.refresh_bypass_tool()
        self.assertEqual(self.mmu.bypass_tool(), 4)
        self.assertTrue(self.mmu.p._is_available(spec))

    def test_a_disabled_entry_sensor_leaves_the_option_available_and_the_bypass_a_tool(self):
        # Disabled is not absent: the handshake refuses with "sensor is disabled" rather than going quiet
        spec = self.mmu.p._spec_by_name['slicer_bypass_tool']
        sensor = [s for k, s in self.mmu.sensor_manager.all_sensors_map.items() if k.endswith('extruder')][0]
        sensor.runout_helper.sensor_enabled = False
        self.assertTrue(self.mmu.p._is_available(spec))
        self.assertEqual(self.mmu.bypass_tool(), 4)


class TestRound2Safety(SlicerBypassCase):
    """Review round 2, safety items 1 to 7"""

    # ---- 1: the gear drives gate 0 with the bypass selected

    def refused(self, cmd):
        err = None
        self.hh.gcode.errors.clear()
        try:
            self.hh.run_gcode(cmd)
        except Exception as e:
            err = str(e)
        self.hh.settle(1.0)
        return 'with the bypass selected' in (err or '') + self.error_text()

    def test_raw_gear_moves_are_refused_while_the_bypass_is_selected_even_with_allow_bypass(self):
        self.load_bypass()
        self.mmu.set_bypass_path_unverified(False)
        mark = len(self.hh.console)
        for cmd in (
            'MMU_TEST_MOVE MOVE=50 ALLOW_BYPASS=1',
            'MMU_TEST_MOVE MOVE=-50 ALLOW_BYPASS=1',
            'MMU_TEST_MOVE MOVE=50 MOTOR=gear+extruder ALLOW_BYPASS=1',
            'MMU_TEST_HOMING_MOVE MOVE=50 MOTOR=gear ENDSTOP=default ALLOW_BYPASS=1',
            '_MMU_STEP_MOVE MOVE=50 ALLOW_BYPASS=1',
            '_MMU_STEP_HOMING_MOVE MOVE=50 ENDSTOP=default ALLOW_BYPASS=1',
        ):
            self.assertTrue(self.refused(cmd), '%s was not refused: %r' % (cmd, self.hh.errors))
        self.assertFalse([l for l in self.hh.console[mark:] if l.startswith('Moved')], 'filament moved')

    def test_raw_gear_moves_are_refused_with_an_unloaded_bypass_selected_too(self):
        self.mmu.select_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.mmu.set_bypass_path_unverified(False)
        mark = len(self.hh.console)
        self.assertTrue(self.refused('MMU_TEST_MOVE MOVE=50'), self.hh.errors)
        self.assertFalse([l for l in self.hh.console[mark:] if l.startswith('Moved')], 'filament moved')

    def test_an_extruder_move_is_not_refused_with_the_bypass_selected(self):
        self.load_bypass()
        self.assertFalse(self.refused('MMU_TEST_MOVE MOVE=5 MOTOR=extruder ALLOW_BYPASS=1'), self.hh.errors)

    def test_the_load_guards_refuse_a_gear_load_with_the_bypass_selected(self):
        from extras.mmu.mmu_utils import MmuError
        self.load_bypass()
        self.mmu.set_bypass_path_unverified(False)
        with self.assertRaises(MmuError):
            self.mmu.check_gate_load_allowed()
        with self.assertRaises(MmuError):
            self.mmu.guard_load_sequence(False)
        with self.assertRaises(MmuError):
            self.mmu.load_sequence() # Not extruder only
        self.mmu.check_gate_load_allowed(target_is_gate=True) # A gate about to be selected is another matter
        self.mmu.guard_load_sequence(True) # The bypass's own load: the entry sensor sees fed filament

    # ---- 2: a multi-colour file is not a single-colour one

    def single_color_start(self, referenced):
        self.load_bypass()
        unloads = self.count_bypass_unloads()
        self.gcode(
            'MMU_START_SETUP INITIAL_TOOL=0 %s'
            'TOOL_COLORS=ffffff,000000,000000,000000,ff0000 TOOL_TEMPS=220,220,220,220,240 '
            'TOOL_MATERIALS=PLA,PLA,PLA,PLA,PETG FILAMENT_NAMES=a,b,c,d,e' % referenced, settle=2.0)
        return unloads

    def assert_not_printed_from_the_bypass(self, referenced):
        unloads = self.single_color_start(referenced)
        self.gcode('MMU_START_CHECK', settle=3.0)
        self.gcode('MMU_START_LOAD_INITIAL_TOOL', settle=5.0)
        # Not printed from the bypass, and not cut either: the file may be meant for it, so a person decides
        self.assertEqual(unloads, [], 'cut a bypass for a file with no tool list: %r' % referenced)
        self.assert_paused(pending=0)
        self.assert_bypass_loaded()

    def test_a_file_with_no_referenced_tools_is_not_printed_from_a_loaded_bypass(self):
        self.assert_not_printed_from_the_bypass('')

    def test_a_file_with_the_unreplaced_referenced_tools_placeholder_is_not_printed_from_a_loaded_bypass(self):
        self.assert_not_printed_from_the_bypass('REFERENCED_TOOLS=!referenced_tools! ')

    def test_a_file_with_an_empty_referenced_tools_is_not_printed_from_a_loaded_bypass(self):
        self.assert_not_printed_from_the_bypass('REFERENCED_TOOLS="" ')

    def test_a_file_whose_tools_are_not_known_changes_tool_from_a_loaded_bypass_in_a_print(self):
        self.single_color_start('')
        self.start_print()
        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.assert_paused(pending=0)

    def test_a_file_with_one_real_tool_still_prints_from_a_loaded_bypass(self):
        self.load_bypass()
        unloads = self.count_bypass_unloads()
        self.gcode(
            'MMU_START_SETUP INITIAL_TOOL=2 REFERENCED_TOOLS=2 '
            'TOOL_COLORS=ffffff TOOL_TEMPS=220 TOOL_MATERIALS=PLA FILAMENT_NAMES=a', settle=2.0)
        self.gcode('MMU_START_LOAD_INITIAL_TOOL', settle=3.0)
        self.start_print()
        self.gcode('MMU_CHANGE_TOOL TOOL=2', settle=3.0)
        self.assertEqual(len(unloads), 0)
        self.assert_bypass_loaded()

    # ---- 3 and 4: a failed bypass unload

    def fail_unload_once(self):
        from extras.mmu.mmu_utils import MmuError
        unload_sequence = self.mmu.unload_sequence
        def failing(*args, **kwargs):
            raise MmuError('unload failed')
        self.mmu.unload_sequence = failing
        return lambda: setattr(self.mmu, 'unload_sequence', unload_sequence)

    def test_resume_after_a_failed_bypass_unload_unloads_it_first_then_finishes(self):
        self.print_on_bypass()
        restore = self.fail_unload_once()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_error('unload failed')
        self.assert_paused(pending=1)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)
        restore()
        unloads = self.count_bypass_unloads()
        self.resume()
        self.assertEqual(len(unloads), 1, 'Resume did not unload the loaded bypass')
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)
        self.assert_paused(pending=1)
        self.set_entry_sensor(False) # A person pulls the cut end
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assert_gate_loaded(1)
        self.assertEqual(len(unloads), 1)

    def cut_then_fail(self):
        from extras.mmu.mmu_utils import MmuError
        cuts = []
        form_tip = self.mmu.form_tip_standalone
        def cut_and_fail(*args, **kwargs):
            result = form_tip(*args, **kwargs)
            cuts.append(1)
            if len(cuts) == 1:
                raise MmuError('failed after the cut')
            return result
        self.mmu.form_tip_standalone = cut_and_fail
        return cuts

    def test_a_failure_after_the_cut_never_restores_loaded(self):
        from extras.mmu.mmu_utils import MmuError
        self.load_bypass()
        cuts = self.cut_then_fail()
        with self.assertRaises(MmuError):
            self.mmu._unload_bypass(form_tip=FORM_TIP_STANDALONE)
        self.assertEqual(len(cuts), 1, 'nothing was cut: the test is vacuous')
        self.assertNotEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def test_a_change_after_a_failure_past_the_cut_does_not_cut_again(self):
        self.print_on_bypass()
        cuts = self.cut_then_fail()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_error('failed after the cut')
        self.assertEqual(len(cuts), 1)
        self.set_entry_sensor(False)
        self.resume()
        self.assertEqual(len(cuts), 1, 'the bypass was cut twice')
        self.assert_gate_loaded(1)

    def test_a_failure_before_the_cut_still_restores_loaded(self):
        from extras.mmu.mmu_utils import MmuError
        self.load_bypass()
        def failing(*args, **kwargs):
            raise MmuError('failed early')
        self.mmu._spoolman_activate_spool = failing # The first thing unload_sequence does
        with self.assertRaises(MmuError):
            self.mmu._unload_bypass(form_tip=FORM_TIP_STANDALONE)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    # ---- 5: out of a print the gates are not locked out for a screen-only user

    def test_out_of_a_print_a_refused_gate_load_offers_the_clear_bypass_dialog(self):
        self.mmu.set_bypass_path_unverified(True)
        self.gcode('MMU_SELECT GATE=1', settle=3.0)
        mark = len(self.hh.gcode.raw)
        self.gcode('MMU_LOAD', settle=5.0)
        self.assert_error('MMU_BYPASS_CLEAR')
        prompts = [m for m in self.hh.gcode.raw[mark:] if 'action:prompt_' in m]
        self.assertTrue(any('prompt_footer_button CLEAR BYPASS|MMU_BYPASS_CLEAR|warning' in p for p in prompts), prompts)
        self.assertTrue(any('prompt_show' in p for p in prompts), prompts)
        self.assertTrue(self.mmu.bypass_clear_button_active())
        self.set_entry_sensor(False)
        self.gcode('MMU_BYPASS_CLEAR')
        self.assertFalse(self.mmu.bypass_clear_button_active())

    # ---- 6: a bypass runout leaves a flush owed and tells the person to keep pushing

    def test_a_bypass_runout_owes_a_flush_and_asks_for_the_new_filament_to_be_pushed_in(self):
        self.gcode('MMU_TEST_CONFIG bypass_runout=1')
        self.print_on_bypass()
        self.mmu.set_bypass_flush_owed(False)
        self.hh.sensor('extruder').set(False)
        self.hh.settle(3.0)
        self.assert_paused(pending=4)
        self.assertTrue(self.mmu.bypass_flush_owed)
        self.assertIn('while it loads', self.error_text())

    # ---- 7: autoload never approves on the sensor alone

    def autoload_after_feeding(self):
        self.gcode('MMU_TEST_CONFIG bypass_autoload=1')
        self.mmu.select_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.set_entry_sensor(False)

    def test_autoload_does_not_load_while_the_path_is_unverified(self):
        self.autoload_after_feeding()
        self.assertTrue(self.mmu.bypass_path_unverified)
        self.hh.sensor('extruder').set(True)
        self.hh.settle(3.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_autoload_does_not_load_while_a_bypass_change_is_pending(self):
        self.autoload_after_feeding()
        self.mmu.set_bypass_path_unverified(False)
        self.mmu.set_bypass_pending(4, FORM_TIP_SLICER, PURGE_SLICER)
        self.hh.sensor('extruder').set(True)
        self.hh.settle(3.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_autoload_loads_once_a_person_confirmed_the_path(self):
        self.autoload_after_feeding()
        self.gcode('MMU_BYPASS_CLEAR')
        self.hh.sensor('extruder').set(True)
        self.hh.settle(5.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)


class TestRound2Correctness(SlicerBypassCase):
    """Review round 2, correctness items 8 to 13"""

    # ---- 8: a plain MMU_RECOVER keeps a loaded bypass loaded

    def test_a_plain_recover_keeps_a_loaded_bypass_loaded_while_its_filament_is_at_the_sensor(self):
        self.load_bypass()
        self.gcode('MMU_RECOVER', settle=1.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def test_a_plain_recover_unloads_a_loaded_bypass_whose_filament_left(self):
        self.load_bypass()
        self.set_entry_sensor(False)
        self.gcode('MMU_RECOVER', settle=1.0)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    # ---- 9: an owed flush alone does not pause a gate change

    def test_a_flush_owed_with_the_path_confirmed_flushes_in_the_change_without_a_pause(self):
        self.print_on_bypass()
        self.gcode('PAUSE', settle=2.0) # A person's Klipper pause: unload, pull out, confirm and select a gate
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.set_entry_sensor(False)
        self.gcode('MMU_BYPASS_CLEAR')
        self.gcode('MMU_SELECT GATE=2', settle=3.0)
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assertTrue(self.mmu.bypass_flush_owed)
        self.assertFalse(self.mmu.bypass_path_unverified)
        flushes = []
        purge = self.mmu.purge_standalone
        def recorded(extruder_only=False):
            flushes.append(extruder_only)
            return purge(extruder_only=extruder_only)
        self.mmu.purge_standalone = recorded
        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=6.0)
        self.assertEqual(self.hh.errors, [])
        self.assert_running()
        self.assert_gate_loaded(1)
        self.assertIn(True, flushes, 'the extruder was not flushed')
        self.assertFalse(self.mmu.bypass_flush_owed)

    def test_the_bypass_is_involved_for_the_unverified_path_but_not_for_a_flush_alone(self):
        self.print_on_gate(0)
        self.mmu.set_bypass_flush_owed(True)
        self.mmu.set_bypass_path_unverified(False)
        self.assertFalse(self.mmu.bypass_involved(1))
        self.mmu.set_bypass_path_unverified(True)
        self.assertTrue(self.mmu.bypass_involved(1))

    # ---- 11: MMU_START_SETUP checks the filament count only when per-tool lists were passed

    def start_setup_errors(self, script):
        try:
            self.gcode(script, settle=3.0)
        except Exception as e:
            return self.hh.errors + [str(e)] # Raised by the macro rather than logged
        return self.hh.errors

    def test_a_file_using_the_bypass_tool_with_no_per_tool_lists_is_not_refused(self):
        errors = self.start_setup_errors('MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0,4')
        self.assertEqual(errors, [])

    def test_the_count_is_taken_from_a_per_tool_list_that_was_passed(self):
        errors = self.start_setup_errors('MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0,4 TOOL_TEMPS=220,220,220,220,240,240')
        self.assertTrue(any('This file has 6 filaments' in e for e in errors), errors)

    # ---- 12: a change that involves the bypass is not retried

    def test_a_change_that_involves_the_bypass_is_not_retried(self):
        self.gcode('MMU_TEST_CONFIG retry_tool_change_on_error=1')
        self.print_on_gate(0)
        self.mmu.set_bypass_path_unverified(True) # The bypass is involved: bypass_involved() is True for the gate change too
        hand_changes = self.count_calls('bypass_hand_change')
        mark = len(self.hh.console)
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_paused(pending=1)
        self.assertEqual(len(hand_changes), 1, 'the change was retried')
        self.assertFalse([l for l in self.hh.console[mark:] if 'Retrying' in l])

    # ---- 13: an idle timeout in a pause keeps the pending change

    def test_an_idle_timeout_in_a_pause_keeps_the_pending_change(self):
        self.print_on_gate(0)
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0)
        self.assert_paused(pending=4)
        self.hh.printer.send_event('idle_timeout:idle', self.hh.reactor.monotonic())
        self.hh.settle(3.0)
        self.assert_paused(pending=4)
        self.set_entry_sensor(True)
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assert_bypass_loaded()

    def test_an_idle_timeout_in_an_unlocked_pause_keeps_the_pending_change(self):
        self.print_on_gate(0)
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0)
        self.gcode('MMU_UNLOCK', settle=3.0)
        self.hh.printer.send_event('idle_timeout:idle', self.hh.reactor.monotonic())
        self.hh.settle(3.0)
        self.assert_paused(pending=4)


class TestRound3PathSafety(SlicerBypassCase):
    """Round 3: the first gate load after the bypass is slow, and a gripped bypass is released"""

    def after_the_bypass_on_gate(self, gate=1):
        self.mmu.mark_bypass_used()
        self.gcode('MMU_SELECT GATE=%d' % gate, settle=3.0)
        self.gcode('MMU_BYPASS_CLEAR')
        self.assertEqual(self.hh.errors, [])

    def load_moves(self, since):
        return [h for h in self.hh.filament().history[since:] if h[2] == 'move']

    def test_the_first_gate_load_after_the_bypass_homes_slowly_to_the_entry_sensor(self):
        self.after_the_bypass_on_gate()
        n = len(self.hh.filament().history)
        self.gcode('MMU_LOAD', settle=10.0)
        self.assertEqual(self.hh.errors, [])
        self.assert_gate_loaded(1)
        bowden = self.mmu.mmu_unit().calibrator.get_bowden_length()
        fast = max(h[1] for h in self.load_moves(n))
        self.assertLess(fast, bowden - 100. + 1., 'the first load after the bypass made the fast blind bowden move')
        homing = [h for h in self.hh.filament().history[n:] if 'homing' in h[2] and 'extruder' in h[2]]
        self.assertEqual(len(homing), 1)
        self.assertGreater(homing[0][1] + fast, bowden - 100., 'the homing move did not reach the entry sensor')

    def test_after_one_successful_load_the_speed_returns(self):
        self.after_the_bypass_on_gate()
        self.gcode('MMU_LOAD', settle=10.0)
        self.assertFalse(self.mmu.bypass_slow_load_owed)
        self.assertEqual(self.mmu.var_manager.get('mmu_state_bypass_slow_load_owed', None), False)
        self.gcode('MMU_UNLOAD', settle=10.0)
        n = len(self.hh.filament().history)
        self.gcode('MMU_LOAD', settle=10.0)
        self.assertEqual(self.hh.errors, [])
        bowden = self.mmu.mmu_unit().calibrator.get_bowden_length()
        self.assertGreater(max(h[1] for h in self.load_moves(n)), bowden - 100.)

    def test_a_sensor_that_triggers_early_is_something_in_the_path(self):
        self.after_the_bypass_on_gate()
        move_filament = self.mmu.move_filament
        def early(trace, *args, **kwargs):
            if 'Homing filament to extruder endstop' in trace:
                return 3., True, 3., 0.
            return move_filament(trace, *args, **kwargs)
        self.mmu.move_filament = early
        self.gcode('MMU_LOAD', settle=10.0)
        self.assert_error('MMU_BYPASS_CLEAR')
        self.assertNotEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)
        self.assertTrue(self.mmu.bypass_path_unverified)
        self.assertTrue(self.mmu.bypass_slow_load_owed, 'a failed load must stay slow')

    def test_the_slow_load_is_remembered_across_a_restart(self):
        self.mmu.mark_bypass_used()
        self.assertEqual(self.mmu.var_manager.get('mmu_state_bypass_slow_load_owed', None), True)

    def grip(self):
        """The bypass was recorded UNLOADED after a failed load, but the gears may still grip its filament"""
        self.mmu.select_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.set_entry_sensor(True)

    def count_releases(self):
        """Counts no-cut extruder-only unloads (the release of a gripped end)"""
        releases = []
        unload_sequence = self.mmu.unload_sequence
        def counted(*args, **kwargs):
            if kwargs.get('extruder_only') and kwargs.get('form_tip') == FORM_TIP_NONE:
                releases.append(1)
            return unload_sequence(*args, **kwargs)
        self.mmu.unload_sequence = counted
        return releases

    def test_a_gripped_unloaded_bypass_is_released_before_a_gate_change_out_of_a_print(self):
        self.grip()
        releases = self.count_releases()
        cuts = self.count_bypass_unloads()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertEqual(len(releases), 1, 'the gripped end was not released')
        self.assertEqual(cuts, [], 'released with a cut')
        self.assertNotEqual(self.mmu.gate_selected, 1)
        self.assertNotEqual(self.error_text(), '')

    def test_a_gripped_unloaded_bypass_is_released_when_a_print_pauses_for_a_gate_change(self):
        self.print_on_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        releases = self.count_releases()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_paused(pending=1)
        self.assertEqual(len(releases), 1, 'the gripped end was not released')

    def test_resume_releases_a_gripped_unloaded_bypass_before_refusing(self):
        self.print_on_bypass()
        self.mmu.set_bypass_pending(1, FORM_TIP_SLICER, PURGE_SLICER)
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.set_entry_sensor(True)
        self.gcode('MMU_PAUSE', settle=3.0)
        releases = self.count_releases()
        self.resume()
        self.assertEqual(len(releases), 1, 'the gripped end was not released')
        self.assert_paused(pending=1)

    def test_a_loaded_bypass_is_not_released_without_a_cut(self):
        self.load_bypass()
        releases = self.count_releases()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertEqual(releases, [])

    def fail_after_the_nozzle_move(self):
        from extras.mmu.mmu_utils import MmuError
        move_filament = self.mmu.move_filament
        def failing(trace, *args, **kwargs):
            result = move_filament(trace, *args, **kwargs)
            if 'Loading filament to nozzle' in trace:
                raise MmuError('grip lost')
            return result
        self.mmu.move_filament = failing

    def test_a_bypass_load_that_failed_after_the_extruder_moved_is_in_the_extruder(self):
        self.mmu.select_bypass()
        self.set_entry_sensor(True)
        self.fail_after_the_nozzle_move()
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=6.0)
        self.assert_error('grip lost')
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_IN_EXTRUDER)

    def test_mmu_load_that_failed_after_the_extruder_moved_is_in_the_extruder(self):
        self.mmu.select_bypass()
        self.set_entry_sensor(True)
        self.fail_after_the_nozzle_move()
        self.gcode('MMU_LOAD', settle=6.0)
        self.assert_error('grip lost')
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_IN_EXTRUDER)

    def test_a_bypass_load_that_failed_before_the_extruder_moved_is_unloaded(self):
        self.mmu.select_bypass()
        self.set_entry_sensor(False)
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=6.0)
        self.assert_error('Bypass is empty')
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)


class TestRound3Guards(SlicerBypassCase):
    """Round 3: every gate move that heads for the shared path is guarded, and the veto only follows the bypass"""

    def refused(self, cmd):
        """Runs a command that must be refused for the unconfirmed path, and moves nothing"""
        history = len(self.hh.filament().history)
        console = len(self.hh.console)
        self.hh.gcode.errors.clear()
        err = None
        try:
            self.hh.run_gcode(cmd)
        except Exception as e:
            err = str(e)
        self.hh.settle(2.0)
        said = self.error_text() + '\n'.join(self.hh.console[console:]) + (err or '') # A gate check reports it as a warning
        self.assertIn('MMU_BYPASS_CLEAR', said, '%s was not refused' % cmd)
        self.assertEqual(self.hh.filament().history[history:], [], '%s moved filament' % cmd)

    def unverified_on_gate(self, gate=1):
        self.mmu.set_bypass_path_unverified(True)
        self.gcode('MMU_SELECT GATE=%d' % gate, settle=3.0)

    def test_load_gate_is_refused_while_unverified(self):
        from extras.mmu.mmu_utils import MmuError
        self.unverified_on_gate()
        with self.assertRaises(MmuError):
            self.mmu._load_gate()

    def test_preload_is_refused_while_unverified(self):
        self.mmu.set_bypass_path_unverified(True)
        self.hh.place_filament(1, position=TIP_AT_GATE)
        self.refused('MMU_PRELOAD GATE=1')

    def test_check_gate_is_refused_while_unverified(self):
        self.mmu.set_bypass_path_unverified(True)
        self.refused('MMU_CHECK_GATE GATE=1')

    def test_the_load_gate_step_is_refused_while_unverified(self):
        self.unverified_on_gate()
        self.refused('_MMU_STEP_LOAD_GATE')

    def test_the_load_toolhead_step_is_refused_while_unverified(self):
        self.unverified_on_gate()
        self.refused('_MMU_STEP_LOAD_TOOLHEAD')

    def test_calibrate_encoder_is_refused_before_its_advance(self):
        self.unverified_on_gate()
        self.refused('MMU_CALIBRATE_ENCODER')

    def test_the_gate_commands_work_once_the_path_is_confirmed(self):
        self.mmu.set_bypass_path_unverified(True)
        self.gcode('MMU_BYPASS_CLEAR')
        self.hh.place_filament(1, position=TIP_AT_GATE)
        self.gcode('MMU_PRELOAD GATE=1', settle=3.0)
        self.gcode('MMU_CHECK_GATE GATE=1', settle=3.0)
        self.assertEqual(self.hh.errors, [])

    def logged_startup_problem(self, text):
        start, errors = len(self.hh.console), len(self.hh.errors)
        self.mmu.log_bypass_startup_warnings()
        self.assertTrue(any(text in line for line in self.hh.console[start:] + self.hh.errors[errors:]))

    def test_the_option_is_refused_when_gates_home_to_the_entry_sensor(self):
        self.assertEqual(self.mmu.bypass_tool(), 4)
        self.mmu.mmu_unit().p.gate_homing_endstop = 'extruder'
        self.assertEqual(self.mmu.refresh_bypass_tool(), -1)
        self.logged_startup_problem('gate_homing_endstop')

    def test_the_option_is_refused_without_a_bowden_move(self):
        self.mmu.mmu_unit().require_bowden_move = False
        self.assertEqual(self.mmu.refresh_bypass_tool(), -1)
        self.logged_startup_problem('require_bowden_move')

    def test_turning_the_option_on_at_runtime_is_refused_with_an_error(self):
        self.gcode('MMU_TEST_CONFIG slicer_bypass_tool=0')
        self.assertEqual(self.mmu.bypass_tool(), -1)
        self.mmu.mmu_unit().require_bowden_move = False
        self.hh.gcode.errors.clear()
        self.gcode('MMU_TEST_CONFIG slicer_bypass_tool=1')
        self.assertEqual(self.mmu.bypass_tool(), -1)
        self.assertNotIn('T4', self.hh.gcode.ready_gcode_handlers)
        self.assert_error('require_bowden_move')

    def test_the_documentation_does_not_suggest_homing_gates_to_the_entry_sensor(self):
        import os
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'config', 'macros', 'mmu_software.cfg')
        with open(path, encoding='utf-8') as f:
            suggests = 'gate_homing_endstop: extruder homes' in f.read()
        self.assertFalse(suggests)

    def test_the_option_is_refused_without_a_bypass_unit(self):
        with mock.patch.object(type(self.mmu.mmu_machine), 'unit_with_bypass', None):
            self.assertEqual(self.mmu.refresh_bypass_tool(), -1)
            self.logged_startup_problem('bypass')

    def test_the_option_is_refused_when_the_entry_sensor_is_not_on_the_bypass(self):
        with mock.patch.object(type(self.mmu.sensor_manager), 'bypass_sensors_map', {}):
            self.assertEqual(self.mmu.refresh_bypass_tool(), -1)
            self.logged_startup_problem('entry sensor')

    def test_a_gate_only_user_is_not_vetoed_by_a_disabled_entry_sensor(self):
        self.gcode('MMU_SELECT GATE=2', settle=3.0)
        check_sensor = self.mmu.sensor_manager.check_sensor
        self.mmu.sensor_manager.check_sensor = lambda name, *a, **k: None if name == 'extruder' else check_sensor(name, *a, **k)
        self.gcode('MMU_LOAD', settle=8.0)
        self.assertEqual(self.hh.errors, [])
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def test_a_gate_only_user_is_not_vetoed_by_a_filament_at_the_entry_sensor(self):
        self.gcode('MMU_SELECT GATE=2', settle=3.0)
        self.set_entry_sensor(True)
        self.gcode('MMU_LOAD', settle=8.0)
        self.assertNotIn('toolhead path', self.error_text())


class TestOptionOnWithoutABypassUnit(unittest.TestCase):
    """The option needs a bypass: a machine without one never makes it a slicer tool"""

    PROFILE = profiles.ENCODER.derive('encoder_slicer_no_bypass', syms={
        'PARAM_SLICER_BYPASS_TOOL': 1, 'PARAM_BYPASS_RUNOUT': 1,
        'MMU_HAS_SENSOR_EXTRUDER': True, 'PIN_EXTRUDER_SENSOR': 'PG14'})

    def test_no_bypass_tool_and_an_error(self):
        hh = session(self.PROFILE)
        self.addCleanup(hh.close)
        hh.boot(calibrate=True)
        mmu = hh.mmu
        self.assertEqual(mmu.p.slicer_bypass_tool, 1, 'the profile did not turn the option on: the test is vacuous')
        self.assertIsNone(mmu.mmu_machine.unit_with_bypass)
        self.assertEqual(mmu.bypass_tool(), -1)
        self.assertEqual(mmu.get_status(0)['bypass_tool'], -1)
        self.assertNotIn('T%d' % mmu.num_gates, hh.gcode.ready_gcode_handlers)
        self.assertTrue(any('slicer_bypass_tool needs a bypass' in line for line in hh.console + hh.errors))


class TestRound3StartCheck(SlicerBypassCase):
    """Round 3: the start check never checks gates while the bypass path is unconfirmed"""

    def setup_two_colors(self):
        self.gcode(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0,1 '
            'TOOL_COLORS=ffffff,000000,000000,000000 TOOL_TEMPS=220,220,220,220 '
            'TOOL_MATERIALS=PLA,PLA,PLA,PLA FILAMENT_NAMES=a,b,c,d', settle=2.0)

    def test_the_start_check_skips_the_gates_while_the_path_is_unverified(self):
        self.mmu.select_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.assertTrue(self.mmu.bypass_path_unverified)
        self.setup_two_colors()
        n = len(self.hh.gcode.executed)
        self.gcode('MMU_START_CHECK', settle=5.0)
        self.assertFalse(any(c.startswith('MMU_CHECK_GATE') for c in self.hh.gcode.executed[n:]))
        self.assertEqual(self.hh.errors, [])
        self.assertTrue(any('Skipping gate check' in c for c in self.hh.gcode.executed[n:]))

    def test_the_status_shows_the_bypass_flags_with_the_option_on(self):
        self.mmu.mark_bypass_used()
        status = self.status()
        self.assertIs(status['bypass_path_unverified'], True)
        self.assertIs(status['bypass_flush_owed'], True)
        self.mmu.set_bypass_path_unverified(False)
        self.assertIs(self.status()['bypass_path_unverified'], False)


class TestRound3OptionOffStatus(SlicerBypassCase):

    slicer_bypass_tool = 0

    def test_the_status_has_no_bypass_flags_with_the_option_off(self):
        status = self.status()
        self.assertNotIn('bypass_path_unverified', status)
        self.assertNotIn('bypass_flush_owed', status)


class TestRound3Runout(SlicerBypassCase):
    """Round 3: with the option on, a bypass runout is always armed"""

    EXTRUDER = 'default:extruder'

    def suspended(self):
        return self.mmu.sensor_manager.all_sensors_map[self.EXTRUDER].runout_helper.runout_suspended

    def test_the_entry_sensor_is_armed_on_the_bypass_without_bypass_runout(self):
        self.gcode('MMU_TEST_CONFIG bypass_runout=0')
        self.load_bypass()
        self.mmu._enable_filament_monitoring()
        self.assertFalse(self.suspended(), 'the entry sensor is not armed with the bypass selected')

    def test_a_gate_sensor_stays_disarmed_on_the_bypass(self):
        self.load_bypass()
        self.mmu._enable_filament_monitoring()
        sensor = self.mmu.sensor_manager.all_sensors_map['mmu_entry_0']
        self.assertTrue(sensor.runout_helper.runout_suspended)

    def test_there_is_no_startup_warning_about_bypass_runout(self):
        self.gcode('MMU_TEST_CONFIG bypass_runout=0')
        start = len(self.hh.console)
        self.mmu.log_bypass_startup_warnings()
        self.assertFalse(any('prints air' in line for line in self.hh.console[start:]))


class TestRound3NoToolList(SlicerBypassCase):
    """Round 3: a file without a tool list may be meant for the bypass: it is kept, not cut"""

    def start_on_the_bypass(self, **tool_map):
        self.load_bypass()
        self.start_print()
        self.gcode('MMU_SLICER_TOOL_MAP RESET=1 %s' % ALL_FIVE_TOOLS)
        for tool in range(4):
            self.gcode('MMU_SLICER_TOOL_MAP TOOL=%d MATERIAL=PLA TEMP=210' % tool)
        self.gcode('MMU_SLICER_TOOL_MAP TOOL=4 MATERIAL=PETG TEMP=245')
        self.hh.gcode.errors.clear()

    def test_the_first_gate_change_pauses_without_cutting_or_unloading(self):
        self.start_on_the_bypass()
        self.assertNotIn('single_tool_file', self.mmu.slicer_tool_map)
        cuts = self.count_bypass_unloads()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_paused(pending=1)
        self.assertEqual(cuts, [], 'the bypass was cut')
        self.assert_bypass_loaded()
        self.assert_error('no tool list')

    def test_resume_then_unloads_the_bypass_with_the_cut_and_finishes_the_change(self):
        self.start_on_the_bypass()
        cuts = self.count_bypass_unloads()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.resume()
        self.assertEqual(len(cuts), 1, 'Resume did not cut and unload the bypass')
        self.assert_paused(pending=1) # Its end still fills the path until a person pulls it out
        self.set_entry_sensor(False)
        self.resume()
        self.assertEqual(self.hh.errors, [])
        self.assert_gate_loaded(1)
        self.assertEqual(len(cuts), 1)

    def test_a_known_multi_tool_file_still_unloads_the_bypass_at_once(self):
        self.load_bypass()
        self.start_print()
        self.slicer_map()
        self.hh.gcode.errors.clear()
        cuts = self.count_bypass_unloads()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertEqual(len(cuts), 1)
        self.assert_paused(pending=1)

    def test_the_start_macro_leaves_it_unknown_without_a_tool_list(self):
        for referenced in ('', 'REFERENCED_TOOLS=!referenced_tools! ', 'REFERENCED_TOOLS="" '):
            self.gcode(
                'MMU_START_SETUP INITIAL_TOOL=0 %s'
                'TOOL_COLORS=ffffff,000000,000000,000000,ff0000 TOOL_TEMPS=220,220,220,220,240 '
                'TOOL_MATERIALS=PLA,PLA,PLA,PLA,PETG FILAMENT_NAMES=a,b,c,d,e' % referenced, settle=2.0)
            self.assertNotIn('single_tool_file', self.mmu.slicer_tool_map, repr(referenced))

    def test_the_start_macro_says_when_the_tool_list_is_known(self):
        self.gcode(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0,1 '
            'TOOL_COLORS=ffffff,000000,000000,000000,ff0000 TOOL_TEMPS=220,220,220,220,240 '
            'TOOL_MATERIALS=PLA,PLA,PLA,PLA,PETG FILAMENT_NAMES=a,b,c,d,e', settle=2.0)
        self.assertIs(self.mmu.slicer_tool_map['single_tool_file'], False)
        self.gcode(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0 '
            'TOOL_COLORS=ffffff,000000,000000,000000,ff0000 TOOL_TEMPS=220,220,220,220,240 '
            'TOOL_MATERIALS=PLA,PLA,PLA,PLA,PETG FILAMENT_NAMES=a,b,c,d,e', settle=2.0)
        self.assertIs(self.mmu.slicer_tool_map['single_tool_file'], True)


class TestRound3OptionOffToolMap(SlicerBypassCase):

    slicer_bypass_tool = 0

    def test_the_start_macro_adds_no_single_tool_file_with_the_option_off(self):
        self.gcode(
            'MMU_START_SETUP INITIAL_TOOL=0 REFERENCED_TOOLS=0 '
            'TOOL_COLORS=ffffff,000000,000000,000000 TOOL_TEMPS=220,220,220,220 '
            'TOOL_MATERIALS=PLA,PLA,PLA,PLA FILAMENT_NAMES=a,b,c,d', settle=2.0)
        self.assertNotIn('single_tool_file', self.status()['slicer_tool_map'])


class TestRound3Nits(SlicerBypassCase):
    """Round 3 nits"""

    def disable_entry_sensor(self):
        check_sensor = self.mmu.sensor_manager.check_sensor
        self.mmu.sensor_manager.check_sensor = lambda name, *a, **k: None if name == 'extruder' else check_sensor(name, *a, **k)

    def test_a_disabled_sensor_in_a_print_leaves_the_change_pending_for_resume(self):
        self.print_on_gate(0)
        self.disable_entry_sensor()
        self.gcode('MMU_CHANGE_TOOL TOOL=4', settle=5.0)
        self.assert_error('sensor is disabled')
        self.assert_error('press Resume')
        self.assert_paused(pending=4)
        self.assert_gate_loaded(0)

    def feed_after_clear(self, autoload):
        self.gcode('MMU_TEST_CONFIG bypass_autoload=%d' % autoload)
        self.mmu.select_bypass()
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.set_entry_sensor(False)
        self.gcode('MMU_BYPASS_CLEAR')
        self.assertFalse(self.mmu.bypass_path_unverified)
        debug = []
        log_debug = self.mmu.log_debug
        self.mmu.log_debug = lambda msg, *a, **k: (debug.append(msg), log_debug(msg, *a, **k))[1]
        return debug

    def test_feeding_the_bypass_with_autoload_off_marks_the_path_unverified_again(self):
        self.feed_after_clear(autoload=0)
        self.hh.sensor('extruder').set(True)
        self.hh.settle(3.0)
        self.assertTrue(self.mmu.bypass_path_unverified)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_feeding_the_bypass_with_autoload_refused_marks_the_path_unverified_again(self):
        debug = self.feed_after_clear(autoload=1)
        self.mmu.set_bypass_pending(4, FORM_TIP_SLICER, PURGE_SLICER)
        self.hh.sensor('extruder').set(True)
        self.hh.settle(3.0)
        self.assertTrue(self.mmu.bypass_path_unverified)
        self.assertTrue([m for m in debug if 'Ignoring extruder insertion' in m], debug)
        self.assertEqual([m for m in debug if 'MMU_BYPASS_CLEAR' in m], [], 'the refusal tells a person to clear a path they just filled')

    def test_the_retry_unload_heats_to_the_bypass_temperature_before_cutting(self):
        from extras.mmu.mmu_utils import MmuError
        self.hh.heat_extruder(245)
        self.print_on_bypass(bypass_temp=245, gate_temp=210)
        unload_bypass = self.mmu._unload_bypass
        targets = []
        def failing_first(*args, **kwargs):
            targets.append(self.heater_target())
            if len(targets) == 1:
                raise MmuError('cut failed') # Leaves the bypass loaded
            return unload_bypass(*args, **kwargs)
        self.mmu._unload_bypass = failing_first
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assert_paused(pending=1)
        self.assert_bypass_loaded()
        self.resume()
        self.assertEqual(len(targets), 2, targets)
        self.assertEqual(targets[1], 245, 'the retry cut at %s, not the bypass filament\'s own temperature' % targets[1])

    def test_confirming_the_path_closes_the_clear_bypass_dialog(self):
        self.mmu.set_bypass_path_unverified(True)
        self.gcode('MMU_SELECT GATE=1', settle=3.0)
        self.gcode('MMU_LOAD', settle=5.0) # Refused: offers the dialog
        self.assertTrue(self.mmu.error_dialog.active)
        self.set_entry_sensor(False)
        mark = len(self.hh.gcode.raw)
        self.gcode('MMU_BYPASS_CLEAR')
        self.assertTrue(any('action:prompt_end' in m for m in self.hh.gcode.raw[mark:]))
        self.assertFalse(self.mmu.error_dialog.active)

    def test_the_flush_uses_the_configured_filament_diameter(self):
        import math
        extruder = self.hh.printer.lookup_object(self.mmu.mmu_unit().extruder_name())
        extruder.filament_area = math.pi * (2.85 / 2) ** 2
        self.print_on_bypass()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.set_entry_sensor(False)
        volumes = []
        purge = self.mmu.purge_standalone
        def recorded(extruder_only=False):
            if extruder_only:
                volumes.append(self.mmu.toolchange_purge_volume)
            return purge(extruder_only=extruder_only)
        self.mmu.purge_standalone = recorded
        self.resume()
        entry_to_gears = self.mmu.mmu_unit().toolhead_wrapper.p.toolhead_entry_to_extruder or 50.
        self.assertEqual(len(volumes), 1)
        self.assertAlmostEqual(volumes[0] / extruder.filament_area, entry_to_gears + 20., places=1)


class OtherMachineChecks:
    """The option on, on other kinds of MMU than the QIDI Box: the handshake does not depend on the machine"""

    PROFILE = None
    NUM_GATES = None

    def setUp(self):
        self.hh = session(self.PROFILE)
        self.addCleanup(self.hh.close)
        self.hh.boot(calibrate=True)
        self.assertEqual(self.hh.errors, [], 'bootup was not clean')
        self.mmu = self.hh.mmu
        self.assertEqual(self.mmu.p.slicer_bypass_tool, 1, 'the profile did not turn the option on: the test is vacuous')
        self.assertEqual(self.mmu.num_gates, self.NUM_GATES)
        self.hh.run_gcode('MMU_TEST_CONFIG bypass_autoload=0')
        self.hh.heat_extruder(220)
        for gate in range(2):
            self.hh.place_filament(gate)
            self.gcode('MMU_PRELOAD GATE=%d' % gate)
        self.assertEqual(self.hh.errors, [], 'preload was not clean')

    def gcode(self, script, settle=3.0):
        self.hh.run_gcode(script)
        self.hh.settle(settle)

    def set_entry_sensor(self, value):
        with self.hh.quiet_sensors():
            self.hh.sensor('extruder').set(value)

    def start_print_on_gate_0(self):
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=6.0)
        self.assertEqual((self.mmu.gate_selected, self.mmu.filament_pos), (0, FILAMENT_POS_LOADED), self.hh.errors)
        self.hh.printer.lookup_object('print_stats').set_state('printing')
        self.gcode('MMU_PRINT_START', settle=1.0)
        self.hh.gcode.errors.clear()

    def test_the_bypass_is_the_tool_after_the_last_gate(self):
        self.assertEqual(self.mmu.bypass_tool(), self.NUM_GATES)
        self.assertEqual(self.mmu.get_status(0)['bypass_tool'], self.NUM_GATES)
        self.assertIn('T%d' % self.NUM_GATES, self.hh.gcode.ready_gcode_handlers)

    def test_a_change_to_the_bypass_unloads_the_gate_then_waits_for_a_person(self):
        self.start_print_on_gate_0()
        self.gcode('T%d' % self.NUM_GATES, settle=6.0)
        self.assertTrue(self.mmu.is_mmu_paused(), self.hh.errors)
        self.assertEqual(self.mmu.bypass_pending_tool, self.NUM_GATES)
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)
        self.assertIn('Feed the bypass filament', '\n'.join(self.hh.errors))
        self.resume_and_expect_pause_still_waiting()

    def resume_and_expect_pause_still_waiting(self):
        self.hh.gcode.errors.clear()
        self.gcode('RESUME', settle=3.0) # Nothing fed: the sensor vetoes
        self.assertIn('Feed the bypass filament', '\n'.join(self.hh.errors))
        self.assertTrue(self.mmu.is_mmu_paused())
        self.assertEqual(self.mmu.bypass_pending_tool, self.NUM_GATES)

    def test_a_change_from_the_bypass_to_a_gate_waits_for_the_path_and_resume_finishes_it(self):
        self.start_print_on_gate_0()
        self.gcode('MMU_UNLOAD', settle=6.0)
        self.mmu.select_bypass() # Selected and empty (a loaded bypass has no filament in the simulator's model)
        self.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED, silent=True)
        self.set_entry_sensor(True)
        self.hh.gcode.errors.clear()
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=6.0)
        self.assertTrue(self.mmu.is_mmu_paused(), self.hh.errors)
        self.assertEqual(self.mmu.bypass_pending_tool, 1)
        self.assertIn('Pull out any bypass filament', '\n'.join(self.hh.errors))
        self.set_entry_sensor(False)
        self.hh.gcode.errors.clear()
        self.gcode('RESUME', settle=8.0)
        self.assertEqual(self.hh.errors, [])
        self.assertEqual((self.mmu.gate_selected, self.mmu.filament_pos), (1, FILAMENT_POS_LOADED))
        self.assertFalse(self.mmu.is_mmu_paused())
        self.assertEqual(self.mmu.bypass_pending_tool, -1)


class TestErcfWithTheOption(OtherMachineChecks, unittest.TestCase):
    """A type A MMU (ERCF: a selector, an encoder, a toolhead sensor)"""

    PROFILE = profiles.ERCF_MMU_CUTTER.derive('ercf_slicer_bypass', syms={
        'PARAM_HAS_BYPASS': True, 'PARAM_SLICER_BYPASS_TOOL': 1, 'PARAM_BYPASS_RUNOUT': 1})
    NUM_GATES = 8


class TestEncoderMachineWithTheOption(OtherMachineChecks, unittest.TestCase):
    """A BoxTurtle with an encoder, and the bypass loads and unloads through a whole round trip"""

    PROFILE = profiles.ENCODER.derive('encoder_slicer_bypass', syms={
        'PARAM_HAS_BYPASS': True, 'PARAM_SLICER_BYPASS_TOOL': 1, 'PARAM_BYPASS_RUNOUT': 1,
        'MMU_HAS_SENSOR_EXTRUDER': True, 'PIN_EXTRUDER_SENSOR': 'PG14'})
    NUM_GATES = 4

    def test_a_round_trip_through_the_bypass_with_resume_finishing_each_step(self):
        self.start_print_on_gate_0()
        self.gcode('T4', settle=6.0)
        self.assertEqual(self.mmu.bypass_pending_tool, 4)
        self.set_entry_sensor(True)
        self.hh.gcode.errors.clear()
        self.gcode('RESUME', settle=6.0)
        self.assertEqual(self.hh.errors, [])
        self.assertEqual((self.mmu.gate_selected, self.mmu.filament_pos), (TOOL_GATE_BYPASS, FILAMENT_POS_LOADED))
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=6.0)
        self.assertEqual(self.mmu.bypass_pending_tool, 1)
        self.set_entry_sensor(False)
        self.hh.gcode.errors.clear()
        self.gcode('RESUME', settle=8.0)
        self.assertEqual(self.hh.errors, [])
        self.assertEqual((self.mmu.gate_selected, self.mmu.filament_pos), (1, FILAMENT_POS_LOADED))
        self.assertFalse(self.mmu.is_mmu_paused())


class TestOptionOffOnOtherMachines(unittest.TestCase):
    """The option is off by default: from boot, on machines that are not the QIDI, nothing of the handshake exists"""

    def check(self, profile):
        hh = session(profile)
        self.addCleanup(hh.close)
        hh.boot(calibrate=True)
        self.assertEqual(hh.errors, [], 'bootup was not clean')
        mmu = hh.mmu
        self.assertEqual(mmu.p.slicer_bypass_tool, 0)
        self.assertEqual(mmu.bypass_tool(), -1)
        self.assertEqual(mmu.get_status(0)['bypass_tool'], -1)
        self.assertFalse(mmu.bypass_path_unverified)
        self.assertFalse(mmu.bypass_flush_owed)
        self.assertIsNone(mmu.var_manager.get('mmu_state_bypass_path_unverified', None))
        self.assertIsNone(mmu.var_manager.get('mmu_state_bypass_flush_owed', None))
        self.assertNotIn('T%d' % mmu.num_gates, hh.gcode.ready_gcode_handlers)
        if mmu.mmu_machine.unit_with_bypass is not None:
            mmu.select_bypass() # Selecting the bypass sets nothing
            self.assertFalse(mmu.bypass_path_unverified)
            self.assertFalse(mmu.bypass_flush_owed)
        mmu.guard_load_sequence(False) # No guard
        mmu.check_gate_load_allowed(sensor_veto=True)
        self.assertEqual(mmu.bypass_pending_tool, -1)
        hh.run_gcode('MMU_BYPASS_CLEAR')
        self.assertEqual(hh.errors, [])

    def test_an_encoder_machine(self):
        self.check(profiles.ENCODER)

    def test_a_tradrack(self):
        self.check(profiles.TRADRACK)

    def test_a_boxturtle(self):
        self.check(profiles.BOXTURTLE_TEST)


if __name__ == '__main__':
    unittest.main()
