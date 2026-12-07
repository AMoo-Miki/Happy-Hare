# Happy Hare MMU Software
#
# Goal: Bypass selection (and the filament in it) must survive a restart on a physical selector
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#

import logging
import unittest

from test.hh import profiles, session
from test.test_mmu_persisted_gate_lists import PersistedGateListsTestCase, read_vars_file

logging.getLogger().setLevel(logging.CRITICAL)

TOOL_GATE_BYPASS = -2
FILAMENT_POS_UNLOADED = 0
FILAMENT_POS_LOADED = 10

# QIDI Box on a Plus4 with its rear spool path as the bypass. The hall-effect extruder entry
# sensor, ~45mm above the gears, is the bypass's only sensor
PLUS4_BYPASS = profiles.QIDI_PLUS4.derive('qidi_plus4_bypass_restart', syms={'PARAM_HAS_BYPASS': True})

# Vars as in issue #1517: tradrack restarted with bypass selected and filament loaded.
# last_pos was never written, and bypass offset is the -1 placeholder.
OFFSETS = [0.0, 17.0, 34.0, 51.0, 68.0, 85.0, 102.0, 119.0, 136.0, 153.0, 170.0, 187.0]


class TestBypassSurvivesRestart(PersistedGateListsTestCase):

    def boot_with_bypass(self, bypass_offset):
        self.boot('tradrack', {
            'mmu_state_gate_selected': TOOL_GATE_BYPASS,
            'mmu_state_tool_selected': TOOL_GATE_BYPASS,
            'mmu_state_filament_pos': FILAMENT_POS_LOADED,
            'mmu_unit0_selector_offsets': OFFSETS,
            'mmu_unit0_selector_bypass_offset': bypass_offset,
            'mmu_unit0_selector_last_pos': None,
        }, calibrate=True)

    def test_bypass_is_reselected_after_restart(self):
        self.boot_with_bypass(-1)
        self.assertEqual((self.mmu.gate_selected, self.mmu.tool_selected),
                         (TOOL_GATE_BYPASS, TOOL_GATE_BYPASS),
                         '\n'.join(self.hh.console[-40:]))

    def test_bypass_is_reselected_after_restart_with_calibrated_bypass(self):
        self.boot_with_bypass(204.0)
        self.assertEqual((self.mmu.gate_selected, self.mmu.tool_selected),
                         (TOOL_GATE_BYPASS, TOOL_GATE_BYPASS),
                         '\n'.join(self.hh.console[-40:]))


class TestBypassUnloadSurvivesRestart(unittest.TestCase):
    """
    A bypass unload (cut before the extruder) leaves the free filament end in the extruder
    entry sensor for the user to pull out. Klipper restarted before they did must not turn
    that back into a loaded bypass: the sensor is before the gears, so it can't overrule the
    unload Happy Hare recorded.
    """

    def boot(self, vars_file=None, filament_at_entry=False):
        hh = session(PLUS4_BYPASS)
        if vars_file is not None:
            hh._mmu_vars_copy = lambda: vars_file   # The previous session's mmu_vars.cfg

        def cover_entry_sensor():
            with hh.quiet_sensors():
                hh.sensor('extruder').set(True)

        hh.boot(calibrate=True,
                pre_bootup=cover_entry_sensor if filament_at_entry else None)
        self.addCleanup(hh.close)
        self.assertEqual(hh.errors, [], 'bootup was not clean')
        return hh

    def saved_filament_pos(self, hh):
        hh.settle(1.0)
        return read_vars_file(hh.save_variables.filename)['mmu_state_filament_pos']

    def restart_with_bypass(self, filament_pos):
        hh = self.boot()
        hh.mmu.select_bypass()
        hh.mmu.set_filament_pos_state(FILAMENT_POS_LOADED, silent=True)
        hh.mmu.set_filament_pos_state(filament_pos, silent=True)    # A change, so it is saved
        self.assertEqual(self.saved_filament_pos(hh), filament_pos)
        return self.boot(hh.save_variables.filename, filament_at_entry=True)

    def test_unloaded_bypass_with_its_end_at_the_entry_sensor_stays_unloaded(self):
        hh = self.restart_with_bypass(FILAMENT_POS_UNLOADED)
        self.assertTrue(hh.sensor('extruder').present)
        self.assertEqual(hh.mmu.gate_selected, TOOL_GATE_BYPASS)
        self.assertEqual(hh.mmu.filament_pos, FILAMENT_POS_UNLOADED, '\n'.join(hh.console[-30:]))
        self.assertEqual(self.saved_filament_pos(hh), FILAMENT_POS_UNLOADED)

    def test_loaded_bypass_stays_loaded(self):
        hh = self.restart_with_bypass(FILAMENT_POS_LOADED)
        self.assertEqual(hh.mmu.filament_pos, FILAMENT_POS_LOADED)
        self.assertEqual(self.saved_filament_pos(hh), FILAMENT_POS_LOADED)

    def test_bypass_unload_then_restart_before_the_end_is_pulled_out(self):
        hh = self.boot()
        mmu = hh.mmu
        hh.run_gcode('MMU_TEST_CONFIG bypass_autoload=0')
        hh.heat_extruder(220)
        mmu.select_bypass()
        with hh.quiet_sensors():
            hh.sensor('extruder').set(True)
        mmu.set_filament_pos_state(FILAMENT_POS_LOADED, silent=True)

        hh.run_gcode('MMU_UNLOAD')
        hh.settle(2.0)
        self.assertEqual(mmu.filament_pos, FILAMENT_POS_UNLOADED, '\n'.join(hh.console[-30:]))
        self.assertEqual(self.saved_filament_pos(hh), FILAMENT_POS_UNLOADED)

        hh = self.boot(hh.save_variables.filename, filament_at_entry=True)
        self.assertEqual(hh.mmu.gate_selected, TOOL_GATE_BYPASS)
        self.assertEqual(hh.mmu.filament_pos, FILAMENT_POS_UNLOADED, '\n'.join(hh.console[-30:]))
        self.assertEqual(self.saved_filament_pos(hh), FILAMENT_POS_UNLOADED)


if __name__ == '__main__':
    unittest.main()
