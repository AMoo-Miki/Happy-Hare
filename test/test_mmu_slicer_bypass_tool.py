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
        self.assertTrue(any('Pull its filament out' in e for e in self.hh.errors), self.hh.errors)
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)

        # With the bypass filament pulled out, the same tool change loads the gate
        with self.hh.quiet_sensors():
            self.hh.sensor('extruder').set(False)
        self.gcode('MMU_CHANGE_TOOL TOOL=1', settle=5.0)
        self.assertEqual(self.mmu.gate_selected, 1)
        self.assertEqual(self.mmu.tool_selected, 1)
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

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
        self.assertEqual(len(pv), 4)
        self.assertEqual(pv[1][2], 1 * 5 + 2) # x=to_tool, y=from_tool, as for gate tools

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


if __name__ == '__main__':
    unittest.main()
