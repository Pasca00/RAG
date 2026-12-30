"""reziai-ingest: run the pipeline for one textbook, optionally from/to a given stage.

    python -m reziai_ingest --code harrison --pdf data/pdfs/harrison.pdf --title "..."
    python -m reziai_ingest --code harrison --from-stage chunk   # re-chunk from parsed.json
"""

import argparse
import logging
from pathlib import Path

from sqlalchemy import create_engine

from reziai.inference.embeddings import OpenAIEmbedder
from reziai.settings import load_settings
from reziai_ingest.chunk import chunk_document
from reziai_ingest.load import load_document
from reziai_ingest.models import load_chunked, load_parsed, save_json
from reziai_ingest.parse import parse_pdf

STAGES = ("parse", "chunk", "load")
log = logging.getLogger("reziai_ingest")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="reziai-ingest", description=__doc__.splitlines()[0])
    p.add_argument("--code", required=True, help="stable document code, e.g. 'harrison'")
    p.add_argument("--pdf", type=Path, help="required when the parse stage runs")
    p.add_argument("--title", help="overrides the PDF metadata title")
    p.add_argument("--edition")
    p.add_argument("--artifacts", type=Path, default=Path("data/artifacts"))
    p.add_argument("--from-stage", choices=STAGES, default="parse")
    p.add_argument("--to-stage", choices=STAGES, default="load")
    args = p.parse_args(argv)

    stages = STAGES[STAGES.index(args.from_stage) : STAGES.index(args.to_stage) + 1]
    if not stages:
        p.error("--from-stage comes after --to-stage")
    if "parse" in stages and args.pdf is None:
        p.error("--pdf is required for the parse stage")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    out = args.artifacts / args.code
    out.mkdir(parents=True, exist_ok=True)
    parsed_path, chunks_path = out / "parsed.json", out / "chunks.json"

    if "parse" in stages:
        parsed = parse_pdf(args.pdf, title=args.title)
        save_json(parsed, parsed_path)
        log.info("parsed %d pages, %d outline entries -> %s", parsed.page_count, len(parsed.toc), parsed_path)

    if "chunk" in stages:
        parsed = load_parsed(parsed_path)
        if args.title:
            parsed.title = args.title
        chunked = chunk_document(parsed)
        save_json(chunked, chunks_path)
        log.info("%d sections, %d chunks -> %s", len(chunked.sections), len(chunked.chunks), chunks_path)

    if "load" in stages:
        settings = load_settings()
        stats = load_document(
            create_engine(settings.database_url),
            load_chunked(chunks_path),
            code=args.code,
            edition=args.edition,
            embedder=OpenAIEmbedder(settings.embeddings_base_url, settings.embedding_model),
        )
        log.info("loaded: %s", stats)
