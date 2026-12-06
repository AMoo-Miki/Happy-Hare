# Happy Hare test harness - pre-load/pre-unload macros for extruder-only and bypass moves.
#
# extruder_only_macros (default 0) makes extruder-only and bypass loads and unloads run the
# pre_load_macro / pre_unload_macro too, so they park where full loads and unloads do (e.g. over
# a purge chute) before they purge or form/cut a tip. With 0 they skip both, as upstream does.
#
#   ./venv/bin/python -m unittest test.test_mmu_extruder_only_macros
#
# This file may be distributed under the terms of the GNU GPLv3 license.

import logging
import unittest

from test.hh import profiles, session

logging.getLogger().setLevel(logging.CRITICAL)

FILAMENT_POS_LOADED = 10
TOOL_GATE_BYPASS = -2

PLUS4_BYPASS = profiles.QIDI_PLUS4.derive('qidi_plus4_bypass_macros', syms={'PARAM_HAS_BYPASS': True})


class ExtruderOnlyMacrosCase(unittest.TestCase):

    extruder_only_macros = 1

    def setUp(self):
        self.hh = session(PLUS4_BYPASS)
        self.addCleanup(self.hh.close)
        self.hh.boot(calibrate=True)
        self.assertEqual(self.hh.errors, [], 'bootup was not clean')
        self.mmu = self.hh.mmu
        self.gcode('MMU_TEST_CONFIG extruder_only_macros=%d bypass_autoload=0' % self.extruder_only_macros)
        self.assertEqual(self.mmu.p.extruder_only_macros, self.extruder_only_macros)
        self.hh.heat_extruder(220)

        self.macros = []
        original = self.mmu.wrap_gcode_command
        def spy(command, *args, **kwargs):
            if command:
                self.macros.append(command.split()[0])
            return original(command, *args, **kwargs)
        self.mmu.wrap_gcode_command = spy

    def gcode(self, script, settle=0.5):
        self.hh.run_gcode(script)
        self.hh.settle(settle)

    def select_bypass(self, loaded):
        self.mmu.select_bypass()
        with self.hh.quiet_sensors():
            self.hh.sensor('extruder').set(loaded)
        if loaded:
            self.mmu.set_filament_pos_state(FILAMENT_POS_LOADED, silent=True)
        self.assertEqual(self.mmu.gate_selected, TOOL_GATE_BYPASS)


class TestDefaultIsUnchanged(ExtruderOnlyMacrosCase):

    extruder_only_macros = 0

    def test_bypass_load_skips_the_pre_load_macro(self):
        self.select_bypass(loaded=False)
        self.gcode('MMU_LOAD', settle=2.0)
        self.assertNotIn(self.mmu.p.pre_load_macro, self.macros)

    def test_bypass_unload_skips_the_pre_unload_macro(self):
        self.select_bypass(loaded=True)
        self.gcode('MMU_UNLOAD', settle=2.0)
        self.assertNotIn(self.mmu.p.pre_unload_macro, self.macros)


class TestExtruderOnlyMacros(ExtruderOnlyMacrosCase):

    def test_bypass_load_runs_the_pre_load_macro(self):
        self.select_bypass(loaded=False)
        self.gcode('MMU_LOAD', settle=2.0)
        self.assertIn(self.mmu.p.pre_load_macro, self.macros)

    def test_bypass_unload_runs_the_pre_unload_macro(self):
        self.select_bypass(loaded=True)
        self.gcode('MMU_UNLOAD', settle=2.0)
        self.assertIn(self.mmu.p.pre_unload_macro, self.macros)

    def test_the_pre_unload_macro_runs_before_the_tip_is_formed(self):
        self.select_bypass(loaded=True)
        self.gcode('MMU_UNLOAD', settle=2.0)
        self.assertIn(self.mmu.p.form_tip_macro, self.macros)
        self.assertLess(self.macros.index(self.mmu.p.pre_unload_macro),
                        self.macros.index(self.mmu.p.form_tip_macro))

    def test_a_gate_load_runs_the_pre_load_macro_once(self):
        self.hh.place_filament(0, position=-40.0)
        self.gcode('MMU_PRELOAD GATE=0')
        self.gcode('MMU_SELECT GATE=0')
        self.gcode('MMU_LOAD', settle=3.0)
        self.assertEqual(self.macros.count(self.mmu.p.pre_load_macro), 1)


if __name__ == '__main__':
    unittest.main()
