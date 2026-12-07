"""本地 BGE 编码器。模型只在向量检索或预建索引时加载。"""

from functools import lru_cache
import os
from pathlib import Path
from threading import Lock

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

MODEL_KEY = "bge-small-zh-v1.5:75c43b0:int8:cls:body-v1"
BATCH_SIZE = 16


class EmbeddingUnavailable(Exception):
    pass


class LocalEncoder:
    def __init__(self, folder: Path):
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        try:
            self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
            self.tokenizer.enable_truncation(max_length=512)
            self.tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
            self.model = ort.InferenceSession(str(folder / "model.onnx"), sess_options=options,
                                              providers=["CPUExecutionProvider"])
        except Exception as exc:
            raise EmbeddingUnavailable("本地向量模型无法加载，请运行 scripts/setup_embedding_model.py") from exc

    def encode(self, texts: list[str]) -> np.ndarray:
        tokens = self.tokenizer.encode_batch(texts)
        inputs = {key: np.asarray([getattr(t, attr) for t in tokens], dtype=np.int64)
                  for key, attr in (("input_ids", "ids"), ("attention_mask", "attention_mask"),
                                    ("token_type_ids", "type_ids"))}
        hidden_states, = self.model.run(["last_hidden_state"], inputs)
        vectors = hidden_states[:, 0, :]
        lengths = np.linalg.norm(vectors, axis=1, keepdims=True)
        if vectors.shape != (len(texts), 512) or not np.isfinite(lengths).all() or np.any(lengths == 0):
            raise EmbeddingUnavailable("向量模型输出的维度或数值无效")
        return vectors / lengths


@lru_cache(maxsize=1)
def _encoder(folder: Path) -> LocalEncoder:
    return LocalEncoder(folder)


_load_lock = Lock()


def local_encoder() -> LocalEncoder:
    default = Path(__file__).resolve().parents[4] / "data/models/bge-small-zh-v1.5"
    with _load_lock:
        return _encoder(Path(os.getenv("DOCQA_EMBEDDING_DIR", default)))
