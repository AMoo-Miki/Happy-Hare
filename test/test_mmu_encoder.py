# Happy Hare test harness - encoder-based gate homing.
#
# WHY THIS FILE EXISTS SEPARATELY FROM THE OTHER LOAD TESTS
#
# _home_to_gate has two branches that share almost nothing
# (extras/mmu/mmu_filament_movement.py:206). The endstop branch homes: it drives the
# gear motor until a switch closes and stops there. The encoder branch does not home at
# all - it makes a FIXED-LENGTH move and asks whether the filament moved, deciding
# "filament picked up" from motion rather than from position:
#
#     _, _, m, _ = self.move_filament(msg, profile.homing_max)   # always 200mm
#     if m > 6.0:  ... gate is AVAILABLE
#
# Everything downstream differs as a result. The gate reference point becomes the
# encoder wheel rather than a switch, so parking is measured from there; a failure is
# "no movement seen" rather than "endstop never triggered"; and the overshoot the
# caller has to unwind is a measured distance rather than zero. None of that is
# exercised by the switch-homed profiles.
#
# WHY A DERIVED PROFILE. None of the three shipped machine profiles (boxturtle,
# tradrack, emu) has an encoder, so this branch was dead to the harness. profiles.py
# adds `encoder` = BoxTurtle + MMU_HAS_ENCODER + gate_homing_endstop=encoder. That is
# only legitimate because the rendered [mmu_encoder] section comes out COMPLETE - every
# dependent parameter has a real default - which test_config_is_complete below asserts
# rather than assumes. The same trick applied to a proportional buffer produced a
# section Happy Hare could not parse, and was reverted.
#
# WHAT THE MODEL HAD TO GROW. An encoder reports MOTION, not presence, so a switch
# could not express it. filament.py gained an `mmu_encoder` position (+20, just past the
# gate, where ERCF-style machines put the wheel) and travel_over(), which returns how
# much of a move happened while filament COVERED that point. bootstrap turns that into
# real pulses through MCU_counter's callback, so Happy Hare's own _counter_callback
# accumulates the distance and drives the derived sensor.
#
#   ./venv/bin/python -m unittest test.test_mmu_encoder
#
# This file may be distributed under the terms of the GNU GPLv3 license.

import logging
import math
import re
import unittest

from test.hh import cfg, profiles, session
from test.hh.filament import TIP_ABSENT

logging.getLogger().setLevel(logging.CRITICAL)

FILAMENT_POS_UNLOADED = 0
FILAMENT_POS_LOADED = 10
GATE_EMPTY = 0
GATE_AVAILABLE = 1
GATE_AVAILABLE_FROM_BUFFER = 2
FILAMENT_POS_IN_BOWDEN = 3
FILAMENT_POS_UNKNOWN = -1

ENCODER_PIN = 'unit0:PA6'
ENCODER_AT = 20.0               # filament.DEFAULT_LAYOUT['mmu_encoder']
TIP_AT_GATE = -40.0
# mmu_filament_movement.py:219 - the encoder must see more than this to call it a pickup
MOTION_THRESHOLD = 6.0


class EncoderTestCase(unittest.TestCase):

    def setUp(self):
        self.hh = session('encoder')
        self.hh.boot()
        self.assertEqual(self.hh.errors, [], 'bootup was not clean')
        self.fil = self.hh.filament()
        self.encoder = self.hh.mmu.mmu_unit(0).encoder

    def tearDown(self):
        self.hh.close()

    def preload(self, gate=0, present=True):
        """Offer filament to a gate (or not) and run a preload."""
        if present:
            self.hh.place_filament(gate, position=TIP_AT_GATE)
        self.hh.run_gcode('MMU_PRELOAD GATE=%d' % gate)

    def trace(self):
        self.hh.mmu.p.log_level = 3
        return len(self.hh.console)


class TestEncoderProfile(EncoderTestCase):

    def test_gate_homing_uses_the_encoder(self):
        self.assertTrue(self.hh.mmu.has_encoder())
        self.assertEqual(self.hh.mmu.mmu_unit(0).p.gate_homing_endstop, 'encoder')

    def test_the_encoder_pin_is_bound_as_a_counter(self):
        """
        Not incidental: pulse_counter.MCU_counter is what claims the pin, so a binding of
        any other type would mean the encoder was wired up through something else.
        """
        self.hh.pins.assert_bound(ENCODER_PIN, 'counter')

    def test_config_is_complete(self):
        """
        The check that makes this derived profile honest. Enabling a feature outside the
        starter that ships it can leave dependent parameters blank, and a half-rendered
        section is worse than no coverage - it produces a machine that boots but behaves
        unlike any real one. Every [mmu_encoder] key must carry a value.
        """
        parser = cfg.assemble(cfg.render(profiles.ENCODER))
        section = 'mmu_encoder unit0'
        self.assertIn(section, parser.sections())
        blank = [k for k, v in parser.items(section) if not str(v).strip()]
        self.assertEqual(blank, [], 'unpopulated keys in [%s]' % section)
        self.assertGreater(self.encoder.resolution, 0)

    def test_runout_watchdog_is_active_only_during_printing(self):
        self.assertFalse(self.encoder.active)

        now = self.hh.reactor.monotonic()
        self.hh.printer.send_event('mmu:printing', now)
        self.assertTrue(self.encoder.active)

        self.hh.printer.send_event('mmu:not_printing', now)
        self.assertFalse(self.encoder.active)


class TestEncoderMeasuresTravel(EncoderTestCase):
    """
    The measurement primitive everything else rests on. If these are wrong, the homing
    tests below pass or fail for reasons that have nothing to do with Happy Hare.
    """

    def moved(self, distance, gate=0):
        """Run a bare gear move and return how far the encoder thought it went."""
        before = self.encoder.get_distance()
        self.hh.run_gcode('MMU_TEST_MOVE MOVE=%.1f MOTOR=gear' % distance)
        return self.encoder.get_distance() - before

    def test_travel_is_only_counted_while_filament_covers_the_wheel(self):
        """
        A move that starts short of the encoder contributes only the part after the
        filament arrives. Counting the whole move instead would make the motion test
        pass for a gate with no filament in it, which is the check under test.
        """
        self.preload()
        start = self.fil.tip[0]
        self.assertLess(start, ENCODER_AT, 'precondition: parked short of the encoder')
        measured = self.moved(200.0)
        self.assertAlmostEqual(measured, 200.0 - (ENCODER_AT - start),
                               delta=self.encoder.resolution)

    def test_an_empty_gate_turns_the_wheel_not_at_all(self):
        self.hh.run_gcode('MMU_SELECT GATE=0')
        self.assertEqual(self.fil.tip[0], TIP_ABSENT)
        self.assertEqual(self.moved(200.0), 0.0)

    def test_counting_is_direction_blind(self):
        """
        A pulse counter has no quadrature, so a retraction produces counts exactly like
        an advance and get_distance() only ever grows. Happy Hare knows the commanded
        direction and signs the result itself; an encoder that decremented on retraction
        would silently halve every unload measurement.
        """
        self.preload()
        self.moved(200.0)                       # get the filament past the wheel
        self.assertGreater(self.moved(-30.0), 0.0)

    def test_movement_triggers_the_derived_encoder_sensor(self):
        """
        register_as_sensor makes the encoder visible as a filament switch, driven from
        _counter_callback rather than from any pin. The harness deliberately does not
        own this sensor - it has no position in the layout - so seeing it change proves
        Happy Hare's own callback ran.
        """
        self.assertFalse(self.hh.sensor('unit0:encoder').present)
        self.preload()
        self.assertTrue(self.hh.sensor('unit0:encoder').present)

    def test_movement_stays_latched_until_flowguard_consumes_it(self):
        """
        MCU counter reports arrive every 100ms, while FlowGuard samples every 250ms.
        An empty counter report between a real pulse and the FlowGuard tick must not erase
        the pulse. v3 latched this flag; the virtual-endstop work accidentally stopped doing
        so in v4.
        """
        counter = self.hh.printer.harness_counters[ENCODER_PIN]
        self.encoder._movement = False

        counter.pulse(1)
        self.assertTrue(self.encoder._movement, 'real pulse did not set the movement latch')

        counter.pulse(0)
        self.assertTrue(self.encoder._movement, 'empty MCU sample erased unconsumed movement')


