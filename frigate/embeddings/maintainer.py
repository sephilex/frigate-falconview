"""Maintain embeddings in SQLite-vec."""

import base64
import datetime
import gc
import json
import logging
import os
import threading
from multiprocessing.synchronize import Event as MpEvent
from typing import Any

from peewee import DoesNotExist

from frigate.comms.config_updater import ConfigSubscriber
from frigate.comms.detections_updater import DetectionSubscriber, DetectionTypeEnum
from frigate.comms.embeddings_updater import (
    EmbeddingsRequestEnum,
    EmbeddingsResponder,
)
from frigate.comms.event_metadata_updater import (
    EventMetadataPublisher,
    EventMetadataSubscriber,
    EventMetadataTypeEnum,
)
from frigate.comms.events_updater import EventEndSubscriber, EventUpdateSubscriber
from frigate.comms.inter_process import InterProcessRequestor
from frigate.comms.logger_updater import apply_logger_config
from frigate.comms.recordings_updater import (
    RecordingsDataSubscriber,
    RecordingsDataTypeEnum,
)
from frigate.comms.review_updater import ReviewDataSubscriber
from frigate.config import FrigateConfig
from frigate.config.camera.camera import CameraTypeEnum
from frigate.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateSubscriber,
)
from frigate.config.classification import ObjectClassificationType
from frigate.const import FACE_DIR
from frigate.data_processing.common.license_plate.model import (
    LicensePlateModelRunner,
)
from frigate.data_processing.post.api import PostProcessorApi
from frigate.data_processing.post.audio_transcription import (
    AudioTranscriptionPostProcessor,
)
from frigate.data_processing.post.license_plate import (
    LicensePlatePostProcessor,
)
from frigate.data_processing.post.object_descriptions import ObjectDescriptionProcessor
from frigate.data_processing.post.review_descriptions import ReviewDescriptionProcessor
from frigate.data_processing.post.semantic_trigger import SemanticTriggerProcessor
from frigate.data_processing.real_time.api import RealTimeProcessorApi
from frigate.data_processing.real_time.bird import BirdRealTimeProcessor
from frigate.data_processing.real_time.custom_classification import (
    CustomObjectClassificationProcessor,
    CustomStateClassificationProcessor,
)
from frigate.data_processing.real_time.face import FaceRealTimeProcessor
from frigate.data_processing.real_time.license_plate import (
    LicensePlateRealTimeProcessor,
)
from frigate.data_processing.types import DataProcessorMetrics, PostProcessDataEnum
from frigate.db.factory import DbRole, create_database
from frigate.events.types import (
    EventStateEnum,
    EventTypeEnum,
    RegenerateDescriptionEnum,
)
from frigate.genai import GenAIClientManager
from frigate.models import Event, Recordings, ReviewSegment, Trigger
from frigate.types import TrackedObjectUpdateTypesEnum
from frigate.util.builtin import serialize
from frigate.util.file import get_event_thumbnail_bytes
from frigate.util.image import SharedMemoryFrameManager
from frigate.util.memory import trim_heap

from .embeddings import (
    TEXT_MODEL_SEMANTIC_SEARCH_DISABLED,
    Embeddings,
    text_model_status,
    text_model_unload_result,
)

logger = logging.getLogger(__name__)

MAX_THUMBNAILS = 10
_MAX_CONFIG_UPDATES_PER_POLL = 64

GENAI_UPDATE_TOPICS = frozenset(
    {
        CameraConfigUpdateEnum.add.name,
        CameraConfigUpdateEnum.objects.name,
        CameraConfigUpdateEnum.object_genai.name,
        CameraConfigUpdateEnum.review.name,
        CameraConfigUpdateEnum.review_genai.name,
    }
)


