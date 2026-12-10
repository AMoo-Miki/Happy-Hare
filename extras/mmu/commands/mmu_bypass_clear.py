# Happy Hare MMU Software
#
# Copyright (C) 2022-2026  moggieuk#6538 (discord)
#                          moggieuk@hotmail.com
#
# Implements MMU_BYPASS_CLEAR command
#
#
# (\_/)
# ( *,*)
# (")_(") Happy Hare Ready
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#

# Happy Hare imports
from ..mmu_constants   import *
from ..mmu_utils       import MmuError
from .mmu_base_command import *


class MmuBypassClearCommand(BaseCommand):

    CMD = "MMU_BYPASS_CLEAR"

    HELP_BRIEF = "Confirm that all bypass filament is out of the toolhead path (slicer_bypass_tool)"
    HELP_PARAMS = (
        f"{CMD}: {HELP_BRIEF}\n"
    )
    HELP_SUPPLEMENT = (
        "With slicer_bypass_tool a gate never loads while bypass filament may still be in the toolhead path.\n"
        + "Pull it all the way out, then run this. It is refused while the extruder entry sensor sees filament.\n"
        + "It does not select or load anything. In a print, Resume does this for you when a gate change is waiting.\n"
        + "Examples:\n"
        + f"{CMD} ...I pulled all the bypass filament out of the toolhead\n"
    )

    def __init__(self, mmu):
        super().__init__(mmu)
        self.register(
            name=self.CMD,
            handler=self._run,
            help_brief=self.HELP_BRIEF,
            help_params=self.HELP_PARAMS,
            help_supplement=self.HELP_SUPPLEMENT,
            category=CATEGORY_OTHER
        )

    def _run(self, gcmd):
        # Note: BaseCommand wrapper already logs commandline + handles HELP=1.
        mmu = self.mmu

        if self.check_if_disabled(): return
        if mmu.bypass_tool() < 0:
            mmu.log_always("Nothing to confirm: slicer_bypass_tool is off")
            return
        mmu.fix_started_state()

        try:
            if mmu.actively_printing():
                raise MmuError("Pause the print first")
            if mmu.bypass_pending_tool >= 0:
                raise MmuError("T%d is waiting. Press Resume to finish it" % mmu.bypass_pending_tool)
            if not mmu.bypass_path_unverified:
                mmu.log_always("Nothing to confirm: the toolhead path is already confirmed clear")
                return
            mmu.confirm_bypass_path_clear()
        except MmuError as ee:
            mmu.handle_mmu_error(ee)
