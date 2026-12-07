# Happy Hare test harness - filament state after MMU_COLD_PULL.
#
# The cold pull retracts 150mm with the extruder alone while the user pulls, taking the
# filament out of the extruder. Happy Hare must stop believing it is loaded, or the next load
# or toolchange starts from the nozzle: the bypass is unloaded (the user takes the filament
# out), a gate's filament is somewhere back up the bowden. Filament Happy Hare never had in the
# extruder (a separate piece, as the macro's notes describe) leaves the state alone.
#
#   ./venv/bin/python -m unittest test.test_mmu_cold_pull
#
# This file may be distributed under the terms of the GNU GPLv3 license.

import logging
import unittest

from test.hh import profiles, session
from test.test_mmu_persisted_gate_lists import read_vars_file

logging.getLogger().setLevel(logging.CRITICAL)

FILAMENT_POS_UNLOADED = 0
FILAMENT_POS_IN_BOWDEN = 3
FILAMENT_POS_LOADED = 10
TOOL_GATE_BYPASS = -2
TIP_AT_GATE = -40.0

PLUS4_BYPASS = profiles.QIDI_PLUS4.derive('qidi_plus4_bypass_cold_pull', syms={'PARAM_HAS_BYPASS': True})

# Temperatures the harness heater reaches at once (see test_mmu_extruder_heating)
COLD_PULL = ('MMU_COLD_PULL MATERIAL=PLA HOT_TEMP=180 COLD_TEMP=170 PULL_TEMP=175 '
             'MIN_EXTRUDE_TEMP=175 CLEAN_LENGTH=2')


class ColdPullCase(unittest.TestCase):

    def setUp(self):
        self.hh = session(PLUS4_BYPASS)
        self.addCleanup(self.hh.close)
        self.hh.boot(calibrate=True)
        self.assertEqual(self.hh.errors, [], 'bootup was not clean')
        self.mmu = self.hh.mmu
        self.gcode('MMU_TEST_CONFIG bypass_autoload=0')
        self.hh.heat_extruder(220)
        self.hh.printer.harness_macro_effects['MMU_COLD_PULL'] = lambda macro, gcmd: macro.run_body(gcmd)

    def gcode(self, script, settle=0.5):
        self.hh.run_gcode(script)
        self.hh.settle(settle)

    def cold_pull(self):
        self.gcode(COLD_PULL, settle=2.0)
        self.assertEqual(self.hh.errors, [], 'cold pull was not clean')
        self.hh.heat_extruder(220)  # The macro leaves the heater off

    def saved_filament_pos(self):
        self.hh.settle(1.0)
        return read_vars_file(self.hh.save_variables.filename)['mmu_state_filament_pos']

    def entry_sensor(self, present):
        with self.hh.quiet_sensors():
            self.hh.sensor('extruder').set(present)

    def load_gate(self, gate):
        self.hh.place_filament(gate, position=TIP_AT_GATE)
        self.gcode('MMU_PRELOAD GATE=%d' % gate)
        self.gcode('MMU_SELECT GATE=%d' % gate)
        self.gcode('MMU_LOAD', settle=3.0)
        self.assertEqual(self.hh.errors, [], 'load was not clean')
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)


class TestColdPullFromTheBypass(ColdPullCase):

    def setUp(self):
        super().setUp()
        self.mmu.select_bypass()
        self.entry_sensor(True)
        self.mmu.set_filament_pos_state(FILAMENT_POS_LOADED, silent=True)
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)

    def test_the_bypass_is_unloaded_afterwards(self):
        self.cold_pull()
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)
        self.assertEqual(self.saved_filament_pos(), FILAMENT_POS_UNLOADED)

    def test_the_next_bypass_load_loads(self):
        self.cold_pull()
        self.entry_sensor(False)        # The user takes the pulled filament out
        self.entry_sensor(True)         # and feeds new filament to the extruder
        self.gcode('MMU_LOAD', settle=3.0)
        self.assertNotIn('Filament already loaded', '\n'.join(self.hh.console[-20:]))
        self.assertEqual(self.hh.errors, [], 'load was not clean')
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)


class TestColdPullFromAGate(ColdPullCase):

    def test_the_gate_filament_is_back_in_the_bowden_afterwards(self):
        self.load_gate(0)
        self.cold_pull()
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_IN_BOWDEN)
        self.assertEqual(self.mmu.gate_selected, 0)

    def test_the_next_toolchange_unloads_and_reloads(self):
        self.load_gate(0)
        self.cold_pull()
        self.gcode('MMU_CHANGE_TOOL TOOL=0', settle=5.0)
        self.assertEqual(self.hh.errors, [], 'toolchange was not clean')
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def test_a_separate_piece_leaves_an_unloaded_gate_unloaded(self):
        self.gcode('MMU_SELECT GATE=0')
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)
        self.cold_pull()
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_UNLOADED)


if __name__ == '__main__':
    unittest.main()
