"""Add files to the internal knowledge base (same pipeline as POST /documents).
Usage: python -m scripts.ingest_documents path/to/file.pdf [more files] [--type competitor_brief]"""
import argparse
from pathlib import Path

from config import get_settings
from core.errors import AppError
from db.session import get_engine
from services.document_service import DOC_TYPES, DocumentService
from tools.faiss_retriever import FaissRetriever


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("paths", nargs="+", type=Path)
    ap.add_argument("--type", default="other", choices=DOC_TYPES)
    args = ap.parse_args(argv)
    s = get_settings()
    svc = DocumentService(get_engine(), FaissRetriever(s.faiss_index_path), s)
    failed = 0
    for p in args.paths:
        try:
            doc = svc.ingest(p.name, p.read_bytes(), title=p.stem, doc_type=args.type)
            print(f"ok    {p.name}: {doc['num_chunks']} chunks ({doc['document_id']})")
        except (AppError, OSError) as e:
            failed += 1
            print(f"skip  {p.name}: {getattr(e, 'message', e)}")
    return 1 if failed == len(args.paths) else 0


if __name__ == "__main__":
    raise SystemExit(main())
