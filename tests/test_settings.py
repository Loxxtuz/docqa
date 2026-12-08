import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import yaml

from docqa.infrastructure.settings import DEFAULT_CONFIG_FILE, get_settings
from docqa.retrieval.embedding import MaaSEncoder, active_model_key
from docqa.retrieval.policy import RecallPolicy, candidate_limit


class SettingsTests(unittest.TestCase):
    def test_yaml_controls_remote_requests_model_identity_and_recall(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "config.yaml"
            config = yaml.safe_load(DEFAULT_CONFIG_FILE.read_text(encoding="utf-8"))
            config["embedding"]["provider"] = "maas"
            config["embedding"]["maas"].update(endpoint="https://example.test/api/embeddings",
                                               model="bge-campus", read_timeout_seconds=8)
            config["retrieval"].update(vector_strategy="auto", min_candidates=9, vector_min_similarity=0.6)
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            with patch.dict(os.environ, {"DOCQA_CONFIG_FILE": str(path), "DOCQA_MAAS_API_KEY": "test-key",
                                        "DOCQA_VECTOR_STRATEGY": "exact"}, clear=True):
                policy = RecallPolicy.from_env()
                self.assertEqual((policy.strategy, policy.similarity), ("exact", 0.6))
                self.assertEqual(candidate_limit(1), 9)
                key = active_model_key()
                self.assertTrue(key.startswith("modelarts-maas:bge-campus:"))
                response = Mock(status_code=200)
                response.json.return_value = {"data": [{"index": 0, "embedding": [1.0] * 1024}]}
                with patch("docqa.retrieval.embedding.maas.requests.post", return_value=response) as post:
                    MaaSEncoder().encode(["测试"])
                self.assertEqual(post.call_args.args, ("https://example.test/api/embeddings",))
                self.assertEqual(post.call_args.kwargs["timeout"], (5, 8))
                self.assertEqual(post.call_args.kwargs["json"]["model"], "bge-campus")
                with patch.dict(os.environ, DOCQA_MAAS_ENDPOINT="https://example.test/other/embeddings"):
                    self.assertNotEqual(active_model_key(), key)

    def test_invalid_yaml_reports_field_without_secret_values(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "config.yaml"
            config = yaml.safe_load(DEFAULT_CONFIG_FILE.read_text(encoding="utf-8"))
            config["embedding"]["maas"]["endpoint"] = "https://user:secret@example.test/api"
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            with patch.dict(os.environ, {"DOCQA_CONFIG_FILE": str(path)}, clear=True):
                with self.assertRaisesRegex(RuntimeError, "embedding.maas.endpoint") as error:
                    get_settings()
                self.assertNotIn("secret", str(error.exception))
