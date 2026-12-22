"""Run recording maintainer and cleanup."""

import logging
import sys
from multiprocessing.synchronize import Event as MpEvent

from frigate.config import FrigateConfig
from frigate.const import PROCESS_PRIORITY_HIGH
from frigate.db.factory import DbRole, create_database
from frigate.models import Recordings, ReviewSegment
from frigate.record.maintainer import RecordingMaintainer
from frigate.util.process import FrigateProcess

logger = logging.getLogger(__name__)


class RecordProcess(FrigateProcess):
    def __init__(self, config: FrigateConfig, stop_event: MpEvent) -> None:
        super().__init__(
            stop_event,
            PROCESS_PRIORITY_HIGH,
            name="frigate.recording_manager",
            daemon=True,
        )
        self.config = config

    def run(self) -> None:
        self.pre_run_setup(self.config.logger)
        db = create_database(
            self.config.database,
            DbRole.RECORD,
            timeout=max(
                60, 10 * len([c for c in self.config.cameras.values() if c.enabled])
            ),
            vectors=False,
        )
        models = [ReviewSegment, Recordings]
        db.bind(models)

        try:
            maintainer = RecordingMaintainer(
                self.config,
                self.stop_event,
            )
            maintainer.start()
            # wait for the maintainer, so the database is only closed once
            # nothing uses it anymore
            maintainer.join()
        finally:
            db.stop()

        # surface a crashed maintainer thread as a non-zero exit so the watchdog
        # restarts the process instead of treating it as a clean shutdown
        if not self.stop_event.is_set():
            logger.error("Recording maintainer thread exited unexpectedly")
            sys.exit(1)
