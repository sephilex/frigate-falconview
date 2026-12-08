"""JinaV2 Embeddings."""

import io
import logging
import os
import threading
from typing import Any

import numpy as np
from PIL import Image
from transformers import AutoTokenizer
from transformers.utils.logging import disable_progress_bar, set_verbosity_error

from frigate.comms.inter_process import InterProcessRequestor
from frigate.const import MODEL_CACHE_DIR, UPDATE_MODEL_STATE
from frigate.detectors.detection_runners import BaseModelRunner, get_optimized_runner
from frigate.embeddings.types import EnrichmentModelTypeEnum
from frigate.types import ModelStatusTypesEnum
from frigate.util.downloader import ModelDownloader

from .base_embedding import BaseEmbedding
from .jina_v1_embedding import load_cached_tokenizer

# disables the progress bar and download logging for downloading tokenizers and image processors
disable_progress_bar()
set_verbosity_error()
logger = logging.getLogger(__name__)

# Optional text and vision halves of model_fp16.onnx. When both are placed in
# MODEL_CACHE_DIR/jinaai/jina-clip-v2/ next to preprocessor_config.json, the
# large model uses them and never downloads model_fp16.onnx, and a text query
# no longer runs the vision tower on a dummy image. The text half outputs
# text_embeds from input_ids, the vision half image_embeds from pixel_values.
SPLIT_MODEL_FILES = ("text_fp16.onnx", "vision_fp16.onnx")


def split_model_state(download_path: str) -> tuple[bool, bool]:
    """Return whether the split text and vision model files exist locally.

    Args:
        download_path: Directory holding the jina-clip-v2 model files

    Returns:
        A (text, vision) tuple of existence flags
    """
    text, vision = (
        os.path.exists(os.path.join(download_path, name)) for name in SPLIT_MODEL_FILES
    )
    return text, vision


def uses_split_models(model_size: str, download_path: str) -> bool:
    """Return whether the large model runs from the split text and vision files."""
    return model_size == "large" and all(split_model_state(download_path))


