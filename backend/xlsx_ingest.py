"""
Excel (xlsx) ingestion for image-rich product catalogs.

Reads a .xlsx file with embedded images (anchored to cells), extracts each row
into a structured chunk compatible with the existing chunking.py output schema,
and saves images to a local directory (or Firebase Storage if firestore_service
is available).

Output chunk schema (matches chunking.py):
{
  "content": str,           # markdown-formatted product info
  "retrieval_text": str,    # text-optimized for embeddings/BM25
  "source": str,
  "chunk_index": int,
  "total_chunks": int,
  "department": str,
  "metadata": {
    "language": "vi",
    "chunk_type": "product",
    "product_id": str,
    "product_name": str,
    "image_path": str,      # local path or remote URL
    "image_filename": str,
    "has_image": bool,
    "section_path": str,
    "section_paths": [str],
    "block_types": ["paragraph", "image"],
    "image_indices": [int],
    "char_count": int,
    "block_count": int,
    "row_index": int,       # 0-based row index in xlsx
    "columns": {col_name: value}  # all column values
  }
}

Usage:
  python xlsx_ingest.py --input gia_dung_0031_0060_anh_nhung.xlsx --output-dir ./data
  python xlsx_ingest.py --input ... --preview 3
  python xlsx_ingest.py --input ... --upload-images  # requires firestore_service.py
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import argparse
import base64
import json
import re
import shutil
import zipfile
import xml.etree.ElementTree as ET
from typing import Optional

import openpyxl


# ── Constants ──────────────────────────────────────────────────────────────────

DRAWING_NS = {
    "xdr": "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing",
    "a":   "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r":   "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}

R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


# ── Data classes ───────────────────────────────────────────────────────────────

@dataclass
class ExcelImage:
    """An image anchored to a specific cell in the worksheet."""
    row: int          # 0-based row index (matching openpyxl ws.cell(row, col) convention minus 1)
    col: int          # 0-based col index
    media_path: str   # path inside xlsx zip, e.g. "xl/media/image5.jpeg"
    image_bytes: bytes = b""
    filename: str = ""     # e.g. "GDU0035_image.jpeg"
    saved_path: str = ""   # local path or remote URL after saving


@dataclass
class ProductRow:
    """One product row from the xlsx."""
    row_index: int          # 0-based index in the data (0 = first data row)
    excel_row: int          # 1-based row number in the sheet
    columns: dict = field(default_factory=dict)
    image: Optional[ExcelImage] = None


# ── Image extraction ───────────────────────────────────────────────────────────

def extract_images_from_xlsx(xlsx_path: Path) -> dict[tuple[int, int], ExcelImage]:
    """
    Parse the xlsx drawing XML to map (row, col) -> ExcelImage.

    This avoids the openpyxl bug where im.path always returns the first media
    file. We parse the drawing relationships directly to get the correct
    image file for each anchored cell.
    """
    images_by_cell: dict[tuple[int, int], ExcelImage] = {}

    with zipfile.ZipFile(xlsx_path) as z:
        # Find all drawing files
        drawing_files = [
            n for n in z.namelist()
            if n.startswith("xl/drawings/drawing") and n.endswith(".xml")
        ]

        for drawing_name in drawing_files:
            # Parse the rels file for this drawing
            rels_path = drawing_name.replace(
                "xl/drawings/", "xl/drawings/_rels/"
            ) + ".rels"
            rels_map: dict[str, str] = {}
            if rels_path in z.namelist():
                rtree = ET.fromstring(z.read(rels_path))
                for rel in rtree:
                    rid = rel.attrib["Id"]
                    target = rel.attrib["Target"]
                    # Normalize: "/xl/media/image1.jpeg" -> "xl/media/image1.jpeg"
                    if target.startswith("/"):
                        target = target[1:]
                    rels_map[rid] = target

            # Parse the drawing XML
            dtree = ET.fromstring(z.read(drawing_name))
            for anchor in dtree:
                tag = anchor.tag.split("}")[-1]
                if tag not in ("oneCellAnchor", "twoCellAnchor", "absoluteAnchor"):
                    continue

                frm = anchor.find("xdr:from", DRAWING_NS)
                if frm is None:
                    continue

                col_elem = frm.find("xdr:col", DRAWING_NS)
                row_elem = frm.find("xdr:row", DRAWING_NS)
                if col_elem is None or row_elem is None:
                    continue

                col = int(col_elem.text)
                row = int(row_elem.text)

                pic = anchor.find("xdr:pic", DRAWING_NS)
                if pic is None:
                    continue

                blip_fill = pic.find("xdr:blipFill", DRAWING_NS)
                if blip_fill is None:
                    continue

                blip = blip_fill.find("a:blip", DRAWING_NS)
                if blip is None:
                    continue

                embed = blip.attrib.get(f"{{{R_NS}}}embed")
                if not embed:
                    continue

                media_path = rels_map.get(embed, "")
                if not media_path:
                    continue

                # Read the image bytes
                image_bytes = b""
                if media_path in z.namelist():
                    image_bytes = z.read(media_path)

                img = ExcelImage(
                    row=row,
                    col=col,
                    media_path=media_path,
                    image_bytes=image_bytes,
                )
                images_by_cell[(row, col)] = img

    return images_by_cell


# ── Product parsing ────────────────────────────────────────────────────────────

def parse_xlsx_products(
    xlsx_path: Path,
    image_col: int = 2,  # 0-based column index where images are anchored
) -> tuple[list[ProductRow], list[str]]:
    """
    Parse the xlsx and return a list of ProductRow objects with images attached.

    Args:
        xlsx_path: Path to the .xlsx file
        image_col: 0-based column index where images are anchored (default: 2 = column C)
    """
    # Extract images via drawing XML (reliable, avoids openpyxl path bug)
    images_by_cell = extract_images_from_xlsx(xlsx_path)

    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    ws = wb.active

    # Read header row (row 1)
    headers: list[str] = []
    for c in range(1, ws.max_column + 1):
        val = ws.cell(1, c).value
        headers.append(str(val).strip() if val else f"col_{c}")

    products: list[ProductRow] = []

    for excel_row in range(2, ws.max_row + 1):
        # Skip fully empty rows
        row_has_data = False
        columns: dict = {}
        for c, header in enumerate(headers):
            cell_val = ws.cell(excel_row, c + 1).value
            if cell_val is not None:
                row_has_data = True
            columns[header] = cell_val

        if not row_has_data:
            continue

        # Match image: drawing XML rows are 0-based, openpyxl rows are 1-based
        # excel_row=2 -> drawing row=1, so drawing_row = excel_row - 1
        drawing_row = excel_row - 1
        img = images_by_cell.get((drawing_row, image_col))

        product = ProductRow(
            row_index=excel_row - 2,  # 0-based data index
            excel_row=excel_row,
            columns=columns,
            image=img,
        )
        products.append(product)

    return products, headers


# ── Chunk building ─────────────────────────────────────────────────────────────

def _format_product_content(product: ProductRow, headers: list[str]) -> str:
    """Build markdown-formatted content for a product chunk."""
    lines: list[str] = []
    cols = product.columns

    # Product name as heading
    name = cols.get("Tên sản phẩm") or cols.get("Name") or ""
    product_id = cols.get("Mã sản phẩm") or cols.get("ID") or ""

    if name:
        lines.append(f"### {name}")
    if product_id:
        lines.append(f"**Mã sản phẩm:** {product_id}")

    # Image reference (markdown image syntax)
    if product.image and product.image.saved_path:
        lines.append(f"![{name}]({product.image.saved_path})")

    # All other columns as key-value pairs
    skip_keys = {"Tên sản phẩm", "Name", "Mã sản phẩm", "ID", "Hình ảnh"}
    for header in headers:
        if header in skip_keys:
            continue
        val = cols.get(header)
        if val is not None and str(val).strip():
            lines.append(f"**{header}:** {val}")

    return "\n".join(lines)


def _format_retrieval_text(product: ProductRow, content: str) -> str:
    """Build retrieval-optimized text (no markdown formatting, plain key-values)."""
    cols = product.columns
    parts: list[str] = []

    product_id = cols.get("Mã sản phẩm") or ""
    name = cols.get("Tên sản phẩm") or ""

    if product_id:
        parts.append(f"ID: {product_id}")
    if name:
        parts.append(f"Name: {name}")

    # Brand and category for better search recall
    brand = cols.get("Thương hiệu") or ""
    if brand:
        parts.append(f"Brand: {brand}")

    price = cols.get("Giá") or ""
    if price:
        parts.append(f"Price: {price}")

    description = cols.get("Mô tả") or ""
    if description:
        parts.append(f"Description: {description}")

    # Full content as fallback
    parts.append(content)

    return "\n\n".join(parts)


def _build_product_chunk(
    product: ProductRow,
    headers: list[str],
    chunk_index: int,
    total_chunks: int,
    source: str,
    department: str,
) -> dict:
    """Build a single chunk dict compatible with chunking.py output."""
    content = _format_product_content(product, headers)
    retrieval_text = _format_retrieval_text(product, content)

    has_image = product.image is not None and bool(product.image.saved_path)

    metadata = {
        "language": "vi",
        "chunk_type": "product",
        "product_id": str(product.columns.get("Mã sản phẩm") or ""),
        "product_name": str(product.columns.get("Tên sản phẩm") or ""),
        "image_path": product.image.saved_path if product.image else "",
        "image_filename": product.image.filename if product.image else "",
        "has_image": has_image,
        "section_path": f"GiaDung / {product.columns.get('Mã sản phẩm', '')}".strip(" /"),
        "section_paths": [f"GiaDung / {product.columns.get('Mã sản phẩm', '')}".strip(" /")],
        "block_types": ["paragraph", "image"] if has_image else ["paragraph"],
        "image_indices": [product.row_index] if has_image else [],
        "char_count": len(content),
        "block_count": 2 if has_image else 1,
        "row_index": product.row_index,
        "excel_row": product.excel_row,
        "columns": {
            k: (str(v) if v is not None else "")
            for k, v in product.columns.items()
        },
    }

    return {
        "content": content,
        "retrieval_text": retrieval_text,
        "source": source,
        "chunk_index": chunk_index,
        "total_chunks": total_chunks,
        "department": department,
        "metadata": metadata,
    }


# ── Image saving ───────────────────────────────────────────────────────────────

def save_images_local(
    products: list[ProductRow],
    output_dir: Path,
    source: str,
) -> None:
    """Save product images to a local directory, named by product_id."""
    images_dir = output_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)

    for product in products:
        if not product.image or not product.image.image_bytes:
            continue

        product_id = str(product.columns.get("Mã sản phẩm") or f"row_{product.excel_row}")
        # Determine extension from media path
        ext = Path(product.image.media_path).suffix or ".jpeg"
        filename = f"{product_id}{ext}"
        saved_path = images_dir / filename
        saved_path.write_bytes(product.image.image_bytes)

        product.image.filename = filename
        # Use relative path from output_dir for portability
        product.image.saved_path = str(f"images/{filename}")


def save_images_firebase(
    products: list[ProductRow],
    source: str,
    storage_prefix: str,
    firestore_image_base_url: str,
) -> None:
    """Upload images to Firebase (requires firestore_service.py)."""
    try:
        from firestore_service import save_image_to_firestore
    except ImportError:
        raise ImportError(
            "firestore_service.py not found. Use --output-dir for local storage instead."
        )

    for product in products:
        if not product.image or not product.image.image_bytes:
            continue

        product_id = str(product.columns.get("Mã sản phẩm") or f"row_{product.excel_row}")
        ext = Path(product.image.media_path).suffix or ".jpeg"
        rel_path = f"{product_id}{ext}"
        content_type = f"image/{ext.lstrip('.').replace('jpg', 'jpeg')}"

        image_id = save_image_to_firestore(
            source, rel_path, product.image.image_bytes, content_type
        )
        product.image.filename = rel_path
        product.image.saved_path = f"{firestore_image_base_url.rstrip('/')}/{image_id}"


# ── Main ingest function ───────────────────────────────────────────────────────

def ingest_xlsx(
    xlsx_path: str | Path,
    output_dir: str | Path = "./data",
    source: str | None = None,
    department: str = "",
    image_col: int = 2,
    upload_images: bool = False,
    storage_prefix: str = "",
    firestore_image_base_url: str = "http://127.0.0.1:8000/images/firestore",
    save_chunks_json: bool = True,
) -> list[dict]:
    """
    Ingest an xlsx file with embedded images into chunk records.

    Args:
        xlsx_path: Path to the .xlsx file
        output_dir: Directory to save images and chunks JSON
        source: Source identifier (default: filename)
        department: Department metadata
        image_col: 0-based column index where images are anchored
        upload_images: If True, upload to Firebase instead of local
        storage_prefix: Firebase storage prefix
        firestore_image_base_url: Firestore image URL base
        save_chunks_json: Save chunks.json to output_dir

    Returns:
        List of chunk dicts compatible with chunking.py output
    """
    xlsx_path = Path(xlsx_path)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    resolved_source = source or xlsx_path.stem

    # Parse products with images
    products, headers = parse_xlsx_products(xlsx_path, image_col=image_col)

    # Save images
    if upload_images:
        save_images_firebase(
            products, resolved_source,
            storage_prefix or f"documents/{resolved_source}",
            firestore_image_base_url,
        )
    else:
        save_images_local(products, output_dir, resolved_source)

    # Build chunks
    total = len(products)
    chunks = [
        _build_product_chunk(
            product, headers,
            chunk_index=idx,
            total_chunks=total,
            source=resolved_source,
            department=department,
        )
        for idx, product in enumerate(products)
    ]

    # Save chunks JSON
    if save_chunks_json:
        chunks_path = output_dir / "chunks.json"
        chunks_path.write_text(
            json.dumps(chunks, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    return chunks


# ── CLI ────────────────────────────────────────────────────────────────────────

def _cli() -> None:
    parser = argparse.ArgumentParser(
        description="Ingest xlsx with embedded images into chunks."
    )
    parser.add_argument("--input", required=True, help="Path to .xlsx file")
    parser.add_argument("--output-dir", default="./data", help="Output directory")
    parser.add_argument("--source", default=None, help="Source identifier")
    parser.add_argument("--department", default="", help="Department metadata")
    parser.add_argument(
        "--image-col", type=int, default=2,
        help="0-based column index where images are anchored (default: 2 = column C)",
    )
    parser.add_argument(
        "--upload-images", action="store_true",
        help="Upload images to Firebase (requires firestore_service.py)",
    )
    parser.add_argument("--storage-prefix", default="", help="Firebase storage prefix")
    parser.add_argument(
        "--firestore-image-base-url",
        default="http://127.0.0.1:8000/images/firestore",
    )
    parserimagereview = parser.add_argument("--preview", type=int, default=3)
    parser.add_argument(
        "--preview-mode",
        choices=["content", "metadata", "both"],
        default="both",
    )
    args = parser.parse_args()

    chunks = ingest_xlsx(
        xlsx_path=args.input,
        output_dir=args.output_dir,
        source=args.source,
        department=args.department,
        image_col=args.image_col,
        upload_images=args.upload_images,
        storage_prefix=args.storage_prefix,
        firestore_image_base_url=args.firestore_image_base_url,
    )

    print(f"Built {len(chunks)} chunks from '{args.input}'.")
    print(f"Images saved to: {Path(args.output_dir) / 'images'}")
    print(f"Chunks saved to: {Path(args.output_dir) / 'chunks.json'}")

    if chunks and args.preview > 0:
        print("\nPreview:")
        for c in chunks[: args.preview]:
            print(f"\n--- chunk {c['chunk_index']}/{c['total_chunks'] - 1} ---")
            if args.preview_mode in ["content", "both"]:
                print("[content]")
                print(c["content"][:800])
            if args.preview_mode in ["metadata", "both"]:
                print("[metadata]")
                meta = {k: v for k, v in c["metadata"].items() if k != "columns"}
                print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _cli()