class EmbeddingMaintainer(threading.Thread):
    """Handle embedding queue and post event updates."""

    def __init__(
        self,
        config: FrigateConfig,
        metrics: DataProcessorMetrics,
        stop_event: MpEvent,
    ) -> None:
        super().__init__(name="embeddings_maintainer")
        self.config = config
        self.metrics = metrics
        self.embeddings = None
        self.config_updater = CameraConfigUpdateSubscriber(
            self.config,
            self.config.cameras,
            [
                CameraConfigUpdateEnum.add,
                CameraConfigUpdateEnum.remove,
                CameraConfigUpdateEnum.detect,
                CameraConfigUpdateEnum.face_recognition,
                CameraConfigUpdateEnum.ffmpeg,
                CameraConfigUpdateEnum.lpr,
                CameraConfigUpdateEnum.motion,
                CameraConfigUpdateEnum.objects,
                CameraConfigUpdateEnum.object_genai,
                CameraConfigUpdateEnum.refresh,
                CameraConfigUpdateEnum.review,
                CameraConfigUpdateEnum.review_genai,
                CameraConfigUpdateEnum.semantic_search,
                CameraConfigUpdateEnum.zones,
            ],
        )
        self.enrichment_config_subscriber = ConfigSubscriber("config/")

        # Configure Frigate DB
        db = create_database(
            config.database,
            DbRole.EMBEDDINGS,
            timeout=max(
                60, 10 * len([c for c in config.cameras.values() if c.enabled])
            ),
            vectors=True,
        )
        models = [Event, Recordings, ReviewSegment, Trigger]
        db.bind(models)
        self.db = db

        self.genai_manager = GenAIClientManager(config)

        if config.semantic_search.enabled:
            self.embeddings = Embeddings(config, db, metrics, self.genai_manager)

            # Check if we need to re-index events
            if config.semantic_search.reindex:
                self.embeddings.reindex()

            # Sync semantic search triggers in db with config
            self.embeddings.sync_triggers()

        # create communication for updating event descriptions
        self.requestor = InterProcessRequestor()

        self.event_subscriber = EventUpdateSubscriber()
        self.event_end_subscriber = EventEndSubscriber()
        self.event_metadata_publisher = EventMetadataPublisher()
        self.event_metadata_subscriber = EventMetadataSubscriber(
            EventMetadataTypeEnum.regenerate_description
        )
        self.recordings_subscriber = RecordingsDataSubscriber(
            RecordingsDataTypeEnum.saved
        )
        self.review_subscriber = ReviewDataSubscriber("")
        self.detection_subscriber = DetectionSubscriber(DetectionTypeEnum.video.value)
        self.embeddings_responder = EmbeddingsResponder()
        self.frame_manager = SharedMemoryFrameManager()

        self.detected_license_plates: dict[str, dict[str, Any]] = {}

        # model runners to share between realtime and post processors
        self.lpr_model_runner: LicensePlateModelRunner | None = None
        if self.config.lpr.enabled:
            self.lpr_model_runner = LicensePlateModelRunner(
                self.requestor,
                device=self.config.lpr.device,
                model_size=self.config.lpr.model_size,
            )

        # realtime processors
        self.realtime_processors: list[RealTimeProcessorApi] = []

        if self.config.face_recognition.enabled:
            logger.debug("Face recognition enabled, initializing FaceRealTimeProcessor")
            self.realtime_processors.append(
                FaceRealTimeProcessor(
                    self.config, self.requestor, self.event_metadata_publisher, metrics
                )
            )
            logger.debug("FaceRealTimeProcessor initialized successfully")

        if self.config.classification.bird.enabled:
            self.realtime_processors.append(
                BirdRealTimeProcessor(
                    self.config, self.event_metadata_publisher, metrics
                )
            )

        if self.config.lpr.enabled:
            self.realtime_processors.append(
                LicensePlateRealTimeProcessor(
                    self.config,
                    self.requestor,
                    self.event_metadata_publisher,
                    metrics,
                    self.lpr_model_runner,
                    self.detected_license_plates,
                )
            )

        for model_config in self.config.classification.custom.values():
            if not model_config.enabled:
                continue

            self.realtime_processors.append(
                CustomStateClassificationProcessor(
                    self.config, model_config, self.requestor, self.metrics
                )
                if model_config.state_config != None
                else CustomObjectClassificationProcessor(
                    self.config,
                    model_config,
                    self.event_metadata_publisher,
                    self.requestor,
                    self.metrics,
                )
            )

        # post processors
        self.post_processors: list[PostProcessorApi] = []

        if self.config.lpr.enabled:
            self.post_processors.append(
                LicensePlatePostProcessor(
                    self.config,
                    self.requestor,
                    self.event_metadata_publisher,
                    metrics,
                    self.lpr_model_runner,
                    self.detected_license_plates,
                )
            )

        if any(
            c.enabled_in_config and c.audio_transcription.enabled
            for c in self.config.cameras.values()
        ):
            self.post_processors.append(
                AudioTranscriptionPostProcessor(
                    self.config, self.requestor, self.embeddings, metrics
                )
            )

        self.semantic_trigger_processor: SemanticTriggerProcessor | None = None
        if self.config.semantic_search.enabled:
            self.semantic_trigger_processor = SemanticTriggerProcessor(
                db,
                self.config,
                self.requestor,
                self.event_metadata_publisher,
                metrics,
                self.embeddings,
            )
            self.post_processors.append(self.semantic_trigger_processor)

        self._sync_genai_processors()

        self.stop_event = stop_event

        # recordings data
        self.recordings_available_through: dict[str, float] = {}

    def _sync_genai_processors(self) -> None:
        """Create GenAI post processors for cameras that have GenAI enabled.

        Called at startup and again after camera config updates so enabling
        GenAI on the first camera does not require a restart. Processors are
        never removed once created.

        A profile can turn GenAI on without setting enabled_in_config, so both
        flags are checked.
        """
        cameras = self.config.cameras.values()

        if any(
            c.review.genai.enabled or c.review.genai.enabled_in_config for c in cameras
        ) and not any(
            isinstance(p, ReviewDescriptionProcessor) for p in self.post_processors
        ):
            logger.debug("Initializing review description processor")
            self.post_processors.append(
                ReviewDescriptionProcessor(
                    self.config,
                    self.requestor,
                    self.metrics,
                    self.genai_manager,
                )
            )

        if any(
            c.objects.genai.enabled or c.objects.genai.enabled_in_config
            for c in cameras
        ) and not any(
            isinstance(p, ObjectDescriptionProcessor) for p in self.post_processors
        ):
            logger.debug("Initializing object description processor")
            self.post_processors.append(
                ObjectDescriptionProcessor(
                    self.config,
                    self.embeddings,
                    self.requestor,
                    self.metrics,
                    self.genai_manager,
                    self.semantic_trigger_processor,
                )
            )

    def _check_camera_config_updates(self) -> None:
        """Apply camera config updates and register newly enabled processors."""
        updated_topics = self.config_updater.check_for_updates()

        refreshed_cameras = updated_topics.get(CameraConfigUpdateEnum.refresh.name, [])
        if refreshed_cameras:
            close_camera_slots = getattr(self.frame_manager, "close_camera_slots", None)
            if callable(close_camera_slots):
                for camera in refreshed_cameras:
                    close_camera_slots(camera)
            else:
                close_prefix = getattr(self.frame_manager, "close_prefix", None)
                if callable(close_prefix):
                    for camera in refreshed_cameras:
                        close_prefix(f"{camera}_frame")

        if updated_topics.keys() & GENAI_UPDATE_TOPICS:
            self._sync_genai_processors()

    def run(self) -> None:
        """Maintain a SQLite-vec database for semantic search."""
        try:
            while not self.stop_event.is_set():
                self._check_camera_config_updates()
                self._check_enrichment_config_updates()
                self._process_requests()
                self._process_updates()
                self._process_recordings_updates()
                self._process_review_updates()
                self._process_frame_updates()
                self._process_deferred_results()
                self._expire_dedicated_lpr()
                self._process_finalized()
                self._process_event_metadata()

            # Shutdown deferred processors
            for processor in self.realtime_processors:
                processor.shutdown()

            self.config_updater.stop()
            self.enrichment_config_subscriber.stop()
            self.event_subscriber.stop()
            self.event_end_subscriber.stop()
            self.recordings_subscriber.stop()
            self.detection_subscriber.stop()
            self.event_metadata_publisher.stop()
            self.event_metadata_subscriber.stop()
            self.embeddings_responder.stop()
            self.requestor.stop()
        finally:
            # stop the idle watcher threads and close the database once
            # nothing in this process uses them anymore
            if self.embeddings is not None:
                self.embeddings.stop()

            self.db.stop()

        logger.info("Exiting embeddings maintenance...")

    def _check_enrichment_config_updates(self) -> None:
        """Check for enrichment config updates and delegate to processors."""
        for _ in range(_MAX_CONFIG_UPDATES_PER_POLL):
            topic, payload = self.enrichment_config_subscriber.check_for_update()

            if topic is None:
                return

            # Custom classification add/remove requires managing the processor list
            if topic.startswith("config/classification/custom/"):
                self._handle_custom_classification_update(topic, payload)
                continue

            if topic == "config/face_recognition":
                self._handle_face_recognition_update(topic, payload)
                continue

            if topic == "config/lpr":
                self._handle_lpr_update(topic, payload)
                continue

            if topic == "config/classification":
                self._handle_classification_update(topic, payload)
                continue

            if topic == "config/logger":
                if payload is not None:
                    self.config.logger = payload
                apply_logger_config(payload)
            elif topic == "config/database/pool":
                if payload is not None:
                    self.config.database.pool = payload
                    ef_search = getattr(payload, "hnsw_ef_search", None)
                    set_ef_search = getattr(self.db, "set_hnsw_ef_search", None)
                    if ef_search is not None and callable(set_ef_search):
                        try:
                            set_ef_search(ef_search)
                        except ValueError:
                            logger.warning(
                                "Ignoring invalid hnsw_ef_search value %r", ef_search
                            )
            elif topic == "config/database":
                if payload is not None:
                    self.config.database = payload
                    pool = getattr(payload, "pool", None)
                    ef_search = getattr(pool, "hnsw_ef_search", None)
                    set_ef_search = getattr(self.db, "set_hnsw_ef_search", None)
                    if ef_search is not None and callable(set_ef_search):
                        try:
                            set_ef_search(ef_search)
                        except ValueError:
                            logger.warning(
                                "Ignoring invalid hnsw_ef_search value %r", ef_search
                            )
            elif topic == "config/semantic_search":
                if payload is not None:
                    current = self.config.semantic_search
                    updates: dict[str, Any] = {}
                    if self.embeddings is None and payload.enabled:
                        logger.warning(
                            "Enabling semantic_search requires a restart; keeping semantic_search disabled"
                        )
                        updates["enabled"] = False
                    elif self.embeddings is not None and (
                        payload.model != current.model
                        or payload.model_size != current.model_size
                        or payload.device != current.device
                    ):
                        logger.warning(
                            "Semantic search model, model_size, or device change requires a restart; keeping active model %s",
                            current.model,
                        )
                        updates["model"] = current.model
                        updates["model_size"] = current.model_size
                        updates["device"] = current.device

                    effective_payload = (
                        payload.model_copy(update=updates)
                        if updates and hasattr(payload, "model_copy")
                        else payload
                    )
                    self.config.semantic_search = effective_payload
                    idle_unload = getattr(
                        effective_payload, "text_model_idle_unload", None
                    )
                    if self.embeddings is not None and idle_unload is not None:
                        try:
                            self.embeddings.update_idle_unload(idle_unload)
                        except ValueError:
                            logger.warning(
                                "Ignoring invalid text_model_idle_unload value %r",
                                idle_unload,
                            )
            elif topic == "config/ui":
                if payload is not None:
                    self.config.ui = payload
            elif topic == "config/genai":
                self.config.genai = payload
                self.genai_manager.update_config(self.config)

            # Broadcast to all processors; each decides if the topic is relevant
            for processor in self.realtime_processors:
                processor.update_config(topic, payload)

            for processor in self.post_processors:
                processor.update_config(topic, payload)

    def _handle_face_recognition_update(self, topic: str, payload: Any) -> None:
        """Apply live updates, teardown, or lazy startup for face recognition."""
        if payload is None:
            return

        existing_processors = [
            p for p in self.realtime_processors if isinstance(p, FaceRealTimeProcessor)
        ]

        if not payload.enabled:
            self.config.face_recognition = payload
            if existing_processors:
                for processor in existing_processors:
                    processor.shutdown()
                self.realtime_processors = [
                    p
                    for p in self.realtime_processors
                    if not isinstance(p, FaceRealTimeProcessor)
                ]
                existing_processors.clear()
                gc.collect()
                trim_heap()
                logger.info("Disabled face recognition processor and reclaimed memory")
            return

        if not existing_processors:
            self.config.face_recognition = payload
            try:
                os.makedirs(FACE_DIR, exist_ok=True)
                processor = FaceRealTimeProcessor(
                    self.config,
                    self.requestor,
                    self.event_metadata_publisher,
                    self.metrics,
                )
            except (OSError, RuntimeError, ValueError, ImportError):
                logger.exception("Failed to initialize FaceRealTimeProcessor")
                return

            self.realtime_processors.append(processor)
            logger.info("Enabled face recognition processor dynamically")
            return

        current = self.config.face_recognition
        effective_payload = payload
        updates: dict[str, Any] = {}
        if payload.model_size != current.model_size:
            logger.warning(
                "Face recognition model_size change requires a restart; keeping active model_size=%s",
                current.model_size,
            )
            updates["model_size"] = current.model_size
        current_device = getattr(current, "device", None)
        payload_device = getattr(payload, "device", None)
        if payload_device != current_device:
            logger.warning(
                "Face recognition device change requires a restart; keeping active device=%s",
                current_device,
            )
            updates["device"] = current_device
        if updates and hasattr(payload, "model_copy"):
            effective_payload = payload.model_copy(update=updates)

        self.config.face_recognition = effective_payload
        for processor in existing_processors:
            processor.update_config(topic, effective_payload)

    def _handle_lpr_update(self, topic: str, payload: Any) -> None:
        """Apply live updates, teardown, or lazy startup for LPR."""
        if payload is None:
            return

        existing_rt = [
            p
            for p in self.realtime_processors
            if isinstance(p, LicensePlateRealTimeProcessor)
        ]
        existing_post = [
            p for p in self.post_processors if isinstance(p, LicensePlatePostProcessor)
        ]
        is_initialized = bool(
            existing_rt or existing_post or self.lpr_model_runner is not None
        )

        if not payload.enabled:
            self.config.lpr = payload
            if is_initialized:
                for processor in existing_rt:
                    processor.shutdown()
                for processor in existing_post:
                    shutdown_fn = getattr(processor, "shutdown", None)
                    if callable(shutdown_fn):
                        shutdown_fn()
                self.realtime_processors = [
                    p
                    for p in self.realtime_processors
                    if not isinstance(p, LicensePlateRealTimeProcessor)
                ]
                self.post_processors = [
                    p
                    for p in self.post_processors
                    if not isinstance(p, LicensePlatePostProcessor)
                ]
                self.lpr_model_runner = None
                self.detected_license_plates.clear()
                existing_rt.clear()
                existing_post.clear()
                gc.collect()
                trim_heap()
                logger.info("Disabled LPR processors and reclaimed memory")
            return

        if not is_initialized:
            self.config.lpr = payload
            model_runner: LicensePlateModelRunner | None = None
            rt_processor: LicensePlateRealTimeProcessor | None = None
            post_processor: LicensePlatePostProcessor | None = None
            try:
                model_runner = LicensePlateModelRunner(
                    self.requestor,
                    device=payload.device,
                    model_size=payload.model_size,
                )
                rt_processor = LicensePlateRealTimeProcessor(
                    self.config,
                    self.requestor,
                    self.event_metadata_publisher,
                    self.metrics,
                    model_runner,
                    self.detected_license_plates,
                )
                post_processor = LicensePlatePostProcessor(
                    self.config,
                    self.requestor,
                    self.event_metadata_publisher,
                    self.metrics,
                    model_runner,
                    self.detected_license_plates,
                )
            except (OSError, RuntimeError, ValueError, ImportError):
                if rt_processor is not None:
                    rt_processor.shutdown()
                if post_processor is not None:
                    post_processor.shutdown()
                model_runner = None
                rt_processor = None
                post_processor = None
                gc.collect()
                trim_heap()
                logger.exception("Failed to initialize LPR processors")
                return

            self.lpr_model_runner = model_runner
            self.realtime_processors.append(rt_processor)
            self.post_processors.append(post_processor)
            logger.info("Enabled LPR processors dynamically")
            return

        current = self.config.lpr
        effective_payload = payload
        if payload.model_size != current.model_size or payload.device != current.device:
            logger.warning(
                "LPR model_size or device change requires a restart; keeping active model_size=%s device=%s",
                current.model_size,
                current.device,
            )
            if hasattr(payload, "model_copy"):
                effective_payload = payload.model_copy(
                    update={
                        "model_size": current.model_size,
                        "device": current.device,
                    }
                )

        self.config.lpr = effective_payload
        for processor in existing_rt:
            processor.update_config(topic, effective_payload)
        for processor in existing_post:
            processor.update_config(topic, effective_payload)

    def _handle_classification_update(self, topic: str, payload: Any) -> None:
        """Apply live updates, teardown, or lazy startup for bird classification."""
        if payload is None:
            return

        self.config.classification = payload
        bird_config = getattr(payload, "bird", None)
        if bird_config is None:
            return

        existing_bird = [
            p for p in self.realtime_processors if isinstance(p, BirdRealTimeProcessor)
        ]

        if not bird_config.enabled:
            if existing_bird:
                for processor in existing_bird:
                    processor.shutdown()
                self.realtime_processors = [
                    p
                    for p in self.realtime_processors
                    if not isinstance(p, BirdRealTimeProcessor)
                ]
                existing_bird.clear()
                gc.collect()
                trim_heap()
                logger.info(
                    "Disabled bird classification processor and reclaimed memory"
                )
            return

        if not existing_bird:
            try:
                processor = BirdRealTimeProcessor(
                    self.config,
                    self.event_metadata_publisher,
                    self.metrics,
                )
            except (OSError, RuntimeError, ValueError, ImportError):
                logger.exception("Failed to initialize BirdRealTimeProcessor")
                return

            self.realtime_processors.append(processor)
            logger.info("Enabled bird classification processor dynamically")
            return

        for processor in existing_bird:
            processor.update_config(topic, payload)

    def _remove_custom_classification_processor(self, model_name: str) -> None:
        """Shut down and drop any running processor for a custom model."""
        remaining = []
        for processor in self.realtime_processors:
            if (
                isinstance(
                    processor,
                    (
                        CustomStateClassificationProcessor,
                        CustomObjectClassificationProcessor,
                    ),
                )
                and processor.model_config.name == model_name
            ):
                processor.shutdown()
            else:
                remaining.append(processor)
        self.realtime_processors = remaining

    def _handle_custom_classification_update(
        self, topic: str, model_config: Any
    ) -> None:
        """Handle add/remove of custom classification processors."""
        model_name = topic.split("/")[-1]

        if model_config is None:
            self._remove_custom_classification_processor(model_name)
            logger.info(
                f"Successfully removed classification processor for model: {model_name}"
            )
            return

        self.config.classification.custom[model_name] = model_config

        # A disabled model must not run; tear down any existing processor and
        # do not register a new one.
        if not model_config.enabled:
            self._remove_custom_classification_processor(model_name)
            logger.info(f"Disabled classification processor for model: {model_name}")
            return

        for processor in self.realtime_processors:
            if (
                isinstance(
                    processor,
                    (
                        CustomStateClassificationProcessor,
                        CustomObjectClassificationProcessor,
                    ),
                )
                and processor.model_config.name == model_name
            ):
                processor.model_config = model_config
                logger.debug(
                    f"Updated config for classification processor: {model_name}"
                )
                return

        if model_config.state_config is not None:
            processor = CustomStateClassificationProcessor(
                self.config, model_config, self.requestor, self.metrics
            )
        else:
            processor = CustomObjectClassificationProcessor(
                self.config,
                model_config,
                self.event_metadata_publisher,
                self.requestor,
                self.metrics,
            )

        self.realtime_processors.append(processor)
        logger.info(
            f"Added classification processor for model: {model_name} (type: {type(processor).__name__})"
        )

    def _process_requests(self) -> None:
        """Process embeddings requests"""

        def _handle_request(topic: str, data: dict[str, Any]) -> str:
            try:
                # the text model topics answer even with semantic search off,
                # so the API always gets a structured status
                if topic == EmbeddingsRequestEnum.get_text_model_status.value:
                    if self.embeddings is None:
                        return text_model_status(
                            False, None, None, TEXT_MODEL_SEMANTIC_SEARCH_DISABLED
                        )

                    return self.embeddings.get_text_model_status()
                elif topic == EmbeddingsRequestEnum.unload_text_model.value:
                    if self.embeddings is None:
                        return text_model_unload_result(
                            False, None, TEXT_MODEL_SEMANTIC_SEARCH_DISABLED
                        )

                    return self.embeddings.unload_text_model()

                # First handle the embedding-specific topics when semantic search is enabled
                if self.config.semantic_search.enabled:
                    if topic == EmbeddingsRequestEnum.embed_description.value:
                        return serialize(
                            self.embeddings.embed_description(
                                data["id"], data["description"]
                            ),
                            pack=False,
                        )
                    elif topic == EmbeddingsRequestEnum.embed_thumbnail.value:
                        thumbnail = base64.b64decode(data["thumbnail"])
                        return serialize(
                            self.embeddings.embed_thumbnail(data["id"], thumbnail),
                            pack=False,
                        )
                    elif topic == EmbeddingsRequestEnum.embed_query_image.value:
                        if self.embeddings is None or not isinstance(data, dict):
                            return None

                        encoded_image = data.get("image")
                        if not isinstance(encoded_image, str) or not encoded_image:
                            return None

                        try:
                            raw_image = base64.b64decode(encoded_image, validate=True)
                            if not raw_image:
                                return None

                            embedding = self.embeddings.embed_thumbnail(
                                "", raw_image, upsert=False
                            )
                        except (ValueError, TypeError, OSError, EOFError):
                            logger.warning(
                                "Invalid image supplied for embed_query_image"
                            )
                            return None

                        return serialize(embedding, pack=False)
                    elif topic == EmbeddingsRequestEnum.generate_search.value:
                        return serialize(
                            self.embeddings.embed_description("", data, upsert=False),
                            pack=False,
                        )
                    elif topic == EmbeddingsRequestEnum.reindex.value:
                        response = self.embeddings.start_reindex()
                        return "started" if response else "in_progress"

                processors = [self.realtime_processors, self.post_processors]
                for processor_list in processors:
                    for processor in processor_list:
                        resp = processor.handle_request(topic, data)
                        if resp is not None:
                            return resp

                logger.error(f"No processor handled the topic {topic}")
                return None
            except Exception as e:
                logger.exception(f"Unable to handle embeddings request {e}")

        self.embeddings_responder.check_for_request(_handle_request)

    def _process_updates(self) -> None:
        """Process event updates"""
        update = self.event_subscriber.check_for_update()

        if update is None:
            return

        source_type, event_type, camera, frame_name, data = update

        logger.debug(
            f"Received update - source_type: {source_type}, camera: {camera}, data label: {data.get('label') if data else 'None'}"
        )

        if not camera or source_type != EventTypeEnum.tracked_object:
            logger.debug(
                f"Skipping update - camera: {camera}, source_type: {source_type}"
            )
            return

        if self.config.semantic_search.enabled:
            self.embeddings.update_stats()

        camera_config = self.config.cameras.get(camera)
        if camera_config is None:
            return

        # no need to process updated objects if no processors are active
        if len(self.realtime_processors) == 0 and len(self.post_processors) == 0:
            logger.debug(
                f"No processors active - realtime: {len(self.realtime_processors)}, post: {len(self.post_processors)}"
            )
            return

        # Create our own thumbnail based on the bounding box and the frame time
        try:
            yuv_frame = self.frame_manager.get(
                frame_name, camera_config.frame_shape_yuv
            )
        except FileNotFoundError:
            logger.debug(f"Frame {frame_name} not found for camera {camera}")
            pass

        if yuv_frame is None:
            logger.debug(
                "Unable to process object update because frame is unavailable."
            )
            return

        logger.debug(
            f"Processing {len(self.realtime_processors)} realtime processors for object {data.get('id')} (label: {data.get('label')})"
        )
        for processor in self.realtime_processors:
            logger.debug(f"Calling process_frame on {processor.__class__.__name__}")
            processor.process_frame(data, yuv_frame)

        for processor in self.post_processors:
            if isinstance(processor, ObjectDescriptionProcessor):
                # skip end events — _process_finalized handles them via event_end_subscriber.
                # processing them here can re-create tracked_events entries after cleanup
                # when the event_subscriber queue is backlogged behind event_end_subscriber.
                if event_type == EventStateEnum.end:
                    continue

                processor.process_data(
                    {
                        "camera": camera,
                        "data": data,
                        "state": "update",
                        "yuv_frame": yuv_frame,
                    },
                    PostProcessDataEnum.tracked_object,
                )

        self.frame_manager.close(frame_name)

    def _process_finalized(self) -> None:
        """Process the end of an event."""
        while True:
            ended = self.event_end_subscriber.check_for_update()

            if ended == None:
                break

            event_id, camera, updated_db = ended

            # expire in realtime processors
            for processor in self.realtime_processors:
                processor.expire_object(event_id, camera)

            thumbnail: bytes | None = None

            if updated_db:
                try:
                    event: Event = Event.get(Event.id == event_id)
                except DoesNotExist:
                    for processor in self.post_processors:
                        if isinstance(processor, ObjectDescriptionProcessor):
                            processor.cleanup_event(event_id)
                    continue

                # Skip the event if not an object
                if event.data.get("type") != "object":
                    for processor in self.post_processors:
                        if isinstance(processor, ObjectDescriptionProcessor):
                            processor.cleanup_event(event_id)
                    continue

                # Extract valid thumbnail
                thumbnail = get_event_thumbnail_bytes(event)

                # Embed the thumbnail
                self._embed_thumbnail(event_id, thumbnail)

            # call any defined post processors
            for processor in self.post_processors:
                if isinstance(processor, LicensePlatePostProcessor):
                    recordings_available = self.recordings_available_through.get(camera)
                    if (
                        recordings_available is not None
                        and event_id in self.detected_license_plates
                        and self.config.cameras[camera].type != "lpr"
                    ):
                        processor.process_data(
                            {
                                "event_id": event_id,
                                "camera": camera,
                                "recordings_available": self.recordings_available_through[
                                    camera
                                ],
                                "obj_data": self.detected_license_plates[event_id][
                                    "obj_data"
                                ],
                            },
                            PostProcessDataEnum.recording,
                        )
                elif isinstance(processor, AudioTranscriptionPostProcessor):
                    continue
                elif isinstance(processor, SemanticTriggerProcessor):
                    processor.process_data(
                        {"event_id": event_id, "camera": camera, "type": "image"},
                        PostProcessDataEnum.tracked_object,
                    )
                elif isinstance(processor, ObjectDescriptionProcessor):
                    if not updated_db:
                        # Still need to cleanup tracked events even if not processing
                        processor.cleanup_event(event_id)
                        continue

                    processor.process_data(
                        {
                            "event": event,
                            "camera": camera,
                            "state": "finalize",
                            "thumbnail": thumbnail,
                        },
                        PostProcessDataEnum.tracked_object,
                    )
                else:
                    processor.process_data(
                        {"event_id": event_id, "camera": camera},
                        PostProcessDataEnum.tracked_object,
                    )

    def _expire_dedicated_lpr(self) -> None:
        """Remove plates not seen for longer than expiration timeout for dedicated lpr cameras."""
        now = datetime.datetime.now().timestamp()

        to_remove = []

        for id, data in self.detected_license_plates.items():
            last_seen = data.get("last_seen", 0)
            if not last_seen:
                continue

            if now - last_seen > self.config.cameras[data["camera"]].lpr.expire_time:
                to_remove.append(id)
        for id in to_remove:
            self.event_metadata_publisher.publish(
                (id, now),
                EventMetadataTypeEnum.manual_event_end.value,
            )
            self.detected_license_plates.pop(id)

    def _process_recordings_updates(self) -> None:
        """Process recordings updates."""
        while True:
            update = self.recordings_subscriber.check_for_update()

            if not update:
                break

            (raw_topic, payload) = update

            if not raw_topic or not payload:
                break

            topic = str(raw_topic)

            if topic.endswith(RecordingsDataTypeEnum.saved.value):
                camera, recordings_available_through_timestamp, _ = payload

                self.recordings_available_through[camera] = (
                    recordings_available_through_timestamp
                )

                logger.debug(
                    f"{camera} now has recordings available through {recordings_available_through_timestamp}"
                )

    def _process_review_updates(self) -> None:
        """Process review updates."""
        while True:
            review_updates = self.review_subscriber.check_for_update()

            if review_updates == None:
                break

            for processor in self.post_processors:
                if isinstance(processor, ReviewDescriptionProcessor):
                    processor.process_data(review_updates, PostProcessDataEnum.review)

    def _process_event_metadata(self):
        # Check for regenerate description requests
        (topic, payload) = self.event_metadata_subscriber.check_for_update()

        if topic is None:
            return

        event_id, source, force = payload

        if event_id:
            for processor in self.post_processors:
                if isinstance(processor, ObjectDescriptionProcessor):
                    processor.handle_request(
                        "regenerate_description",
                        {
                            "event_id": event_id,
                            "source": RegenerateDescriptionEnum(source),
                            "force": force,
                        },
                    )

    def _process_frame_updates(self) -> None:
        """Process event updates"""
        (topic, data) = self.detection_subscriber.check_for_update()

        if topic is None:
            return

        camera, frame_name, _, _, motion_boxes, _ = data

        if not camera or camera not in self.config.cameras:
            return

        camera_config = self.config.cameras.get(camera)
        if camera_config is None:
            return

        dedicated_lpr_enabled = (
            camera_config.type == CameraTypeEnum.lpr
            and "license_plate" not in camera_config.objects.track
        )

        has_enabled_custom = any(
            c.enabled for c in self.config.classification.custom.values()
        )

        if not dedicated_lpr_enabled and not has_enabled_custom:
            # no active features that use this data
            return

        try:
            yuv_frame = self.frame_manager.get(
                frame_name, camera_config.frame_shape_yuv
            )
        except FileNotFoundError:
            pass

        if yuv_frame is None:
            logger.debug(
                "Unable to process dedicated LPR update because frame is unavailable."
            )
            return

        for processor in self.realtime_processors:
            if (
                dedicated_lpr_enabled
                and len(motion_boxes) > 0
                and isinstance(processor, LicensePlateRealTimeProcessor)
            ):
                processor.process_frame(camera, yuv_frame, True)

            if isinstance(processor, CustomStateClassificationProcessor):
                processor.process_frame(
                    {"camera": camera, "motion": motion_boxes}, yuv_frame
                )

        self.frame_manager.close(frame_name)

    def _process_deferred_results(self) -> None:
        """Drain results from deferred processors and perform IPC side-effects."""
        for processor in self.realtime_processors:
            results = processor.drain_results()

            for result in results:
                if result.get("type") != "classification":
                    continue

                if result["processor"] == "state":
                    self.requestor.send_data(
                        f"{result['camera']}/classification/{result['model_name']}",
                        result["state"],
                    )
                elif result["processor"] == "object":
                    object_id = result["object_id"]
                    camera = result["camera"]
                    timestamp = result["timestamp"]
                    model_name = result["model_name"]
                    label = result["label"]
                    score = result["score"]
                    classification_type = result["classification_type"]

                    if classification_type == ObjectClassificationType.sub_label:
                        self.event_metadata_publisher.publish(
                            (object_id, label, score),
                            EventMetadataTypeEnum.sub_label,
                        )
                        self.requestor.send_data(
                            "tracked_object_update",
                            json.dumps(
                                {
                                    "type": TrackedObjectUpdateTypesEnum.classification,
                                    "id": object_id,
                                    "camera": camera,
                                    "timestamp": timestamp,
                                    "model": model_name,
                                    "sub_label": label,
                                    "score": score,
                                }
                            ),
                        )
                    elif classification_type == ObjectClassificationType.attribute:
                        self.event_metadata_publisher.publish(
                            (object_id, model_name, label, score),
                            EventMetadataTypeEnum.attribute.value,
                        )
                        self.requestor.send_data(
                            "tracked_object_update",
                            json.dumps(
                                {
                                    "type": TrackedObjectUpdateTypesEnum.classification,
                                    "id": object_id,
                                    "camera": camera,
                                    "timestamp": timestamp,
                                    "model": model_name,
                                    "attribute": label,
                                    "score": score,
                                }
                            ),
                        )

    def _embed_thumbnail(self, event_id: str, thumbnail: bytes) -> None:
        """Embed the thumbnail for an event."""
        if not self.config.semantic_search.enabled:
            return

        try:
            self.embeddings.embed_thumbnail(event_id, thumbnail)
        except ValueError:
            logger.warning(f"Failed to embed thumbnail for event {event_id}")