class TestGateHomingByMotion(EncoderTestCase):

    def test_the_encoder_branch_is_the_one_that_runs(self):
        at = self.trace()
        self.preload()
        entry = [l for l in self.hh.console[at:] if '_home_to_gate(' in l]
        self.assertTrue(entry, 'no _home_to_gate trace')
        self.assertIn('endstop=encoder', entry[0])

    def test_pickup_marks_the_gate_available(self):
        self.preload()
        self.assertEqual(self.hh.errors, [])
        self.assertEqual(self.hh.mmu.gate_status[0], GATE_AVAILABLE)

    def test_a_pickup_needs_more_than_the_motion_threshold(self):
        at = self.trace()
        self.preload()
        detected = [l for l in self.hh.console[at:] if 'load into encoder' in l]
        self.assertEqual(len(detected), 1, 'should have succeeded first time')
        self.assertGreater(self.encoder.get_distance(), MOTION_THRESHOLD)

    def test_parking_is_measured_from_the_encoder(self):
        """
        With no gate switch in the loop the encoder wheel becomes the reference point,
        so a parked filament sits gate_parking_distance BEHIND the encoder rather than
        behind the gate sensor. This is the visible consequence of the two branches
        using different references, and it is why the same machine parks at a different
        place depending on gate_homing_endstop.
        """
        self.preload()
        # gate_parking_distance is signed, and negative means "back toward the spool"
        parking = self.hh.mmu.mmu_unit(0).p.gate_parking_distance
        self.assertLess(parking, 0)
        self.assertAlmostEqual(self.fil.tip[0], ENCODER_AT + parking, delta=2.0)

    def test_an_empty_gate_fails_rather_than_reporting_a_pickup(self):
        self.preload(gate=1, present=False)
        self.assertTrue(self.hh.errors)
        self.assertIn('encoder', self.hh.errors[0].lower())
        self.assertEqual(self.hh.mmu.gate_status[1], GATE_EMPTY)

    def test_a_failed_pickup_is_retried(self):
        """
        The retry is not cosmetic - selector().filament_release() runs between attempts
        to let a mis-fed filament re-seat. Losing the loop would turn a recoverable
        mis-feed into a failed print.
        """
        at = self.trace()
        self.preload(gate=1, present=False)
        attempts = [l for l in self.hh.console[at:] if 'load into encoder' in l]
        self.assertGreater(len(attempts), 1, 'expected at least one retry')
        self.assertIn('Initial load into encoder', attempts[0])
        self.assertIn('Retry load into encoder', attempts[1])

    def test_a_failed_pickup_leaves_no_filament_behind(self):
        """
        Note the tip does not stay exactly at TIP_ABSENT: the gear motor really does
        turn for both attempts, so the model dutifully advances 400mm of nothing. The
        sentinel starts far enough away that this changes no sensor, which is the
        assertion that matters - a failed pickup must not leave the gate looking loaded.
        """
        self.preload(gate=1, present=False)
        self.assertFalse(self.hh.sensor('mmu_exit_1').present)
        self.assertLess(self.fil.tip[1], self.fil.layout['mmu_pre_gate'])


class TestLoadAndUnload(EncoderTestCase):
    """
    The whole sequence on an encoder machine, not just the gate step. Gate homing feeds
    its measured overshoot to the bowden load, so an error here compounds rather than
    cancelling out.
    """

    def setUp(self):
        super().setUp()
        self.preload()
        self.hh.heat_extruder(220)

    def test_tool_change_loads_to_the_toolhead(self):
        self.hh.run_gcode('MMU_CHANGE_TOOL TOOL=0')
        self.assertEqual(self.hh.errors, [])
        self.assertEqual(self.hh.mmu.filament_pos, FILAMENT_POS_LOADED)
        self.assertGreater(self.fil.tip[0], self.fil.layout['toolhead'])

    def test_unload_returns_the_filament_to_the_gate(self):
        self.hh.run_gcode('MMU_CHANGE_TOOL TOOL=0')
        self.hh.run_gcode('MMU_UNLOAD')
        self.assertEqual(self.hh.errors, [])
        self.assertEqual(self.hh.mmu.filament_pos, FILAMENT_POS_UNLOADED)
        self.assertLess(self.fil.tip[0], ENCODER_AT)

    def test_the_encoder_keeps_measuring_through_a_whole_tool_change(self):
        self.encoder.reset_counts()
        self.hh.run_gcode('MMU_CHANGE_TOOL TOOL=0')
        # A full load is the best part of a metre of filament past the wheel; the exact
        # figure depends on bowden calibration, so assert the order of magnitude only.
        self.assertGreater(self.encoder.get_distance(),
                           self.fil.layout['extruder_entry'] / 2)

    def test_small_extrusion_moves_add_up_on_the_encoder(self):
        self.hh.run_gcode('MMU_CHANGE_TOOL TOOL=0')
        self.encoder.reset_counts()
        self.hh.run_gcode('M83\n' + 'G1 E0.1 F300\n' * 100)
        self.assertAlmostEqual(self.encoder.get_distance(), 10., delta=self.encoder.resolution)

    def test_the_gate_keeps_normal_buffered_availability_after_a_round_trip(self):
        self.hh.run_gcode('MMU_CHANGE_TOOL TOOL=0')
        self.hh.run_gcode('MMU_UNLOAD')
        self.assertEqual(self.hh.mmu.gate_status[0], GATE_AVAILABLE_FROM_BUFFER)


