# Happy Hare test harness - encoder validation of the final load to the nozzle.
#
# The last extruder load move is synced (gear+extruder), so a sync-feedback buffer's travel
# can absorb gear push when the extruder fails to grip and the encoder still reads movement.
# When the buffer's own grip check (toolhead_entry_tension_test) has confirmed the extruder
# is pulling, only the shortfall test is skipped: no movement at all still fails the load.
#
# A cut fragment left in the hotend is only taken up by a load that passes this validation, so
# a failed load keeps it for the retry.
#
#   ./venv/bin/python -m unittest test.test_mmu_extruder_load
#
# This file may be distributed under the terms of the GNU GPLv3 license.

import logging
import unittest
from unittest.mock import patch

from test.hh import profiles, session

logging.getLogger().setLevel(logging.CRITICAL)

FILAMENT_POS_LOADED = 10
TIP_AT_GATE = -40.0
NOZZLE_MOVE = 'Loading filament to nozzle'
SKIPPED = 'Skipping encoder shortfall check'


class ExtruderLoadTestCase(unittest.TestCase):
    PROFILE = None
    SESSION_KWARGS = {}
    GRIP_CHECK = None   # Console text proving the buffer grip check ran

    def setUp(self):
        self.start_session(self.PROFILE)

    def start_session(self, profile):
        self.hh = session(profile, **self.SESSION_KWARGS)
        self.hh.boot(calibrate=True)
        self.assertEqual(self.hh.errors, [], 'bootup was not clean')
        self.mmu = self.hh.mmu
        self.hh.place_filament(0, position=TIP_AT_GATE)
        self.hh.run_gcode('MMU_PRELOAD GATE=0')
        self.assertEqual(self.hh.errors, [], 'preload was not clean')
        self.hh.heat_extruder(220)
        self.mmu.select_gate(0)
        self.hh.run_gcode('MMU_TEST_CONFIG log_level=2')

    def tearDown(self):
        self.hh.close()

    def load_with_encoder_reading(self, fraction):
        """MMU_LOAD with the encoder seeing only `fraction` of the final move to the nozzle"""
        move_filament = self.mmu.move_filament
        traces = []
        self.nozzle_move_lengths = []
        start = len(self.hh.console)

        def under_read(trace_str, dist, *args, **kwargs):
            traces.append(trace_str)
            actual, homed, measured, delta = move_filament(trace_str, dist, *args, **kwargs)
            if trace_str == NOZZLE_MOVE:
                self.nozzle_move_lengths.append(abs(actual))
                measured = abs(actual) * fraction
                delta = abs(actual) - measured
            return actual, homed, measured, delta

        with patch.object(self.mmu, 'move_filament', side_effect=under_read):
            self.hh.run_gcode('MMU_LOAD')
        self.assertIn(NOZZLE_MOVE, traces, 'never made the final move to the nozzle')
        return '\n'.join(self.hh.console[start:])

    def nozzle_failures(self, reason='Move to nozzle failed'):
        return [e for e in self.hh.errors if reason in e]


class GripCheckCases:

    def test_grip_confirmed_by_buffer_skips_the_shortfall_check(self):
        console = self.load_with_encoder_reading(0.1)
        self.assertIn(self.GRIP_CHECK, console)
        self.assertIn(SKIPPED, console)
        self.assertEqual(self.nozzle_failures(), [])
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def test_encoder_check_still_runs_without_the_grip_check(self):
        self.hh.run_gcode('MMU_TEST_CONFIG toolhead_entry_tension_test=0')
        console = self.load_with_encoder_reading(0.1)
        self.assertNotIn(self.GRIP_CHECK, console)
        self.assertNotIn(SKIPPED, console)
        self.assertTrue(self.nozzle_failures('sufficient movement'), self.hh.errors)
        self.assertNotEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def test_no_movement_still_fails_after_grip_confirmed(self):
        self.hh.run_gcode('MMU_TEST_CONFIG toolhead_move_error_tolerance=100')
        console = self.load_with_encoder_reading(0.0)
        self.assertIn(self.GRIP_CHECK, console)
        self.assertTrue(self.nozzle_failures('any movement'), self.hh.errors)
        self.assertNotEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def test_no_movement_ignored_on_a_short_move_after_grip_confirmed(self):
        # A compact buffer and short hotend leave a genuinely short final move
        # after the real grip check. Keep the normal 15 mm encoder threshold.
        self.hh.close()
        profile = profiles.get(self.PROFILE).derive(
            self.PROFILE + "_short_extruder",
            syms={
                "PARAM_BUFFER_MAXRANGE": 6,
                "PARAM_BUFFER_RANGE": 4,
                "PARAM_TOOLHEAD_EXTRUDER_TO_NOZZLE": 16,
            },
        )
        self.start_session(profile)
        self.assertEqual(self.mmu.mmu_unit().p.encoder_move_step_size, 15.)
        console = self.load_with_encoder_reading(0.0)
        self.assertEqual(len(self.nozzle_move_lengths), 1)
        self.assertGreater(self.nozzle_move_lengths[0], 0.)
        self.assertLessEqual(self.nozzle_move_lengths[0], 15.)
        self.assertIn(self.GRIP_CHECK, console)
        self.assertIn(SKIPPED, console)
        self.assertEqual(self.nozzle_failures(), [])
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)


