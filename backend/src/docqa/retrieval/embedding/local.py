"""选择向量模型并提供本地 BGE 编码。"""

from functools import lru_cache
from pathlib import Path
from threading import BoundedSemaphore, Lock

import numpy as np
from tokenizers import Tokenizer

from docqa.infrastructure.settings import get_settings
from docqa.retrieval.embedding.model_files import FILES, matches, model_directory

QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："


class EmbeddingUnavailable(Exception):
    pass


class LocalEncoder:
    def __init__(self, folder: Path):
        import onnxruntime as ort

        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        try:
            if not all(matches(folder / name, digest) for _, name, digest in FILES):
                raise ValueError("本地模型文件或校验值有误")
            self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
            self.tokenizer.enable_truncation(max_length=512)
            self.tokenizer.no_padding()
            self.slots = BoundedSemaphore(2)
            self.model = ort.InferenceSession(str(folder / "model.onnx"), sess_options=options,
                                              providers=["CPUExecutionProvider"])
        except Exception as exc:
            raise EmbeddingUnavailable("本地向量模型无法加载，请运行 scripts/setup_embedding_model.py") from exc

    def encode(self, texts: list[str]) -> np.ndarray:
        # 对超出 512 token 的片段保留后续窗口；分批补齐到本批最大长度。
        windows = []
        for i, text in enumerate(texts):
            first = self.tokenizer.encode(text)
            windows.extend((i, window) for window in (first, *first.overflowing))
        pooled = np.zeros((len(texts), 512), dtype=np.float32)
        batch_size = get_settings().embedding.batch_size
        for start in range(0, len(windows), batch_size):
            batch = windows[start:start + batch_size]
            width = max(len(w.ids) for _, w in batch)
            ids = np.zeros((len(batch), width), dtype=np.int64)
            mask = np.zeros_like(ids)
            for i, (_, w) in enumerate(batch):
                length = len(w.ids)
                ids[i, :length] = w.ids
                mask[i, :length] = 1
            inputs = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
            with self.slots:
                try:
                    hidden, = self.model.run(["last_hidden_state"], inputs)
                except Exception as exc:
                    raise EmbeddingUnavailable("本地模型推理失败，请检查模型和可用内存") from exc
            vectors = self._normalized(hidden[:, 0, :])
            for (i, window), vector in zip(batch, vectors, strict=True):
                pooled[i] += vector * max(1, len(window.ids) - 2)
        return self._normalized(pooled)

    @staticmethod
    def _normalized(vectors):
        lengths = np.linalg.norm(vectors, axis=1, keepdims=True)
        if vectors.shape[1] != 512 or not np.isfinite(lengths).all() or np.any(lengths == 0):
            raise EmbeddingUnavailable("向量模型输出的维度或数值无效")
        return vectors / lengths


@lru_cache(maxsize=1)
def _encoder(folder: Path) -> LocalEncoder:
    return LocalEncoder(folder)


_load_lock = Lock()


def local_encoder() -> LocalEncoder:
    with _load_lock:
        return _encoder(model_directory())