class TestClogDetectionLength(EncoderTestCase):
    """
    The calibrated clog detection length is PERSISTED by the calibrator and PULLED by the
    encoder in enable_flowguard(). It used to travel the other way - the calibrator called
    encoder.set_clog_detection_length() - and that method went away with the flowguard
    cleanup, leaving a call to nothing. Anything asking for a push (MMU_CALIBRATE_BOWDEN,
    MMU_TEST_CONFIG) took Klipper down with an AttributeError. Both entry points are covered
    here, and so is the pull, because with the push gone the pull is the only way a
    calibrated length ever reaches a running encoder.
    """

    CDL = 25.0

    def setUp(self):
        super().setUp()
        self.unit = self.hh.mmu.mmu_unit(0)
        self.calibrator = self.unit.calibrator

    def test_persisting_with_push_stays_inside_the_calibrator(self):
        """The line that crashed. push=True persists and flushes, and touches nothing else."""
        self.calibrator.update_clog_detection_length(self.CDL, push=True)
        self.assertEqual(self.calibrator.get_clog_detection_length(), self.CDL)

    def test_mmu_test_config_can_set_the_clog_length(self):
        """
        The second push=True caller. A separate route into the same defect, and the one a
        user reaches without running a calibration at all.
        """
        self.hh.run_gcode('MMU_TEST_CONFIG calibrated_encoder_clog_length=%.1f' % self.CDL)
        self.assertEqual(self.hh.errors, [])
        self.assertEqual(self.calibrator.get_clog_detection_length(), self.CDL)

    def test_the_encoder_pulls_the_calibrated_length_when_flowguard_enables(self):
        """
        What replaces the push. If this regresses, the persisted value simply never arrives
        and nothing complains. The shipped encoder profile has flowguard_encoder_mode=0, and
        only AUTOMATIC (2) consults the calibrated value - static mode uses the configured
        flowguard_encoder_max_motion - so the mode has to be set first.
        """
        self.hh.run_gcode('MMU_TEST_CONFIG flowguard_encoder_mode=2')
        self.calibrator.update_clog_detection_length(self.CDL, push=True)
        self.assertTrue(self.encoder.enable_flowguard(self.unit))
        self.assertEqual(self.encoder.get_clog_detection_length(), self.CDL)

    def test_calibrate_bowden_saves_a_clog_length(self):
        """
        The command from the original traceback, end to end. It derives a recommended clog
        length from the measured bowden length and saves it with push=True, which is exactly
        where it used to die - and it dies outside the MmuError handler, so the failure was
        a shutdown rather than a paused print.
        """
        self.preload()
        self.hh.run_gcode('MMU_CALIBRATE_BOWDEN BOWDEN_LENGTH=500 REPEATS=1')
        self.assertEqual(self.hh.errors, [])
        self.assertEqual(
            self.calibrator.get_clog_detection_length(),
            self.calibrator.calc_clog_detection_length(self.calibrator.get_bowden_length())
        )

    def test_persisting_statistics_does_not_revert_the_clog_length(self):
        """
        _persist_gate_statistics used to copy the encoder's LIVE detection length back over
        the persisted one in auto mode, with no check that the encoder had caught up. Any
        calibrator-side write the encoder had not pulled yet was silently reverted by the
        next command that persisted statistics - two commands, no print, no setup. The
        encoder notifies the calibrator itself when auto-tuning moves the value
        (mmu_encoder.py:288), so the write-back was redundant as well as harmful.
        """
        self.hh.run_gcode('MMU_TEST_CONFIG flowguard_encoder_mode=2')
        self.hh.run_gcode('MMU_TEST_CONFIG calibrated_encoder_clog_length=30')
        self.hh.run_gcode('MMU_STATS RESET=1')
        self.assertEqual(self.hh.errors, [])
        self.assertEqual(self.calibrator.get_clog_detection_length(), 30.0)

    def test_effective_length_is_the_calibrated_one_while_flowguard_is_off(self):
        """
        Reporting used to read the encoder's LIVE length, which only moves when flowguard
        enables. So a fresh calibration was announced by the calibrating command and then
        contradicted by everything that displayed it, still showing the config default.
        get_effective_clog_detection_length reports what the next enable will settle on.
        """
        self.hh.run_gcode('MMU_TEST_CONFIG flowguard_encoder_mode=2')
        self.calibrator.update_clog_detection_length(30.0, push=True)

        self.assertFalse(self.encoder.is_flowguard_enabled(), 'nothing should have pulled yet')
        self.assertNotEqual(self.encoder.get_clog_detection_length(), 30.0)
        self.assertEqual(self.encoder.get_effective_clog_detection_length(self.unit), 30.0)

    def test_effective_length_is_the_live_one_once_flowguard_owns_it(self):
        """
        The other half. While flowguard runs, autotuning owns the length and it is the
        PERSISTED value that lags. Preferring the calibrated one unconditionally would just
        move the same defect to the opposite case.
        """
        self.hh.run_gcode('MMU_TEST_CONFIG flowguard_encoder_mode=2')
        self.calibrator.update_clog_detection_length(30.0, push=True)
        self.assertTrue(self.encoder.enable_flowguard(self.unit))

        self.encoder.min_headroom = 0.          # Starved: autotune grows the live length
        self.encoder._update_detection_length()
        live = self.encoder.get_clog_detection_length()
        self.assertGreater(live, 30.0)
        self.assertEqual(self.encoder.get_effective_clog_detection_length(self.unit), live)

    def test_effective_length_ignores_the_calibration_in_static_mode(self):
        """
        Static mode never consults the calibrated length, so reporting one would describe
        behavior the machine is not going to exhibit.
        """
        self.hh.run_gcode('MMU_TEST_CONFIG flowguard_encoder_mode=1')
        self.calibrator.update_clog_detection_length(30.0, push=True)
        self.assertEqual(self.encoder.get_effective_clog_detection_length(self.unit),
                         self.unit.p.flowguard_encoder_max_motion)

    def test_showconfig_quotes_the_effective_clog_length(self):
        """
        MMU_STATUS SHOWCONFIG is the visible consumer - it sizes the post-load tightening
        move from the clog length and annotates the figure with the variable it came from,
        which is what is asserted here.

        sync_to_extruder is assigned directly rather than through MMU_TEST_CONFIG: it is
        guarded against runtime change on a machine whose filament is always gripped, and
        the tightening line only renders while the gear is unsynced.
        """
        self.unit.p.sync_to_extruder = 0
        self.hh.run_gcode('MMU_TEST_CONFIG flowguard_encoder_mode=2')
        self.hh.run_gcode('MMU_TEST_CONFIG calibrated_encoder_clog_length=30')

        del self.hh.console[:]
        self.hh.run_gcode('MMU_STATUS SHOWCONFIG=1')
        self.assertEqual(self.hh.errors, [])
        shown = '\n'.join(str(msg) for msg in self.hh.console)
        self.assertIn('encoder_clog_detection_length:30.0', shown)

    def test_the_tightening_move_matches_what_showconfig_quoted(self):
        """
        SHOWCONFIG does not just display the clog length, it quotes the tightening move
        derived from it, and that move is performed by a load running inside
        wrap_suspend_filament_monitoring - where flowguard is off by construction. Reading
        the live length in one place and the effective one in the other would have the
        status screen promise a pullback the machine does not perform.
        """
        self.unit.p.sync_to_extruder = 0
        self.hh.run_gcode('MMU_TEST_CONFIG flowguard_encoder_mode=2')
        self.hh.run_gcode('MMU_TEST_CONFIG calibrated_encoder_clog_length=30')
        expected = min(30.0 * self.unit.p.toolhead_post_load_tighten / 100, 15)

        self.preload()
        self.hh.heat_extruder(220)
        del self.hh.console[:]
        self.hh.run_gcode('MMU_CHANGE_TOOL TOOL=0')
        self.assertEqual(self.hh.errors, [])

        tightened = [line for msg in self.hh.console for line in str(msg).split('\n')
                     if 'Filament tightened by' in line]
        self.assertTrue(tightened, 'the tightening move did not run')
        self.assertIn('%.1fmm' % expected, tightened[0])

    def test_autotuning_persists_itself(self):
        """
        The claim that made removing that write-back safe: the encoder tells its own
        calibrator whenever autotuning moves the length, so nothing else has to copy it
        out. If this regresses, autotuned lengths stop being saved and there is no longer
        a second mechanism quietly covering for it.
        """
        self.hh.run_gcode('MMU_TEST_CONFIG flowguard_encoder_mode=2')
        self.calibrator.update_clog_detection_length(20.0, push=True)
        self.encoder.enable_flowguard(self.unit)

        self.encoder.min_headroom = 0.                                  # Starved: must grow
        self.encoder._update_detection_length()
        self.assertGreater(self.encoder.get_clog_detection_length(), 20.0)
        self.assertEqual(self.calibrator.get_clog_detection_length(),
                         self.encoder.get_clog_detection_length())

        grown = self.encoder.get_clog_detection_length()
        self.encoder.min_headroom = self.encoder.desired_headroom + 5.  # Roomy: averages down
        self.encoder._update_detection_length()
        self.assertLess(self.encoder.get_clog_detection_length(), grown)
        # Averaging down lands on a long float; only 1dp reaches mmu_vars.cfg
        self.assertEqual(self.calibrator.get_clog_detection_length(),
                         round(self.encoder.get_clog_detection_length(), 1))

    def test_autotuning_does_not_run_while_flowguard_is_suspended(self):
        """Match v3: toolchange/load suspension must not consume the print measurement."""
        self.hh.run_gcode('MMU_TEST_CONFIG flowguard_encoder_mode=2')
        self.calibrator.update_clog_detection_length(20.0, push=True)
        self.encoder.enable_flowguard(self.unit)
        self.encoder.min_headroom = 0.
        before = self.encoder.get_clog_detection_length()

        self.encoder.disable_flowguard()
        self.encoder.note_clog_detection_length()

        self.assertEqual(self.encoder.get_clog_detection_length(), before)

    def test_material_autotune_change_restores_startup_headroom(self):
        """v3 rebased significant changes with detection length plus desired headroom."""
        self.hh.run_gcode('MMU_TEST_CONFIG flowguard_encoder_mode=2')
        self.calibrator.update_clog_detection_length(20.0, push=True)
        self.encoder.enable_flowguard(self.unit)
        self.encoder.min_headroom = 0.

        self.encoder._update_detection_length()

        available = self.encoder.filament_runout_pos - self.encoder.last_extruder_pos
        expected = self.encoder.detection_length + self.encoder.desired_headroom
        self.assertAlmostEqual(available, expected)