class JinaV2Embedding(BaseEmbedding):
    def __init__(
        self,
        model_size: str,
        requestor: InterProcessRequestor,
        device: str = "AUTO",
        embedding_type: str = None,
    ):
        model_file = (
            "model_fp16.onnx" if model_size == "large" else "model_quantized.onnx"
        )
        HF_ENDPOINT = os.environ.get("HF_ENDPOINT", "https://huggingface.co")
        download_path = os.path.join(MODEL_CACHE_DIR, "jinaai/jina-clip-v2")
        self._use_split = uses_split_models(model_size, download_path)
        download_urls = {
            "preprocessor_config.json": f"{HF_ENDPOINT}/jinaai/jina-clip-v2/resolve/main/preprocessor_config.json",
        }

        if not self._use_split:
            download_urls = {
                model_file: f"{HF_ENDPOINT}/jinaai/jina-clip-v2/resolve/main/onnx/{model_file}",
                **download_urls,
            }

            if model_size == "large" and any(split_model_state(download_path)):
                logger.warning(
                    "Only one of %s exists in %s, both are needed to use the split jina-clip-v2 models, using %s",
                    " and ".join(SPLIT_MODEL_FILES),
                    download_path,
                    model_file,
                )

        super().__init__(
            model_name="jinaai/jina-clip-v2",
            model_file=model_file,
            download_urls=download_urls,
        )
        self.tokenizer_file = "tokenizer"
        self.embedding_type = embedding_type
        self.requestor = requestor
        self.model_size = model_size
        self.device = device
        self.download_path = download_path
        self.tokenizer = None
        self.image_processor = None
        self.runner: BaseModelRunner | None = None
        # only set while the split text and vision models are in use
        self.text_runner: BaseModelRunner | None = None
        self.vision_runner: BaseModelRunner | None = None
        self._split_active = False

        # Lock to prevent concurrent calls (text and vision share this instance)
        self._call_lock = threading.Lock()

        # download the model and tokenizer, the split files are only checked
        # so that their state is reported like the other model files
        files_names = list(self.download_urls.keys()) + [self.tokenizer_file]

        if self._use_split:
            files_names += list(SPLIT_MODEL_FILES)
        if not all(
            os.path.exists(os.path.join(self.download_path, n)) for n in files_names
        ):
            logger.debug(f"starting model download for {self.model_name}")
            self.downloader = ModelDownloader(
                model_name=self.model_name,
                download_path=self.download_path,
                file_names=files_names,
                download_func=self._download_model,
            )
            self.downloader.ensure_model_files()
            # Avoid lazy loading in worker threads: block until downloads complete
            # and load the model on the main thread during initialization.
            self._load_model_and_utils()
        else:
            self.downloader = None
            ModelDownloader.mark_files_state(
                self.requestor,
                self.model_name,
                files_names,
                ModelStatusTypesEnum.downloaded,
            )
            self._load_model_and_utils()
            logger.debug(f"models are already downloaded for {self.model_name}")

    def _download_model(self, path: str):
        try:
            file_name = os.path.basename(path)

            if file_name in self.download_urls:
                ModelDownloader.download_from_url(self.download_urls[file_name], path)
            elif file_name == self.tokenizer_file:
                if not os.path.exists(os.path.join(path, self.model_name)):
                    logger.info(f"Downloading {self.model_name} tokenizer")

                tokenizer = AutoTokenizer.from_pretrained(
                    self.model_name,
                    trust_remote_code=True,
                    cache_dir=os.path.join(
                        MODEL_CACHE_DIR, self.model_name, "tokenizer"
                    ),
                    clean_up_tokenization_spaces=True,
                )
                tokenizer.save_pretrained(path)
            self.requestor.send_data(
                UPDATE_MODEL_STATE,
                {
                    "model": f"{self.model_name}-{file_name}",
                    "state": ModelStatusTypesEnum.downloaded,
                },
            )
        except Exception:
            self.requestor.send_data(
                UPDATE_MODEL_STATE,
                {
                    "model": f"{self.model_name}-{file_name}",
                    "state": ModelStatusTypesEnum.error,
                },
            )

    def _load_runner(self, file_name: str) -> BaseModelRunner:
        return get_optimized_runner(
            os.path.join(self.download_path, file_name),
            self.device,
            model_type=EnrichmentModelTypeEnum.jina_v2.value,
        )

    def _load_model_and_utils(self):
        if self.tokenizer is None:
            self.tokenizer = load_cached_tokenizer(
                self.model_name,
                os.path.join(MODEL_CACHE_DIR, self.model_name, "tokenizer"),
            )

        if self.runner is not None:
            return

        if self.downloader:
            self.downloader.wait_for_download()

        if self._use_split and self._load_split_runners():
            return

        self.runner = self._load_runner(self.model_file)

    def _load_split_runners(self) -> bool:
        """Load the split text and vision models.

        Returns:
            True if both loaded, False if model_fp16.onnx should be used instead
        """
        try:
            vision_runner = self._load_runner(SPLIT_MODEL_FILES[1])
            text_runner = self._load_runner(SPLIT_MODEL_FILES[0])
        except Exception:
            if not os.path.exists(os.path.join(self.download_path, self.model_file)):
                logger.error(
                    "Failed to load the split jina-clip-v2 models and %s is missing",
                    self.model_file,
                )
                raise

            logger.warning(
                "Failed to load the split jina-clip-v2 models, falling back to %s",
                self.model_file,
                exc_info=True,
            )
            self._use_split = False
            return False

        # runner is what tells whether the model is loaded, the vision half
        # stays loaded while the text half may be released when idle
        self.vision_runner = vision_runner
        self.text_runner = text_runner
        self.runner = vision_runner
        self._split_active = True
        logger.info("Using split jina-clip-v2 text/vision models")
        return True

    @property
    def uses_split_models(self) -> bool:
        """Return whether the split text and vision models are in use."""
        return self._split_active

    def _get_split_runner(self) -> tuple[BaseModelRunner, str, str]:
        """Return the split runner, input name, and output name to use."""
        if self.embedding_type == "text":
            # reload the text half if the idle unloader released it
            if self.text_runner is None:
                self.text_runner = self._load_runner(SPLIT_MODEL_FILES[0])

            return self.text_runner, "input_ids", "text_embeds"

        if self.embedding_type == "vision":
            assert self.vision_runner is not None
            return self.vision_runner, "pixel_values", "image_embeds"

        raise ValueError("Invalid embedding type")

    @staticmethod
    def _select_split_output(
        runner: BaseModelRunner, outputs: Any, output_name: str
    ) -> np.ndarray:
        """Pick the embeddings output of a split model as a 2D float32 array."""
        index = 0
        get_output_names = getattr(runner, "get_output_names", None)

        if callable(get_output_names):
            names = list(get_output_names())

            if output_name in names:
                index = names.index(output_name)

        embeddings = np.asarray(outputs[index])

        if embeddings.ndim != 2:
            raise ValueError(
                f"Expected 2D {output_name} output from the split jina-clip-v2 model, got shape {embeddings.shape}"
            )

        return embeddings.astype(np.float32, copy=False)

    def _preprocess_image(self, image_data: bytes | Image.Image) -> np.ndarray:
        """
        Manually preprocess a single image from bytes or PIL.Image to (3, 512, 512).
        """
        if isinstance(image_data, bytes):
            image = Image.open(io.BytesIO(image_data))
        else:
            image = image_data

        if image.mode != "RGB":
            image = image.convert("RGB")

        image = image.resize((512, 512), Image.Resampling.LANCZOS)

        # Convert to numpy array, normalize to [0, 1], and transpose to (channels, height, width)
        image_array = np.array(image, dtype=np.float32) / 255.0
        image_array = np.transpose(image_array, (2, 0, 1))  # (H, W, C) -> (C, H, W)

        return image_array

    def _preprocess_inputs(self, raw_inputs):
        """
        Preprocess inputs into a list of real input tensors (no dummies).
        - For text: Returns list of input_ids.
        - For vision: Returns list of pixel_values.
        """
        if not isinstance(raw_inputs, list):
            raw_inputs = [raw_inputs]

        processed = []
        if self.embedding_type == "text":
            for text in raw_inputs:
                input_ids = self.tokenizer([text], return_tensors="np")["input_ids"]
                processed.append(input_ids)
        elif self.embedding_type == "vision":
            for img in raw_inputs:
                pixel_values = self._preprocess_image(img)
                processed.append(
                    pixel_values[np.newaxis, ...]
                )  # Add batch dim: (1, 3, 512, 512)
        else:
            raise ValueError(
                f"Invalid embedding_type: {self.embedding_type}. Must be 'text' or 'vision'."
            )
        return processed

    def _postprocess_outputs(self, outputs):
        """
        Process ONNX model outputs, truncating each embedding in the array to truncate_dim.
        - outputs: NumPy array of embeddings.
        - Returns: List of truncated embeddings.
        """
        # size of vector in database
        truncate_dim = 768

        # jina v2 defaults to 1024 and uses Matryoshka representation, so
        # truncating only causes an extremely minor decrease in retrieval accuracy
        if outputs.shape[-1] > truncate_dim:
            outputs = outputs[..., :truncate_dim]

        return outputs

    def __call__(
        self, inputs: list[str] | list[Image.Image] | list[str], embedding_type=None
    ) -> list[np.ndarray]:
        # Lock the entire call to prevent race conditions when text and vision
        # embeddings are called concurrently from different threads
        with self._call_lock:
            self.embedding_type = embedding_type
            if not self.embedding_type:
                raise ValueError(
                    "embedding_type must be specified either in __init__ or __call__"
                )

            self._load_model_and_utils()
            processed = self._preprocess_inputs(inputs)
            batch_size = len(processed)

            if self._split_active:
                runner, input_name, output_name = self._get_split_runner()
                outputs = runner.run({input_name: np.stack([x[0] for x in processed])})
                embeddings = self._postprocess_outputs(
                    self._select_split_output(runner, outputs, output_name)
                )
                return [embedding for embedding in embeddings]

            # Prepare ONNX inputs with matching batch sizes
            onnx_inputs = {}
            if self.embedding_type == "text":
                onnx_inputs["input_ids"] = np.stack([x[0] for x in processed])
                onnx_inputs["pixel_values"] = np.zeros(
                    (batch_size, 3, 512, 512), dtype=np.float32
                )
            elif self.embedding_type == "vision":
                onnx_inputs["input_ids"] = np.zeros((batch_size, 16), dtype=np.int64)
                onnx_inputs["pixel_values"] = np.stack([x[0] for x in processed])
            else:
                raise ValueError("Invalid embedding type")

            # Run inference
            outputs = self.runner.run(onnx_inputs)
            if self.embedding_type == "text":
                embeddings = outputs[2]  # text embeddings
            elif self.embedding_type == "vision":
                embeddings = outputs[3]  # image embeddings
            else:
                raise ValueError("Invalid embedding type")

            embeddings = self._postprocess_outputs(embeddings)
            return [embedding for embedding in embeddings]
