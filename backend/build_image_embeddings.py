from __future__ import annotations

import argparse
from pathlib import Path

from dotenv import load_dotenv

from image_search import ProductImageSearcher


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build or resume Gemini image embeddings for the product catalog."
    )
    parser.add_argument(
        "--chunks",
        default=str(BASE_DIR / "data" / "chunks.json"),
        help="Path to chunks.json generated from the product XLSX.",
    )
    parser.add_argument(
        "--images-dir",
        default=str(BASE_DIR / "data" / "images"),
        help="Directory containing product images.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Ignore existing image_embeddings.json and rebuild all vectors.",
    )
    args = parser.parse_args()

    searcher = ProductImageSearcher(
        chunks_json_path=args.chunks,
        images_base_dir=args.images_dir,
    )
    result = searcher.build_catalog_embeddings(force=args.force)
    print(
        "Built image embedding cache: "
        f"{result['embedded']}/{result['products']} products, "
        f"model={result['model']}, dim={result['dim']}, "
        f"path={result['cachePath']}"
    )


if __name__ == "__main__":
    main()