class TestEncoderRunoutEpoch(EncoderTestCase):

    def setUp(self):
        super().setUp()
        self.mmu = self.hh.mmu
        self.unit = self.mmu.mmu_unit(0)
        self.pause_resume = self.hh.printer.lookup_object('pause_resume')
        self.hh.run_gcode('MMU_TEST_CONFIG flowguard_encoder_mode=2')
        self.mmu._enable_filament_monitoring()

    def test_runout_queued_before_reactivation_is_ignored(self):
        """
        Encoder runout is inferred state. A load/unload suspension resets that state, so a
        callback queued against the previous observation epoch must not run afterward.
        """
        self.hh.settle(1.0)
        eventtime = self.hh.reactor.monotonic()
        old_generation = self.encoder.get_flowguard_generation()

        self.mmu._disable_filament_monitoring()
        self.hh.settle(1.0)
        self.mmu._enable_filament_monitoring()
        self.assertNotEqual(old_generation, self.encoder.get_flowguard_generation())

        runouts = []
        self.mmu._runout = lambda **kwargs: runouts.append(kwargs)
        self.pause_resume.send_pause_command() # What the queued encoder callback did
        self.hh.run_gcode(
            '__MMU_ENCODER_RUNOUT ENCODER=%s EVENTTIME=%.6f GENERATION=%d'
            % (self.encoder.name, eventtime, old_generation)
        )

        self.assertEqual(runouts, [], 'stale encoder event reached runout handling')
        self.assertFalse(self.pause_resume.is_paused, 'stale callback left PAUSE asserted')


class TestExtruderMonitorRebase(EncoderTestCase):

    def test_enable_and_first_active_subscription_rebase_position_immediately(self):
        monitor = self.hh.mmu.mmu_unit(0).extruder_monitor()
        callback = lambda eventtime, movement: None

        monitor.disable()
        monitor.active = True
        monitor.register_callback(callback, 1.)
        self.assertIsNone(monitor._last_pos, 'disabled monitor should not sample')

        monitor.enable()
        self.assertEqual(monitor._last_pos, monitor._get_extruder_position())

        monitor.remove_callback(callback)
        self.assertIsNone(monitor._last_pos)

        monitor.register_callback(callback, 1.)
        self.assertEqual(monitor._last_pos, monitor._get_extruder_position())

        monitor._last_pos = 123.
        monitor.enable()
        self.assertEqual(monitor._last_pos, 123., 'redundant enable discarded an active interval')

    def test_disable_and_last_unsubscribe_clear_position(self):
        monitor = self.hh.mmu.mmu_unit(0).extruder_monitor()
        callback = lambda eventtime, movement: None
        monitor.active = True
        monitor.enabled = True
        monitor.register_callback(callback, 1.)

        monitor._last_pos = 123.
        monitor.disable()
        self.assertIsNone(monitor._last_pos)

        monitor.enable()
        monitor._last_pos = 999.
        monitor.remove_callback(callback)
        self.assertIsNone(monitor._last_pos)


class TestCalibrateEncoderSpeed(EncoderTestCase):
    """
    MMU_CALIBRATE_ENCODER's default speed. It defaulted to gear_from_filament_buffer_speed, a
    speed only meant for filament already pulled into a filament buffer - and on a unit with
    no buffer that parameter is not even rendered, so calibration silently ran at a hidden
    default the user could not see. Calibration must use the normal load speed.
    """

    def setUp(self):
        super().setUp()
        self.hh.calibrate()
        self.unit = self.hh.mmu.mmu_unit(0)
        self.preload(0)
        self.hh.run_gcode('MMU_SELECT GATE=0')
        self.assertEqual(self.hh.errors, [])

    def calibration_moves(self, gcode):
        moves = []
        real = self.hh.mmu.move_filament

        def spy(trace_str, dist, *args, **kwargs):
            if trace_str is None:   # _calibrate_encoder's measured moves carry no trace string
                moves.append((kwargs.get('speed'), kwargs.get('accel')))
            return real(trace_str, dist, *args, **kwargs)

        self.hh.mmu.move_filament = spy
        try:
            self.hh.run_gcode(gcode)
        finally:
            del self.hh.mmu.move_filament
        return moves

    def test_the_unit_has_no_filament_buffer(self):
        """A guard: with a buffer, the two speeds would at least have a configured value."""
        self.assertFalse(self.unit.has_filament_buffer())
        self.assertNotEqual(self.unit.p.gear_load_speed, self.unit.p.gear_from_filament_buffer_speed)

    def test_calibration_defaults_to_the_load_speed(self):
        moves = self.calibration_moves('MMU_CALIBRATE_ENCODER LENGTH=100 REPEATS=1 SAVE=0')
        self.assertEqual(self.hh.errors, [])
        self.assertTrue(moves, 'no calibration moves were made')
        for speed, accel in moves:
            self.assertEqual(speed, self.unit.p.gear_load_speed)
            self.assertEqual(accel, self.unit.p.gear_load_accel)

    def test_autotune_compares_a_sample_with_the_configured_resolution(self):
        self.unit.p.autotune_encoder = 1
        self.unit.encoder.set_resolution(1.1)
        self.unit.calibrator.note_encoder_telemetry(0, 1.05)
        self.assertGreater(self.unit.encoder.get_resolution(), 1.1)

    def test_explicit_speed_still_wins(self):
        moves = self.calibration_moves('MMU_CALIBRATE_ENCODER LENGTH=100 REPEATS=1 SAVE=0 SPEED=42 ACCEL=77')
        self.assertTrue(moves, 'no calibration moves were made')
        self.assertEqual(set(moves), {(42., 77.)})



