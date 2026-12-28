import logging
import urllib.request
from pathlib import Path

logger = logging.getLogger("contexthub")


BLOB_ACCESS = "public"


def download_blob_to(blob_url: str, local_path: Path) -> None:
    if not blob_url or not blob_url.startswith(("https://", "http://")):
        raise RuntimeError(f"Invalid blob URL: {blob_url!r}")

    target = Path(local_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with urllib.request.urlopen(blob_url, timeout=60) as response, open(target, "wb") as out:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
    except Exception as e:
        raise RuntimeError(f"Failed to download file from Vercel Blob: {e}") from e

    if not target.exists() or target.stat().st_size == 0:
        raise RuntimeError(f"Blob download produced no file for {blob_url}")


def delete_blob(blob_url: str) -> None:
    try:
        from vercel.blob import delete
        delete([blob_url])
        logger.info("Deleted blob %s", blob_url)
    except Exception as e:
        logger.warning("Could not delete blob %s: %s", blob_url, e)