class TestShortMoveOverALongBowden(ExtruderLoadTestCase):
    # QIDI Box on a Plus4: the encoder is the hub's motion sensor at the far end of the bowden,
    # with no buffer to confirm the grip and no toolhead sensor. A 62mm cut fragment in the
    # hotend leaves only 8mm to load, of which the encoder saw a single 3mm pulse (mmu.log)
    PROFILE = 'qidi_plus4'
    SHORT = 'Skipping encoder check'

    def leave_fragment(self, length):
        self.mmu.mmu_unit().extruder_wrapper.set_filament_cut_fragment(length, 'FF0000')

    def test_short_move_behind_a_fragment_loads_without_an_encoder_reading(self):
        self.leave_fragment(62.)
        tw = self.mmu.mmu_unit().toolhead_wrapper.p
        move = tw.toolhead_extruder_to_nozzle - 62. - tw.toolhead_residual_filament - tw.toolhead_ooze_reduction
        self.assertGreater(move, 0.)
        self.assertLessEqual(move, self.mmu.mmu_unit().p.encoder_move_step_size)

        # Less than the no-movement check accepts (as the single pulse was on the printer)
        console = self.load_with_encoder_reading(0.0)
        self.assertEqual(len(self.nozzle_move_lengths), 1)
        self.assertAlmostEqual(self.nozzle_move_lengths[0], move, places=1)
        self.assertIn(self.SHORT, console)
        self.assertEqual(self.nozzle_failures(), [])
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def test_full_length_move_still_fails_without_encoder_movement(self):
        console = self.load_with_encoder_reading(0.0)
        self.assertGreater(self.nozzle_move_lengths[0], self.mmu.mmu_unit().p.encoder_move_step_size)
        self.assertNotIn(self.SHORT, console)
        self.assertTrue(self.nozzle_failures('any movement'), self.hh.errors)
        self.assertNotEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)

    def test_full_length_move_still_fails_on_a_shortfall(self):
        self.load_with_encoder_reading(0.1)
        self.assertTrue(self.nozzle_failures('sufficient movement'), self.hh.errors)
        self.assertNotEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)


class TestCompressionBuffer(GripCheckCases, ExtruderLoadTestCase):
    # BoxTurtle two-switch buffer + encoder, homing to the extruder via compression
    PROFILE = 'encoder'
    GRIP_CHECK = 'Monitoring extruder entrance transition'


class TestProportionalBuffer(GripCheckCases, ExtruderLoadTestCase):
    # QuattroBox v2: Binky encoder + PSF-style proportional buffer
    PROFILE = 'quattrobox_v2'
    SESSION_KWARGS = {'virtual_nfc': True}
    GRIP_CHECK = 'extruder grip confirmed'


class TestCutFragmentSurvivesFailedLoad(ExtruderLoadTestCase):
    # QIDI Box on a Plus4: the hub's motion sensor is the encoder, no buffer, no toolhead sensor,
    # so the encoder alone validates the final move. A cut before the extruder left a fragment in
    # the hotend, which shortens that move and is purged once the load completes
    PROFILE = 'qidi_plus4'
    FRAGMENT = 30.0     # Leaves a final move long enough for the encoder check to apply

    def setUp(self):
        super().setUp()
        self.extruder = self.mmu.mmu_unit().extruder_wrapper
        self.extruder.set_filament_cut_fragment(self.FRAGMENT, 'FF0000')

    def persisted_fragment(self):
        from extras.mmu.mmu_constants import VARS_MMU_FILAMENT_CUT_FRAGMENT
        return self.mmu.var_manager.get(VARS_MMU_FILAMENT_CUT_FRAGMENT, None, self.extruder.name)

    def expected_nozzle_move(self):
        tw = self.mmu.mmu_unit().toolhead_wrapper.p
        return (tw.toolhead_extruder_to_nozzle - self.FRAGMENT
                - tw.toolhead_residual_filament - tw.toolhead_ooze_reduction)

    def test_failed_final_move_keeps_the_fragment(self):
        self.load_with_encoder_reading(0.0)
        self.assertTrue(self.nozzle_failures('any movement'), self.hh.errors)
        self.assertNotEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)
        # Still there to shorten the retry and to be purged by it, after a restart too
        self.assertEqual(self.extruder.filament_cut_fragment, self.FRAGMENT)
        self.assertEqual(self.persisted_fragment(), self.FRAGMENT)

    def test_completed_load_stops_short_of_the_fragment_and_clears_it(self):
        self.load_with_encoder_reading(1.0)
        self.assertEqual(self.nozzle_failures(), [])
        self.assertEqual(self.mmu.filament_pos, FILAMENT_POS_LOADED)
        self.assertAlmostEqual(self.nozzle_move_lengths[0], self.expected_nozzle_move(), places=1)
        self.assertEqual(self.extruder.filament_cut_fragment, 0.)
        self.assertEqual(self.persisted_fragment(), 0)


if __name__ == '__main__':
    unittest.main()