class TestCalibrateGateSpeed(unittest.TestCase):
    """
    MMU_CALIBRATE_GATE's measured load move passed no speed, so on a unit with a filament
    buffer and a gate already marked "from buffer" (every gate after a normal unload) it ran at
    gear_from_filament_buffer_speed, while the matching unload ran at gear_unload_speed. The
    rotation_distance it derives from those two moves needs them measured at the load speed.
    """

    GATE = 1
    LENGTH = 200.

    def setUp(self):
        self.hh = session('ercf_vvd')
        self.addCleanup(self.hh.close)
        self.hh.boot()
        self.hh.calibrate()
        self.hh.run_gcode('MMU_HOME UNIT=0')
        self.unit = self.hh.mmu.mmu_unit(self.GATE)
        self.hh.place_filament(self.GATE, position=TIP_AT_GATE)
        self.hh.run_gcode('MMU_PRELOAD GATE=%d' % self.GATE)
        self.hh.mmu.gate_maps.set_gate_status(self.GATE, GATE_AVAILABLE_FROM_BUFFER)
        self.assertEqual(self.hh.errors, [])

    def measured_moves(self, gcode):
        """(dist, speed, accel) for each gear move of exactly LENGTH, as the resolver chose them."""
        moves = []
        mmu = self.hh.mmu
        real = mmu._resolve_filament_move_speed

        def spy(dist, motor, homing_move, *args, **kwargs):
            speed, accel = real(dist, motor, homing_move, *args, **kwargs)
            if motor == 'gear' and not homing_move and abs(dist) == self.LENGTH:
                moves.append((dist, speed, accel))
            return speed, accel

        mmu._resolve_filament_move_speed = spy
        try:
            self.hh.run_gcode(gcode)
        finally:
            del mmu._resolve_filament_move_speed
        return moves

    def test_the_unit_would_otherwise_pick_the_buffer_speed(self):
        """A guard: without a buffer and a "from buffer" gate there is nothing to get wrong."""
        self.assertTrue(self.unit.has_filament_buffer())
        self.assertEqual(self.hh.mmu.gate_status[self.GATE], GATE_AVAILABLE_FROM_BUFFER)
        self.assertNotEqual(self.unit.p.gear_load_speed, self.unit.p.gear_from_filament_buffer_speed)

    def test_the_measured_load_runs_at_the_load_speed(self):
        moves = self.measured_moves(
            'MMU_CALIBRATE_GATE GATE=%d LENGTH=%d REPEATS=1 SAVE=0' % (self.GATE, self.LENGTH))
        self.assertEqual(self.hh.errors, [])
        loads = [(speed, accel) for dist, speed, accel in moves if dist > 0]
        unloads = [(speed, accel) for dist, speed, accel in moves if dist < 0]
        self.assertTrue(loads and unloads, 'calibration made no measured moves')
        self.assertEqual(set(loads), {(self.unit.p.gear_load_speed, self.unit.p.gear_load_accel)})
        self.assertEqual(set(unloads), {(self.unit.p.gear_unload_speed, self.unit.p.gear_unload_accel)})


class TestNegativeGateEndstopToEncoder(unittest.TestCase):
    """A negative gate_endstop_to_encoder means the encoder is before the gate endstop."""

    def test_encoder_before_shared_exit_has_no_dead_space(self):
        hh = session('quattrobox_v2')
        hh.boot()
        self.addCleanup(hh.close)
        mmu = hh.mmu
        hh.run_gcode('MMU_TEST_CONFIG gate_endstop_to_encoder=-10')
        self.assertEqual(mmu.mmu_unit().p.gate_endstop_to_encoder, -10.0)
        self.assertEqual(mmu.get_encoder_dead_space(), 0.0)
        self.assertEqual(mmu.get_encoder_dead_space(park=-30.0), 20.0)

