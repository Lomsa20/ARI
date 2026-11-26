"""The catalog seed for hosting: seed/catalog.db.gz, committed, unpacked by Render's build.

data/ is gitignored (2.7 GB with the page cache, thumbnails and vectors), and the hosted
copy (Render) has an ephemeral disk, so the catalog it serves ships in the repo:

  1. snapshot:  VACUUM INTO a temporary file. The live catalog uses WAL (writes sit in
                catalog.db-wal until a checkpoint); VACUUM INTO reads the database as it
                is now, WAL included, and writes one clean, compact file. The live file
                is only read.
  2. private:   the search history (the user's own conversations) and the LLM cache are
                emptied in the copy: never published, not needed for serving.
  3. compact:   VACUUM again, then gzip -9: 157 MB -> ~37 MB (2026-11-26), well under
                GitHub's 100 MB per file; a plain copy can't get under it.
  4. check:     the copy passes SQLite's quick_check, and the archive must be under
                MAX_MB, or nothing is written.

Render's build unpacks it: gunzip -c seed/catalog.db.gz > data/catalog.db (~1 s).

Pipeline position: catalog -> [seed] -> hosting (Render).
"""

from __future__ import annotations

import gzip
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path

from higgs_agent.config import DB_PATH, ROOT

SEED_PATH = ROOT / "seed" / "catalog.db.gz"
MAX_MB = 90  # the user's limit, under GitHub's 100 MB per file
PRIVATE_TABLES = ("search_history", "llm_cache")  # emptied in the seed, never in data/


@dataclass
class SeedReport:
    """What export_seed wrote."""

    path: Path
    snapshot_mb: float  # the cleaned, vacuumed database
    archive_mb: float  # the gzipped file that is committed
    products: int


def export_seed(
    source: Path = DB_PATH, out: Path = SEED_PATH, max_mb: float = MAX_MB
) -> SeedReport:
    """Write the seed (module docstring). Raises ValueError when the archive would be over
    max_mb (then `out` is left as it was). Side effects: reads `source`, writes `out`."""
    with tempfile.TemporaryDirectory() as tmp:
        snapshot = Path(tmp) / "catalog.db"
        # ----- 1. snapshot (read-only on the live file) -----
        live = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
        try:
            live.execute("VACUUM INTO ?", (str(snapshot),))
        finally:
            live.close()
        # ----- 2-3. private tables emptied, compacted, checked -----
        conn = sqlite3.connect(snapshot)
        try:
            tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            for table in PRIVATE_TABLES:
                if table in tables:
                    conn.execute(f"DELETE FROM {table}")  # a fixed name from PRIVATE_TABLES
            conn.commit()
            conn.execute("VACUUM")
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("the snapshot failed SQLite's quick_check")
            products = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        finally:
            conn.close()
        archive = Path(tmp) / "catalog.db.gz"
        with snapshot.open("rb") as src, gzip.open(archive, "wb", compresslevel=9) as dst:
            shutil.copyfileobj(src, dst)
        # ----- 4. the size limit, then the file in place -----
        archive_mb = archive.stat().st_size / 1e6
        if archive_mb > max_mb:
            raise ValueError(f"the seed would be {archive_mb:.1f} MB, over {max_mb} MB")
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(archive), out)
        return SeedReport(out, snapshot.stat().st_size / 1e6, archive_mb, products)
