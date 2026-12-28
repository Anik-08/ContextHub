import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["GROQ_API_KEY"] = "test-dummy-no-network"
os.environ.pop("CHROMA_HOST", None)
_TEST_TEMP = os.environ.get("CH_BM25_TEST_ROOT")
if not _TEST_TEMP:
    _TEST_TEMP = tempfile.mkdtemp(prefix="ch_bm25_env_")
    os.environ["CH_BM25_TEST_ROOT"] = _TEST_TEMP
    os.environ.setdefault("CHROMA_PERSIST_DIR", _TEST_TEMP)
    os.environ.setdefault("DATABASE_URL", f"sqlite:///{Path(_TEST_TEMP) / 'test.db'}")

from app.services.bm25_indexer import get_epoch, invalidate_bm25_cache
from app.services.code_vector_store import add_code_chunks, delete_repo_chunks
from app.services.hybrid_retriever import _get_code_bm25_results, _get_document_bm25_results
from app.services.vector_store import add_chunks, delete_document_chunks

DUMMY_EMBEDDING = [0.01] * 384
DOC_ID = "invalidation_doc"
REPO_ID = "invalidation_repo"


def doc_chunk(index, text):
    return {
        "text": text,
        "page_number": index + 1,
        "source": "test.pdf",
        "document_id": DOC_ID,
        "chunk_index": index,
    }


def code_chunk(index, text):
    return {
        "text": text,
        "file_path": f"src/module_{index}.py",
        "start_line": 1,
        "end_line": 5,
        "language": "python",
        "repo_id": REPO_ID,
        "chunk_index": index,
    }


def child_write(chroma_dir):
    os.environ["CHROMA_PERSIST_DIR"] = chroma_dir
    from app.services.bm25_indexer import invalidate_bm25_cache as invalidate
    from app.services.vector_store import add_chunks as add

    chunk = doc_chunk(99, "crossprocessneedle newly indexed in another worker process")
    add([chunk], [DUMMY_EMBEDDING])
    invalidate(f"doc:{DOC_ID}")
    invalidate("doc:all")


class BM25CacheInvalidationTest(unittest.TestCase):
    def setUp(self):
        self.chroma_dir = tempfile.mkdtemp(prefix="ch_bm25_test_")
        os.environ["CHROMA_PERSIST_DIR"] = self.chroma_dir
        from app.config import settings
        from app.services import bm25_indexer, vector_store

        settings.chroma_persist_dir = self.chroma_dir
        vector_store._client = None
        bm25_indexer._index_cache.clear()
        invalidate_bm25_cache()
        background = [
            {
                "text": f"background filler document number {i} unrelated prose",
                "page_number": i + 1,
                "source": "background.pdf",
                "document_id": f"background_doc_{i}",
                "chunk_index": 0,
            }
            for i in range(4)
        ]
        add_chunks(background, [DUMMY_EMBEDDING] * len(background))
        code_background = [
            {
                "text": f"backgroundcode helper number {i} unrelated function",
                "file_path": f"src/background_{i}.py",
                "start_line": 1,
                "end_line": 5,
                "language": "python",
                "repo_id": REPO_ID,
                "chunk_index": 0,
            }
            for i in range(4)
        ]
        add_code_chunks(code_background, [DUMMY_EMBEDDING] * len(code_background))
        invalidate_bm25_cache("doc:all")
        invalidate_bm25_cache(f"repo:{REPO_ID}")

    def tearDown(self):
        shutil.rmtree(self.chroma_dir, ignore_errors=True)

    def test_document_ingest_update_and_delete(self):
        first = doc_chunk(0, "alphaoriginal unique alphaoriginal text")
        add_chunks([first], [DUMMY_EMBEDDING])
        invalidate_bm25_cache(f"doc:{DOC_ID}")
        invalidate_bm25_cache("doc:all")

        hits = _get_document_bm25_results("alphaoriginal", None, top_k=5)
        self.assertEqual([h["text"] for h in hits], [first["text"]])

        added = doc_chunk(1, "betainserted unique betainserted text")
        add_chunks([added], [DUMMY_EMBEDDING])
        invalidate_bm25_cache(f"doc:{DOC_ID}")
        invalidate_bm25_cache("doc:all")

        hits = _get_document_bm25_results("betainserted", None, top_k=5)
        self.assertEqual([h["text"] for h in hits], [added["text"]])

        delete_document_chunks(DOC_ID)
        invalidate_bm25_cache(f"doc:{DOC_ID}")
        invalidate_bm25_cache("doc:all")

        self.assertEqual(_get_document_bm25_results("alphaoriginal", None, top_k=5), [])
        self.assertEqual(_get_document_bm25_results("betainserted", None, top_k=5), [])

    def test_code_ingest_and_delete(self):
        first = code_chunk(0, "codealpha unique codealpha function")
        add_code_chunks([first], [DUMMY_EMBEDDING])
        invalidate_bm25_cache(f"repo:{REPO_ID}")

        hits = _get_code_bm25_results("codealpha", REPO_ID, None, top_k=5)
        self.assertEqual([h["text"] for h in hits], [first["text"]])

        added = code_chunk(1, "codebeta unique codebeta function")
        add_code_chunks([added], [DUMMY_EMBEDDING])
        invalidate_bm25_cache(f"repo:{REPO_ID}")

        hits = _get_code_bm25_results("codebeta", REPO_ID, None, top_k=5)
        self.assertEqual([h["text"] for h in hits], [added["text"]])

        delete_repo_chunks(REPO_ID)
        invalidate_bm25_cache(f"repo:{REPO_ID}")

        self.assertEqual(_get_code_bm25_results("codealpha", REPO_ID, None, top_k=5), [])
        self.assertEqual(_get_code_bm25_results("codebeta", REPO_ID, None, top_k=5), [])

    def test_cross_process_invalidation(self):
        first = doc_chunk(0, "original unique original text")
        add_chunks([first], [DUMMY_EMBEDDING])
        invalidate_bm25_cache(f"doc:{DOC_ID}")
        invalidate_bm25_cache("doc:all")

        self.assertEqual(_get_document_bm25_results("crossprocessneedle", None, top_k=5), [])

        script = (
            "import importlib.util, sys; "
            "spec = importlib.util.spec_from_file_location('t', sys.argv[1]); "
            "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); "
            "m.child_write(sys.argv[2])"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script, str(Path(__file__).resolve()), self.chroma_dir],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

        hits = _get_document_bm25_results("crossprocessneedle", None, top_k=5)
        self.assertEqual(len(hits), 1)
        self.assertIn("crossprocessneedle", hits[0]["text"])

    def test_epoch_changes_on_invalidation(self):
        before = get_epoch("doc:all")
        add_chunks([doc_chunk(0, "epochcheck text")], [DUMMY_EMBEDDING])
        invalidate_bm25_cache("doc:all")
        self.assertNotEqual(get_epoch("doc:all"), before)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--child-write":
        child_write(os.environ["CHROMA_PERSIST_DIR"])
    else:
        unittest.main()