class TestCalibrateEncoderFindsFilament(unittest.TestCase):
    """
    MMU_CALIBRATE_ENCODER fed a fixed 60mm to reach the encoder. On a QIDI Box the filament
    parks 80mm back from the shared exit, which is 10mm before the encoder, so calibrating
    from a parked gate always failed with "Filament not detected in encoder". It now feeds in
    encoder steps until the encoder counts, but only as far as the encoder can be from the
    park: if the PTFE has come off, the filament must not keep feeding into the air.
    """

    def setUp(self):
        self.hh = session('qidi_plus4')
        self.addCleanup(self.hh.close)
        self.hh.boot()
        self.hh.calibrate()
        self.unit = self.hh.mmu.mmu_unit(0)
        # Where the config says the encoder is (the profile has it at the shared exit)
        layout = self.hh.filament().layout
        layout['mmu_encoder'] = layout['mmu_shared_exit'] + self.unit.p.gate_endstop_to_encoder
        self.hh.place_filament(0, position=TIP_AT_GATE)
        self.hh.run_gcode('MMU_PRELOAD GATE=0')
        self.hh.run_gcode('MMU_SELECT GATE=0')
        self.assertEqual(self.hh.errors, [])

    def encoder_at(self):
        return self.hh.filament().layout['mmu_encoder']

    def tip_at_calibration(self, stray=0.):
        """Run a calibration; the tip where its first measured move starts. stray: counts faked on the first step."""
        tips = []
        real = self.hh.mmu.move_filament

        def spy(trace_str, dist, *args, **kwargs):
            if trace_str is None and not tips:
                tips.append(self.tip())
            actual, homed, measured, delta = real(trace_str, dist, *args, **kwargs)
            if stray and trace_str == 'Checking for filament':
                spy.stray, measured = 0., max(measured, spy.stray)
            return actual, homed, measured, delta

        spy.stray = stray
        self.hh.mmu.move_filament = spy
        try:
            self.hh.run_gcode('MMU_CALIBRATE_ENCODER LENGTH=100 REPEATS=1 SAVE=0')
        finally:
            del self.hh.mmu.move_filament
        return tips[0] if tips else None

    def tip(self):
        return self.hh.filament().tip[0]

    def search_limit(self):
        """How far the search may feed, by the geometry (without the command's 60mm floor)."""
        return self.dead_space() + 2 * self.unit.p.encoder_move_step_size

    def dead_space(self):
        p = self.unit.p
        return max(0., p.gate_endstop_to_encoder - p.gate_parking_distance)

    def test_the_park_is_out_of_reach_of_the_old_fixed_advance(self):
        """A guard: the bug needs the encoder further from the park than 60mm."""
        self.assertGreater(self.dead_space(), 60.)

    def test_calibrates_from_a_parked_gate_and_parks_again(self):
        parked = self.tip()
        self.hh.run_gcode('MMU_CALIBRATE_ENCODER LENGTH=100 REPEATS=1 SAVE=0')
        self.assertEqual(self.hh.errors, [])
        self.assertAlmostEqual(self.tip(), parked, delta=1.)

    def test_the_tip_is_seated_past_the_encoder_before_calibrating(self):
        tip = self.tip_at_calibration()
        self.assertEqual(self.hh.errors, [])
        self.assertGreater(tip, self.encoder_at() + self.unit.p.encoder_move_step_size + 1.)

    def test_a_stray_count_does_not_end_the_search(self):
        """A rogue count on the first step, far from the encoder: the seating move sees nothing, so search on."""
        parked = self.tip()
        tip = self.tip_at_calibration(stray=5.)
        self.assertEqual(self.hh.errors, [])
        self.assertGreater(tip, self.encoder_at() + self.unit.p.encoder_move_step_size * 0.5)
        self.assertAlmostEqual(self.tip(), parked, delta=1.)

    def run_spied(self, gcode='MMU_CALIBRATE_ENCODER LENGTH=100 REPEATS=1 SAVE=0', blind=False):
        """Run gcode; (commanded distances, tips after each move). blind: the encoder never counts."""
        dists, tips = [], []
        self.measured_moves = []    # (speed, accel) of the calibration's own moves
        real = self.hh.mmu.move_filament

        def spy(trace_str, dist, *args, **kwargs):
            if trace_str is None:
                self.measured_moves.append((kwargs.get('speed'), kwargs.get('accel')))
            actual, homed, measured, delta = real(trace_str, dist, *args, **kwargs)
            dists.append(dist)
            tips.append(self.tip())
            return (actual, homed, 0., actual) if blind else (actual, homed, measured, delta)

        self.hh.mmu.move_filament = spy
        try:
            self.hh.run_gcode(gcode)
        finally:
            del self.hh.mmu.move_filament
        return dists, tips

    def test_filament_not_at_its_park_is_refused(self):
        """
        Filament already through the encoder while HH has it parked: where its tip is can't be known, so
        neither can the room ahead of it. It is found within a step, pulled back, and refused.
        """
        self.hh.place_filament(0, position=self.encoder_at() + 50.)
        start = self.tip()
        dists, _ = self.run_spied()
        self.assertTrue(any('not where it was parked' in e for e in self.hh.errors), self.hh.errors)
        self.assertLessEqual(sum(d for d in dists if d > 0), 2 * self.unit.p.encoder_move_step_size)
        self.assertAlmostEqual(self.tip(), start, delta=1.)

    def test_refuses_unless_parked(self):
        self.hh.mmu.set_filament_pos_state(FILAMENT_POS_IN_BOWDEN)
        start = self.tip()
        dists, _ = self.run_spied()
        self.assertEqual(dists, [])
        self.assertTrue(any('must be parked' in e for e in self.hh.errors), self.hh.errors)
        self.assertEqual(self.tip(), start)

    def test_a_long_length_stays_short_of_the_extruder(self):
        n = len(self.hh.console)
        dists, tips = self.run_spied('MMU_CALIBRATE_ENCODER LENGTH=5000 REPEATS=1 SAVE=0')
        self.assertEqual(self.hh.errors, [])
        self.assertLess(max(tips), self.hh.filament().layout['extruder'])
        self.assertEqual(set(self.measured_moves), {(self.unit.p.gear_load_speed, self.unit.p.gear_load_accel)})

        # The cap is the room ahead of the seated tip, no less
        p = self.unit.p
        advance = -dists[-1]
        buffer = p.bowden_load_homing_buffer + self.unit.toolhead_wrapper.p.toolhead_entry_to_extruder
        room = self.unit.calibrator.get_bowden_length(0) - p.gate_parking_distance - buffer - advance
        self.assertIn("Calibrating over %.1fmm, not 5000.0mm" % room, '\n'.join(self.hh.console[n:]))
        self.assertAlmostEqual(max(d for d in dists if d > 0), room, delta=0.01)

    def test_the_cap_stays_short_of_an_entry_sensor_it_does_not_home_on(self):
        """The bowden length is to the gears: with the entry sensor fitted, the cap must end before it."""
        self.hh.run_gcode('MMU_TEST_CONFIG extruder_homing_endstop=none')
        self.assertEqual(self.unit.p.extruder_homing_endstop, 'none')
        _, tips = self.run_spied('MMU_CALIBRATE_ENCODER LENGTH=5000 REPEATS=1 SAVE=0')
        self.assertEqual(self.hh.errors, [])
        self.assertLess(max(tips), self.hh.filament().layout['extruder'])

    def test_too_little_bowden_is_refused(self):
        parked = self.tip()
        self.unit.calibrator.update_bowden_length(100.)
        self.run_spied()
        self.assertTrue(any('too little to calibrate over' in e for e in self.hh.errors), self.hh.errors)
        self.assertAlmostEqual(self.tip(), parked, delta=1.)

    def test_an_uncalibrated_bowden_needs_an_explicit_length(self):
        self.unit.calibrator._bowden_lengths = [-1] * self.unit.num_gates
        dists, _ = self.run_spied('MMU_CALIBRATE_ENCODER REPEATS=1 SAVE=0')
        self.assertEqual(dists, [])
        self.assertTrue(any('give LENGTH=' in e for e in self.hh.errors), self.hh.errors)

        e, n = len(self.hh.errors), len(self.hh.console)
        self.run_spied()
        self.assertEqual(self.hh.errors[e:], [])
        self.assertIn("can't be checked against it", '\n'.join(self.hh.console[n:]))

    def test_refuses_when_the_extruder_sensor_sees_filament(self):
        self.hh.place_filament(0, position=self.hh.filament().layout['extruder'] + 5.)
        dists, _ = self.run_spied()
        self.assertEqual(dists, [])
        self.assertTrue(any('sensor sees filament' in e for e in self.hh.errors), self.hh.errors)

    def test_the_park_check_slack(self):
        """A tip a little off its park is accepted either way (up to two steps); one 40mm ahead is refused."""
        for offset, ok in ((-25., True), (10., True), (20., True), (40., False)):
            with self.subTest(offset=offset):
                e = len(self.hh.errors)
                self.hh.place_filament(0, position=self.encoder_at() - self.dead_space() + offset)
                start = self.tip()
                self.run_spied()
                if ok:
                    self.assertEqual(self.hh.errors[e:], [])
                else:
                    self.assertTrue(any('not where it was parked' in err for err in self.hh.errors[e:]), self.hh.errors)
                self.assertAlmostEqual(self.tip(), start, delta=1.)

    def uncalibrate_encoder(self):
        from extras.mmu.mmu_constants import CALIBRATED_ENCODER
        self.unit.p.skip_cal_encoder = 0 # A Box may skip it, and then preloads without it
        self.unit.calibrator.calibration_status &= ~CALIBRATED_ENCODER
        self.unit.encoder.calibrated = False

    def test_first_calibration_takes_filament_placed_by_hand(self):
        """MMU_PRELOAD refuses until the encoder is calibrated, so nothing can park the filament for the first one."""
        self.uncalibrate_encoder()
        step = self.unit.p.encoder_move_step_size
        tips = []
        for start in (-1.5 * step, 0.5 - step, 2. - step, 4. - step): # The last ones end just past the encoder, unseen
            self.hh.place_filament(0, position=self.encoder_at() + start)
            start = self.tip()
            tips += self.run_spied('MMU_CALIBRATE_ENCODER LENGTH=5000 REPEATS=1 SAVE=0')[1]
            self.assertEqual([e for e in self.hh.errors if 'Calibration steps' not in e], [])
            self.assertAlmostEqual(self.tip(), start, delta=1.)

        # The tip is nearer the extruder than the distance fed says: the cap must allow for it
        p = self.unit.p
        stop = (self.encoder_at() - self.dead_space() + self.unit.calibrator.get_bowden_length(0) - p.gate_parking_distance
                - p.bowden_load_homing_buffer - self.unit.toolhead_wrapper.p.toolhead_entry_to_extruder)
        self.assertLessEqual(max(tips), stop + 0.01)

    def test_first_calibration_with_the_encoder_close_to_the_park(self):
        """With little dead space the distance fed can't tell where the filament started: a silent first step does"""
        self.uncalibrate_encoder()
        step = self.unit.p.encoder_move_step_size
        for dead_space in (30., 10.):
            self.hh.mmu.get_encoder_dead_space = lambda *a, **k: dead_space
            for offset, ok in ((-step - 5., True), (-5., False), (5., False), (300., False)):
                with self.subTest(dead_space=dead_space, offset=offset):
                    e = len(self.hh.errors)
                    self.hh.place_filament(0, position=self.encoder_at() + offset)
                    start = self.tip()
                    dists, _ = self.run_spied()
                    refused = any('Pull the filament back' in err for err in self.hh.errors[e:])
                    self.assertEqual(refused, not ok, self.hh.errors[e:])
                    if not ok:
                        self.assertLessEqual(sum(d for d in dists if d > 0), 2 * step)
                    self.assertAlmostEqual(self.tip(), start, delta=1.)

    def test_first_calibration_takes_filament_at_a_park_close_to_the_encoder(self):
        """ERCF parks 11 to 16mm before its encoder, about one step: filament at the park is fine"""
        self.uncalibrate_encoder()
        for dead_space, resolution, off in ((11., 1.469, 0.), (13., 0.7059, 0.), (13., 1.469, 0.), (16., 0.979, 0.), (13., 0.7059, 1.)):
            self.hh.mmu.get_encoder_dead_space = lambda *a, **k: dead_space
            wheel = self.uneven_wheel(resolution, 0.3)
            for place, ok in ((off - dead_space, True), (200., False)):
                for phase in range(6):
                    with self.subTest(dead_space=dead_space, resolution=resolution, place=place, phase=phase):
                        wheel[0] = phase * resolution / 3 + 0.013
                        e = len(self.hh.errors)
                        self.hh.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED)
                        self.hh.place_filament(0, position=self.encoder_at() + place)
                        self.run_spied()
                        errors = [err for err in self.hh.errors[e:] if 'Calibration steps' not in err]
                        self.assertEqual(any('Pull the filament back' in err for err in errors), not ok, errors)
                        if not ok:
                            first_step = min(self.unit.p.encoder_move_step_size, dead_space - 1.5 * resolution)
                            self.assertIn('more than %.0fmm before' % first_step, errors[0])

    def bowdenless(self, profile):
        """A first calibration on a machine without an entry sensor. Returns where its bowden starts and its extruder"""
        hh = self.hh = session(profile)
        self.addCleanup(hh.close)
        hh.boot()
        hh.calibrate()
        self.unit = hh.mmu.mmu_unit(0)
        hh.run_gcode('MMU_SELECT GATE=0')
        self.uncalibrate_encoder()
        self.unit.calibrator._bowden_lengths = [-1] * self.unit.num_gates
        return self.encoder_at() - hh.mmu.get_encoder_dead_space(), hh.filament().layout['extruder']

    def advised_margin(self):
        self.hh.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED)
        self.hh.place_filament(0, position=self.encoder_at() - 100.)
        self.run_spied('MMU_CALIBRATE_ENCODER REPEATS=1 SAVE=0')
        return float(re.search(r'at least (\d+)mm shorter', self.hh.errors[-1]).group(1))

    def calibrate_from(self, start, length):
        """Returns the furthest the tip got, the errors and the console output"""
        e, n = len(self.hh.errors), len(self.hh.console)
        self.hh.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED)
        self.hh.place_filament(0, position=self.encoder_at() + start)
        _, tips = self.run_spied('MMU_CALIBRATE_ENCODER LENGTH=%.1f REPEATS=1 SAVE=0' % length)
        return max(tips), [err for err in self.hh.errors[e:] if 'Calibration steps' not in err], '\n'.join(self.hh.console[n:])

    def test_the_wrong_encoder_type_does_not_reach_the_extruder(self):
        """At half the true resolution seating may need several steps, each taking the tip further"""
        for profile in ('encoder', 'kms'):
            endstop, extruder = self.bowdenless(profile)
            wheel = self.uneven_wheel(1.469, 0.5)
            self.unit.encoder.set_resolution(0.7059)
            margin, accepted = self.advised_margin(), 0
            for bowden in (-1, extruder - endstop):
                self.unit.calibrator._bowden_lengths = [bowden] * self.unit.num_gates
                for start in (-16., -20., -25.):
                    for phase in range(4):
                        with self.subTest(profile=profile, bowden=bowden, start=start, phase=phase):
                            wheel[0] = phase * 1.469 / 2 + 0.013
                            furthest, errors, _ = self.calibrate_from(start, extruder - endstop - margin if bowden < 0 else 5000.)
                            accepted += not errors
                            self.assertLess(furthest, extruder - 10.)
            self.assertGreater(accepted, 0)

    def test_little_length_left_after_seating_is_refused(self):
        self.bowdenless('encoder')
        _, errors, _ = self.calibrate_from(-20., 2 * self.unit.p.encoder_move_step_size - 1.)
        self.assertTrue(any('too little to calibrate over' in err for err in errors), errors)

    def test_a_calibrated_encoder_takes_a_short_length_without_a_bowden_length(self):
        self.unit.calibrator._bowden_lengths = [-1] * self.unit.num_gates
        self.run_spied('MMU_CALIBRATE_ENCODER LENGTH=25 REPEATS=1 SAVE=0')
        self.assertEqual(self.hh.errors, [])

    def test_an_encoder_that_counts_far_too_little_is_not_called_missing_filament(self):
        self.uncalibrate_encoder()
        self.uneven_wheel(3., 0.5)
        self.unit.encoder.set_resolution(1.)
        self.hh.place_filament(0, position=self.encoder_at() - 20.)
        start = self.tip()
        self.run_spied()
        self.assertTrue(any('Check the encoder type' in e for e in self.hh.errors), self.hh.errors)
        self.assertAlmostEqual(self.tip(), start, delta=1.)

    def test_the_length_advised_without_a_bowden_length_is_safe(self):
        """Nothing else stops the filament when the machine has no entry sensor"""
        for profile in ('encoder', 'tradrack_encoder', 'kms', 'quattrobox_v2'):
            with self.subTest(profile=profile):
                endstop, extruder = self.bowdenless(profile)
                bowden, margin = extruder - endstop, self.advised_margin()
                step = self.unit.p.encoder_move_step_size
                for start in (1. - step, -step - 1., -step - 5., -1.5 * step):
                    furthest, errors, console = self.calibrate_from(start, bowden - margin)
                    self.assertEqual(errors, [])
                    self.assertIn('at least %.0fmm shorter' % margin, console)
                    self.assertLess(furthest, extruder)

                # The same as the room when the bowden length is known
                self.unit.calibrator._bowden_lengths = [bowden] * self.unit.num_gates
                _, _, console = self.calibrate_from(-1.5 * step, 5000.)
                room = float(re.search(r'Calibrating over ([\d.]+)mm', console).group(1))
                self.assertAlmostEqual(room, bowden - margin, delta=1.1)

    def uneven_wheel(self, resolution, duty):
        """Count both edges of pulses that are high for `duty` of their period. Returns the wheel's position, [mm]"""
        period, wheel = 2 * resolution, [0.]

        def edges(x):
            return math.floor(x / period) + math.floor((x - duty * period) / period)

        model = self.hh.filament()

        def travel(gate, delta, start_tip, start_tail):
            moved = model.travel_over(model.landmark('mmu_encoder', gate), start_tip, start_tail, delta)
            before, wheel[0] = wheel[0], wheel[0] + (moved if delta > 0 else -moved)
            for _, counter in self.hh._encoders():
                counter.pulse(abs(edges(wheel[0]) - edges(before)))

        travel.__name__ = '_on_encoder_travel' # So that it can be replaced in turn
        names = [getattr(o, '__name__', '') for o in model.observers]
        model.observers[names.index('_on_encoder_travel')] = travel
        self.unit.encoder.set_resolution(resolution)
        return wheel

    def test_first_calibration_with_a_coarse_uneven_encoder(self):
        """However its pulses fall, filament past the encoder is refused and filament short of it accepted"""
        self.uncalibrate_encoder()
        for resolution, step in ((3., 15.), (3., 5.), (3., 16.), (5., 15.), (1., 5.)):
            wheel = self.uneven_wheel(resolution, 0.3)
            for place, ok in ((200., False), (-2 * max(step, 5 * resolution) + 1., True)):
                for phase in range(6):
                    with self.subTest(resolution=resolution, step=step, place=place, phase=phase):
                        self.unit.p.encoder_move_step_size = step
                        wheel[0] = phase * resolution / 3 + 0.013
                        e = len(self.hh.errors)
                        self.hh.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED)
                        self.hh.place_filament(0, position=self.encoder_at() + place)
                        start = self.tip()
                        dists, _ = self.run_spied('MMU_CALIBRATE_ENCODER LENGTH=100 REPEATS=1 SAVE=0')
                        errors = [err for err in self.hh.errors[e:] if 'Calibration steps' not in err]
                        self.assertEqual(any('Pull the filament back' in err for err in errors), not ok, errors)
                        if ok:
                            self.assertEqual(errors, [])
                            # A shorter step could pass the encoder uncounted, and the tip would not be known
                            self.assertGreaterEqual(dists[1], 5 * resolution)
                        self.assertAlmostEqual(self.tip(), start, delta=1.)

    def test_first_calibration_refuses_filament_already_past_the_encoder(self):
        self.uncalibrate_encoder()
        self.hh.place_filament(0, position=self.encoder_at() + 50.)
        start = self.tip()
        dists, _ = self.run_spied()
        self.assertTrue(any('Pull the filament back' in e for e in self.hh.errors), self.hh.errors)
        self.assertLessEqual(sum(d for d in dists if d > 0), 2 * self.unit.p.encoder_move_step_size)
        self.assertAlmostEqual(self.tip(), start, delta=1.)

    def test_a_move_that_ends_short_saves_nothing(self):
        """A homing move cut short (e.g. a homing error) must not have its counts set against the full length."""
        for short_by in (50., 2.):
            with self.subTest(short_by=short_by):
                e = len(self.hh.errors)
                parked = self.tip()
                resolution = self.unit.encoder.get_resolution()
                real = self.hh.mmu.move_filament

                def short(trace_str, dist, *args, **kwargs):
                    if trace_str is None and kwargs.get('homing_move'):
                        actual, _, measured, delta = real(trace_str, dist - short_by, *args, **kwargs)
                        return actual, False, measured, delta
                    return real(trace_str, dist, *args, **kwargs)

                self.hh.mmu.move_filament = short
                try:
                    self.hh.run_gcode('MMU_CALIBRATE_ENCODER LENGTH=100 REPEATS=1 SAVE=1')
                finally:
                    del self.hh.mmu.move_filament
                self.assertTrue(any('ended after %.1fmm of 100.0mm' % (100. - short_by) in err for err in self.hh.errors[e:]), self.hh.errors)
                self.assertEqual(self.unit.encoder.get_resolution(), resolution)
                self.assertAlmostEqual(self.tip(), parked, delta=1.)
                self.assertEqual(self.hh.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_a_run_without_counts_saves_nothing(self):
        """Either direction without counts: nothing saved, an error, and the position marked unknown."""
        for blind in ('forward', 'back'):
            with self.subTest(blind=blind):
                e = len(self.hh.errors)
                self.hh.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED)
                resolution = self.unit.encoder.get_resolution()
                real = self.hh.mmu.move_filament
                calls = []

                def blind_later(trace_str, dist, *args, **kwargs):
                    actual, homed, measured, delta = real(trace_str, dist, *args, **kwargs)
                    if trace_str is None:
                        calls.append(dist)
                        # Run #2's forward move is the third measured move, its back move the fourth
                        if len(calls) == (3 if blind == 'forward' else 4):
                            self.hh.mmu.mmu_unit(0).encoder.reset_counts()
                    return actual, homed, measured, delta

                self.hh.mmu.move_filament = blind_later
                try:
                    self.hh.run_gcode('MMU_CALIBRATE_ENCODER LENGTH=100 REPEATS=2 SAVE=1')
                finally:
                    del self.hh.mmu.move_filament
                self.assertTrue(any('no counts measured in run #2' in err for err in self.hh.errors[e:]), self.hh.errors)
                self.assertEqual(self.unit.encoder.get_resolution(), resolution)
                self.assertEqual(self.hh.mmu.filament_pos, FILAMENT_POS_UNKNOWN)

    def test_refuses_when_the_toolhead_sensor_sees_filament(self):
        real = self.hh.mmu.sensor_manager.check_sensor
        self.hh.mmu.sensor_manager.check_sensor = lambda name: True if name == 'toolhead' else real(name)
        try:
            dists, _ = self.run_spied()
        finally:
            del self.hh.mmu.sensor_manager.check_sensor
        self.assertEqual(dists, [])
        self.assertTrue(any('toolhead sensor sees filament' in e for e in self.hh.errors), self.hh.errors)

    def test_needs_two_steps_of_room(self):
        p = self.unit.p
        step = p.encoder_move_step_size
        buffer = p.bowden_load_homing_buffer + self.unit.toolhead_wrapper.p.toolhead_entry_to_extruder
        advance = self.dead_space() + 2 * step     # where the search and seat leave the tip from this park
        for room, ok in ((2 * step - 1., False), (2 * step + 1., True)):
            with self.subTest(room=room):
                e = len(self.hh.errors)
                self.hh.mmu.set_filament_pos_state(FILAMENT_POS_UNLOADED)
                self.unit.calibrator.update_bowden_length(room + p.gate_parking_distance + buffer + advance)
                self.run_spied('MMU_CALIBRATE_ENCODER LENGTH=10 REPEATS=1 SAVE=0')
                if ok:
                    self.assertEqual(self.hh.errors[e:], [])
                else:
                    self.assertTrue(any('too little to calibrate over' in err for err in self.hh.errors[e:]), self.hh.errors)

    def test_a_bowden_shorter_than_calibrated_stops_at_the_extruder_sensor(self):
        parked = self.tip()
        self.unit.calibrator.update_bowden_length(3000.)
        self.run_spied('MMU_CALIBRATE_ENCODER LENGTH=1500 REPEATS=1 SAVE=0')
        self.assertTrue(any('reached the extruder' in e for e in self.hh.errors), self.hh.errors)
        self.assertAlmostEqual(self.tip(), parked, delta=1.)
        self.assertEqual(self.hh.mmu.filament_pos, FILAMENT_POS_UNLOADED)

    def test_the_search_never_feeds_less_than_60mm(self):
        """With the encoder close to the park, the bound is the 60mm the command always fed."""
        self.hh.run_gcode('MMU_TEST_CONFIG gate_parking_distance=-10')
        self.assertLess(self.search_limit(), 60.)
        dists, _ = self.run_spied(blind=True)
        self.assertAlmostEqual(sum(d for d in dists if d > 0), 60., delta=0.01)

    def test_a_detached_tube_stops_at_the_limit_and_retracts(self):
        """The encoder never counts (filament feeding into the air): bounded feed, then pulled back."""
        parked = self.tip()
        moves = []
        real = self.hh.mmu.move_filament

        def blind(trace_str, dist, *args, **kwargs):
            actual, homed, _, _ = real(trace_str, dist, *args, **kwargs)
            moves.append(dist)
            return actual, homed, 0., actual

        self.hh.mmu.move_filament = blind
        try:
            self.hh.run_gcode('MMU_CALIBRATE_ENCODER LENGTH=100 REPEATS=1 SAVE=0')
        finally:
            del self.hh.mmu.move_filament
        self.assertTrue(any('Filament not detected in encoder' in e for e in self.hh.errors), self.hh.errors)
        self.assertAlmostEqual(sum(d for d in moves if d > 0), max(60., self.search_limit()), delta=0.01)
        self.assertAlmostEqual(self.tip(), parked, delta=1.)


class TestCalibrateEncoderOtherEndstops(unittest.TestCase):
    """The bounded search and the bowden cap with an encoder gate endstop and with a shared exit sensor."""

    def test_calibrates_from_the_park_and_parks_again(self):
        for profile in ('encoder', 'tradrack_encoder'):
            with self.subTest(profile=profile):
                hh = session(profile)
                self.addCleanup(hh.close)
                hh.boot()
                hh.calibrate()
                hh.place_filament(0, position=TIP_AT_GATE)
                hh.run_gcode('MMU_PRELOAD GATE=0')
                hh.run_gcode('MMU_SELECT GATE=0')
                self.assertEqual(hh.errors, [])
                parked = hh.filament().tip[0]
                hh.run_gcode('MMU_CALIBRATE_ENCODER LENGTH=5000 REPEATS=1 SAVE=0')
                self.assertEqual(hh.errors, [])
                self.assertAlmostEqual(hh.filament().tip[0], parked, delta=1.)


if __name__ == '__main__':
    unittest.main()
