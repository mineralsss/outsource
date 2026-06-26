"""
Structure-aware markdown chunking utilities for Firebase storage.

This module is designed for procedural manuals with headings, steps, tables,
and image sections. It outputs chunk dictionaries compatible with
save_chunks_to_firestore(...).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import argparse
import json
import math
import mimetypes
import os
import re
from typing import Iterable

try:
    from firestore_service import upload_file_to_firebase_storage, save_image_to_firestore
except Exception:  # pragma: no cover - Firestore is optional for local chunking
    def upload_file_to_firebase_storage(*args, **kwargs):
        raise RuntimeError("firestore_service is not available")

    def save_image_to_firestore(*args, **kwargs):
        raise RuntimeError("firestore_service is not available")

try:
    from google import genai
    from google.genai import types as genai_types
except Exception:  # pragma: no cover - optional dependency/config for local chunking
    genai = None
    genai_types = None


HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)\s*$")
TABLE_TITLE_RE = re.compile(r"^\*\*Table\s*\((\d+)\s+rows\s+x\s+(\d+)\s+columns\)\*\*\s*$", re.IGNORECASE)
IMAGE_HEADER_RE = re.compile(r"^###\s+Image\s+(\d+)\s*$", re.IGNORECASE)
MD_IMAGE_RE = re.compile(r"(!\[[^\]]*\]\()([^\)]+)(\))")
STEP_RE = re.compile(r"^\s*Bước\s+(\d+)\s*:?", re.IGNORECASE)
TABLE_REF_RE = re.compile(r"bảng\s+sau", re.IGNORECASE)
IMAGE_EMBED_MODEL = os.getenv("GEMINI_EMBED_MODEL", "gemini-embedding-2")
IMAGE_EMBED_DIM = int(os.getenv("GEMINI_EMBED_DIM", "768"))
IMAGE_DOCUMENT_PREFIX = "task: search document | query: "


@dataclass
class Block:
    kind: str
    text: str
    section_path: str = ""
    metadata: dict | None = None


def _clean_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _unique_keep_order(values: Iterable):
    seen = set()
    result = []
    for value in values:
        key = json.dumps(value, ensure_ascii=False, sort_keys=True) if isinstance(value, dict) else value
        if key in seen:
            continue
        seen.add(key)
        result.append(value)
    return result


def _build_chunk_metadata(blocks: list[Block], chunk_text: str) -> dict:
    section_paths = _unique_keep_order([b.section_path for b in blocks if b.section_path])
    block_kinds = _unique_keep_order([b.kind for b in blocks])
    step_numbers = _unique_keep_order([
        (b.metadata or {}).get("step_number")
        for b in blocks
        if (b.metadata or {}).get("step_number") is not None
    ])
    image_indices = _unique_keep_order([
        (b.metadata or {}).get("image_index")
        for b in blocks
        if (b.metadata or {}).get("image_index") is not None
    ])
    table_refs = _unique_keep_order([
        {
            "rows": (b.metadata or {}).get("table_rows"),
            "columns": (b.metadata or {}).get("table_columns"),
            "part_index": (b.metadata or {}).get("table_part_index"),
            "part_total": (b.metadata or {}).get("table_part_total"),
        }
        for b in blocks
        if b.kind == "table"
    ])

    image_table_links = _unique_keep_order([
        {
            "image_index": (b.metadata or {}).get("image_index"),
            "table_rows": (b.metadata or {}).get("related_table_rows"),
            "table_columns": (b.metadata or {}).get("related_table_columns"),
            "confidence": (b.metadata or {}).get("related_table_confidence"),
            "relation_note": (b.metadata or {}).get("relation_note", ""),
        }
        for b in blocks
        if b.kind == "image" and (b.metadata or {}).get("related_table_rows") is not None
    ])

    # Choose a useful primary type for filtering.
    primary_type = "mixed"
    non_heading_types = [k for k in block_kinds if k != "heading"]
    if len(non_heading_types) == 1:
        primary_type = non_heading_types[0]
    elif not non_heading_types and block_kinds:
        primary_type = block_kinds[0]

    return {
        "language": "vi",
        "section_path": section_paths[0] if section_paths else "",
        "section_paths": section_paths,
        "chunk_type": primary_type,
        "block_types": block_kinds,
        "step_numbers": step_numbers,
        "image_indices": image_indices,
        "tables": table_refs,
        "image_table_links": image_table_links,
        "char_count": len(chunk_text),
        "block_count": len(blocks),
    }


def _build_retrieval_text(chunk_text: str, metadata: dict) -> str:
    """Create a retrieval-friendly text variant for embeddings / BM25."""
    parts = []

    section_path = metadata.get("section_path")
    if section_path:
        parts.append(f"Section: {section_path}")

    step_numbers = metadata.get("step_numbers") or []
    if step_numbers:
        parts.append("Steps: " + ", ".join(str(s) for s in step_numbers))

    image_indices = metadata.get("image_indices") or []
    if image_indices:
        parts.append("Images: " + ", ".join(str(i) for i in image_indices))

    tables = metadata.get("tables") or []
    if tables:
        table_bits = []
        for table in tables:
            rows = table.get("rows")
            columns = table.get("columns")
            if rows is not None and columns is not None:
                table_bits.append(f"{rows}x{columns}")
        if table_bits:
            parts.append("Tables: " + ", ".join(table_bits))

    image_table_links = metadata.get("image_table_links") or []
    if image_table_links:
        link_bits = []
        for link in image_table_links:
            image_index = link.get("image_index")
            rows = link.get("table_rows")
            columns = link.get("table_columns")
            note = (link.get("relation_note") or "").strip()
            if image_index is None:
                continue
            base = f"Image {image_index} -> table {rows}x{columns}" if rows and columns else f"Image {image_index} -> related table"
            if note:
                base = f"{base} ({note})"
            link_bits.append(base)
        if link_bits:
            parts.append("ImageTableLinks: " + " | ".join(link_bits))

    parts.append(chunk_text)
    return "\n\n".join(parts)


def _is_remote_path(path: str) -> bool:
    lowered = path.lower()
    return lowered.startswith("http://") or lowered.startswith("https://") or lowered.startswith("gs://")


def _normalize_rel_path(path: str) -> str:
    # Normalize markdown paths so mapping works consistently on Windows/Linux.
    return path.strip().replace("\\", "/")


def _resolve_local_image_path(markdown_dir: Path, image_path: str) -> Path | None:
    normalized = _normalize_rel_path(image_path)
    if _is_remote_path(normalized):
        return None
    candidate = (markdown_dir / normalized).resolve()
    return candidate if candidate.exists() else None


def _embed_image_for_kb(image_path: Path) -> dict:
    """Return a persisted image embedding payload for chunk metadata."""
    if genai is None or genai_types is None:
        return {"error": "google-genai is not available"}
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        return {"error": "GEMINI_API_KEY is not configured"}

    client = genai.Client(api_key=api_key)
    image_bytes = image_path.read_bytes()
    response = client.models.embed_content(
        model=IMAGE_EMBED_MODEL,
        contents=[
            IMAGE_DOCUMENT_PREFIX,
            genai_types.Part.from_bytes(
                data=image_bytes,
                mime_type=mimetypes.guess_type(str(image_path))[0] or "image/jpeg",
            ),
        ],
        config={"output_dimensionality": IMAGE_EMBED_DIM},
    )
    values = response.embeddings[0].values if response.embeddings else []
    return {
        "model": IMAGE_EMBED_MODEL,
        "dim": IMAGE_EMBED_DIM,
        "vector": list(values or []),
    }


def add_image_embeddings_to_chunks(chunks: list[dict], markdown_dir: str | Path) -> list[dict]:
    """Embed every local image referenced by image chunks and store vectors in metadata."""
    base_dir = Path(markdown_dir)
    cache: dict[str, dict] = {}
    for chunk in chunks:
        metadata = chunk.setdefault("metadata", {})
        image_paths = []
        for match in MD_IMAGE_RE.finditer(chunk.get("content", "")):
            image_paths.append(match.group(2).strip())
        if not image_paths:
            continue

        embeddings = []
        for image_path in _unique_keep_order(image_paths):
            local_path = _resolve_local_image_path(base_dir, image_path)
            if local_path is None:
                embeddings.append({"image_path": image_path, "error": "local image file not found or is remote"})
                continue
            key = str(local_path)
            if key not in cache:
                cache[key] = _embed_image_for_kb(local_path)
            embeddings.append({"image_path": image_path, "local_path": key, **cache[key]})
        metadata["image_embeddings"] = embeddings
        metadata["image_embedding_model"] = IMAGE_EMBED_MODEL
        metadata["image_embedding_dim"] = IMAGE_EMBED_DIM
    return chunks


def rewrite_markdown_image_links(
    markdown_text: str,
    image_path_map: dict[str, str] | None = None,
    image_url_prefix: str | None = None,
) -> str:
    """
    Rewrite markdown image paths for Firebase use.

    Priority:
    1) image_path_map exact match on normalized relative path
    2) image_url_prefix + normalized relative path
    3) keep original path
    """
    mapping = { _normalize_rel_path(k): v for k, v in (image_path_map or {}).items() }

    prefix = (image_url_prefix or "").strip()
    if prefix:
        prefix = prefix.rstrip("/")

    def _replace(match: re.Match[str]) -> str:
        left, raw_path, right = match.group(1), match.group(2), match.group(3)
        normalized = _normalize_rel_path(raw_path)

        # Leave already-remote paths untouched.
        if _is_remote_path(normalized):
            return f"{left}{raw_path}{right}"

        if normalized in mapping:
            return f"{left}{mapping[normalized]}{right}"

        if prefix:
            return f"{left}{prefix}/{normalized}{right}"

        return f"{left}{raw_path}{right}"

    return MD_IMAGE_RE.sub(_replace, markdown_text)


def upload_markdown_images(
    markdown_text: str,
    markdown_dir: Path,
    storage_prefix: str,
    source: str,
    fallback_base_url: str | None = None,
    firestore_image_base_url: str | None = None,
) -> dict[str, str]:
    """Upload markdown images and return path->URL mapping.

    Priority:
    1) Firestore image endpoint URL
    2) Firebase Storage URL
    3) Local static fallback URL
    """
    mapping: dict[str, str] = {}
    normalized_prefix = storage_prefix.strip().strip("/")
    fallback_base = (fallback_base_url or "").strip().rstrip("/")
    firestore_base = (firestore_image_base_url or "").strip().rstrip("/")

    image_paths = []
    for match in MD_IMAGE_RE.finditer(markdown_text):
        raw_path = match.group(2).strip()
        if raw_path.lower().startswith(("http://", "https://", "gs://")):
            continue
        normalized_path = _normalize_rel_path(raw_path)
        if normalized_path not in image_paths:
            image_paths.append(normalized_path)

    for rel_path in image_paths:
        local_path = (markdown_dir / rel_path).resolve()
        if not local_path.exists():
            continue

        # Detect content type from extension when possible.
        suffix = local_path.suffix.lower()
        if suffix == ".png":
            content_type = "image/png"
        elif suffix in {".jpg", ".jpeg"}:
            content_type = "image/jpeg"
        elif suffix == ".gif":
            content_type = "image/gif"
        elif suffix == ".webp":
            content_type = "image/webp"
        elif suffix == ".bmp":
            content_type = "image/bmp"
        elif suffix == ".svg":
            content_type = "image/svg+xml"
        elif suffix in {".tif", ".tiff"}:
            content_type = "image/tiff"
        elif suffix == ".emf":
            content_type = "image/x-emf"
        elif suffix == ".wmf":
            content_type = "image/x-wmf"
        else:
            content_type = "application/octet-stream"

        image_bytes = local_path.read_bytes()

        if firestore_base:
            try:
                image_id = save_image_to_firestore(source, rel_path, image_bytes, content_type)
                mapping[rel_path] = f"{firestore_base}/{image_id}"
                continue
            except Exception:
                # Fall through to storage/static fallback.
                pass

        remote_path = f"{normalized_prefix}/{rel_path}" if normalized_prefix else rel_path
        try:
            url = upload_file_to_firebase_storage(local_path, remote_path)
        except Exception:
            if not fallback_base:
                raise
            url = f"{fallback_base}/{_normalize_rel_path(rel_path)}"
        mapping[rel_path] = url

    return mapping


def _split_table_block(table_title: str, table_lines: list[str], max_rows_per_chunk: int) -> list[str]:
    """
    Split one markdown table into smaller markdown table chunks by row groups.
    Preserves header + separator for each chunk.
    """
    if len(table_lines) < 3:
        return ["\n".join([table_title] + table_lines).strip()]

    header = table_lines[0]
    separator = table_lines[1]
    rows = table_lines[2:]

    if len(rows) <= max_rows_per_chunk:
        return ["\n".join([table_title, header, separator] + rows).strip()]

    total_parts = int(math.ceil(len(rows) / max_rows_per_chunk))
    parts = []
    for part_idx in range(total_parts):
        start = part_idx * max_rows_per_chunk
        end = start + max_rows_per_chunk
        row_group = rows[start:end]

        title = f"{table_title} (part {part_idx + 1}/{total_parts})"
        parts.append("\n".join([title, header, separator] + row_group).strip())

    return parts


def _link_images_and_tables(blocks: list[Block]) -> list[Block]:
    """Attach heuristic links between images and the table they visually explain."""
    for idx, block in enumerate(blocks):
        if block.kind != "image":
            continue

        # Find nearest previous paragraph and next table in a small window.
        prev_paragraph = None
        for back in range(idx - 1, -1, -1):
            if blocks[back].kind == "paragraph":
                prev_paragraph = blocks[back]
                break
            if blocks[back].kind in {"heading", "table", "image"}:
                break

        next_table = None
        for fwd in range(idx + 1, min(idx + 5, len(blocks))):
            if blocks[fwd].kind == "table":
                next_table = blocks[fwd]
                break
            if blocks[fwd].kind == "image":
                break

        if not next_table:
            continue

        confidence = "medium"
        relation_note = ""
        if prev_paragraph and TABLE_REF_RE.search(prev_paragraph.text):
            confidence = "high"
            relation_note = "Ảnh minh họa các trường tương ứng với bảng bên dưới"

        image_meta = block.metadata or {}
        table_meta = next_table.metadata or {}

        image_meta["related_table_rows"] = table_meta.get("table_rows")
        image_meta["related_table_columns"] = table_meta.get("table_columns")
        image_meta["related_table_confidence"] = confidence
        image_meta["relation_note"] = relation_note
        block.metadata = image_meta

        related_images = table_meta.get("related_image_indices", [])
        image_index = image_meta.get("image_index")
        if image_index is not None and image_index not in related_images:
            related_images.append(image_index)
        table_meta["related_image_indices"] = related_images
        if relation_note and not table_meta.get("relation_note"):
            table_meta["relation_note"] = relation_note
        next_table.metadata = table_meta

    return blocks


def parse_markdown_blocks(markdown_text: str, max_table_rows_per_chunk: int = 4) -> list[Block]:
    """
    Parse markdown into structure-aware blocks.

    Block types:
    - heading
    - table (split by row groups)
    - image (from '### Image N' to before next separator)
    - paragraph
    """
    lines = markdown_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[Block] = []
    section_stack: list[str] = []

    i = 0
    n = len(lines)

    while i < n:
        raw = lines[i]
        line = raw.strip()

        # Skip empty and horizontal separators.
        if not line or line == "---":
            i += 1
            continue

        # Table block: title + contiguous markdown table lines.
        table_match = TABLE_TITLE_RE.match(line)
        if table_match:
            table_title = line
            table_rows = int(table_match.group(1))
            table_columns = int(table_match.group(2))
            j = i + 1
            table_lines: list[str] = []
            while j < n and lines[j].lstrip().startswith("|"):
                table_lines.append(lines[j].rstrip())
                j += 1

            section_path = " > ".join(section_stack)
            table_parts = _split_table_block(table_title, table_lines, max_rows_per_chunk=max_table_rows_per_chunk)
            total_parts = len(table_parts)
            for part_index, table_part in enumerate(table_parts):
                blocks.append(
                    Block(
                        kind="table",
                        text=table_part,
                        section_path=section_path,
                        metadata={
                            "table_rows": table_rows,
                            "table_columns": table_columns,
                            "table_part_index": part_index,
                            "table_part_total": total_parts,
                        },
                    )
                )

            i = j
            continue

        # Image block: include following lines until separator or next heading/table/image start.
        image_match = IMAGE_HEADER_RE.match(line)
        if image_match:
            image_index = int(image_match.group(1))
            j = i + 1
            image_lines = [lines[i].rstrip()]
            while j < n:
                probe = lines[j].strip()
                if probe == "---":
                    break
                if HEADING_RE.match(probe) or TABLE_TITLE_RE.match(probe) or IMAGE_HEADER_RE.match(probe):
                    break
                image_lines.append(lines[j].rstrip())
                j += 1

            section_path = " > ".join(section_stack)
            image_paths = [m.group(2) for m in MD_IMAGE_RE.finditer("\n".join(image_lines))]
            blocks.append(
                Block(
                    kind="image",
                    text="\n".join(image_lines).strip(),
                    section_path=section_path,
                    metadata={
                        "image_index": image_index,
                        "image_paths": image_paths,
                    },
                )
            )
            i = j
            continue

        # Heading block.
        m = HEADING_RE.match(line)
        if m:
            level = len(m.group(1))
            title = m.group(2).strip()
            if len(section_stack) >= level:
                section_stack = section_stack[: level - 1]
            section_stack.append(title)
            section_path = " > ".join(section_stack)
            blocks.append(
                Block(
                    kind="heading",
                    text=line,
                    section_path=section_path,
                    metadata={"heading_level": level, "heading_text": title},
                )
            )
            i += 1
            continue

        # Paragraph-like block: collect until blank/separator/new structural marker.
        j = i
        para_lines = []
        while j < n:
            probe = lines[j].strip()
            if not probe or probe == "---":
                break
            if HEADING_RE.match(probe) or TABLE_TITLE_RE.match(probe) or IMAGE_HEADER_RE.match(probe):
                break
            para_lines.append(lines[j].rstrip())
            j += 1

        paragraph_text = "\n".join(para_lines).strip()
        if paragraph_text:
            section_path = " > ".join(section_stack)
            step_match = STEP_RE.match(paragraph_text)
            step_number = int(step_match.group(1)) if step_match else None
            blocks.append(
                Block(
                    kind="paragraph",
                    text=paragraph_text,
                    section_path=section_path,
                    metadata={"step_number": step_number} if step_number is not None else {},
                )
            )

        i = j

    return _link_images_and_tables(blocks)


def _split_large_text(text: str, max_chars: int, overlap_chars: int) -> list[str]:
    """Fallback splitter for oversized blocks using paragraph boundaries."""
    text = _clean_text(text)
    if len(text) <= max_chars:
        return [text]

    parts: list[str] = []
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]

    current = ""
    for para in paragraphs:
        candidate = para if not current else current + "\n\n" + para
        if len(candidate) <= max_chars:
            current = candidate
            continue

        if current:
            parts.append(current)
            if overlap_chars > 0:
                tail = current[-overlap_chars:].strip()
                current = (tail + "\n\n" + para).strip() if tail else para
            else:
                current = para
        else:
            # Hard split for a single huge paragraph.
            start = 0
            while start < len(para):
                end = min(start + max_chars, len(para))
                piece = para[start:end].strip()
                if piece:
                    parts.append(piece)
                if end >= len(para):
                    break
                start = end - min(overlap_chars, end)
            current = ""

    if current:
        parts.append(current)

    return parts


def _safe_overlap_tail(text: str, overlap_chars: int) -> str:
    """Return overlap tail only from a paragraph boundary to avoid broken markdown."""
    if overlap_chars <= 0 or not text:
        return ""

    tail = text[-overlap_chars:]

    # Only keep overlap if we can start at a paragraph boundary.
    para_pos = tail.find("\n\n")
    if para_pos == -1 or para_pos + 2 >= len(tail):
        return ""

    return _clean_text(tail[para_pos + 2 :])


def _merge_heading_only_chunks(chunks: list[dict]) -> list[dict]:
    """Merge tiny heading-only chunks into the following chunk for better readability."""
    if not chunks:
        return chunks

    merged: list[dict] = []
    i = 0
    while i < len(chunks):
        current = chunks[i]
        meta = current.get("metadata", {})
        block_types = meta.get("block_types", [])

        is_heading_only = block_types == ["heading"] and meta.get("char_count", 0) <= 220
        if is_heading_only and i + 1 < len(chunks):
            nxt = chunks[i + 1]
            combined_content = _clean_text(current["content"] + "\n\n" + nxt["content"])

            combined_blocks = []
            combined_blocks.extend(current.get("_blocks", []))
            combined_blocks.extend(nxt.get("_blocks", []))

            merged.append({
                "content": combined_content,
                "metadata": _build_chunk_metadata(combined_blocks, combined_content),
                "_blocks": combined_blocks,
            })
            i += 2
            continue

        merged.append(current)
        i += 1

    return merged


def pack_blocks_into_chunks(
    blocks: Iterable[Block],
    max_chars: int = 1800,
    overlap_chars: int = 120,
) -> list[dict]:
    """
    Pack blocks into chunk strings with optional character overlap.
    """
    chunks: list[dict] = []
    current = ""
    current_blocks: list[Block] = []

    def _flush_current():
        nonlocal current, current_blocks
        if not current:
            return
        cleaned = _clean_text(current)
        if cleaned:
            metadata = _build_chunk_metadata(current_blocks, cleaned)
            chunks.append({
                "content": cleaned,
                "retrieval_text": _build_retrieval_text(cleaned, metadata),
                "metadata": metadata,
                "_blocks": list(current_blocks),
            })
        current = ""
        current_blocks = []

    for block in blocks:
        # Start a new chunk at major section boundaries for cleaner grouping.
        if block.kind == "heading":
            heading_level = int((block.metadata or {}).get("heading_level", 0))
            if heading_level <= 2 and current:
                _flush_current()

        block_text = _clean_text(block.text)
        if not block_text:
            continue

        # If this block is too large, split it first.
        oversized_parts = _split_large_text(block_text, max_chars=max_chars, overlap_chars=overlap_chars)
        for part in oversized_parts:
            candidate = part if not current else current + "\n\n" + part
            if len(candidate) <= max_chars:
                current = candidate
                current_blocks.append(block)
                continue

            if current:
                _flush_current()
                if overlap_chars > 0:
                    # Keep chunk content clean for display/answering. We intentionally
                    # avoid injecting overlap text into the next stored chunk.
                    current = part
                    current_blocks = [block]
                else:
                    current = part
                    current_blocks = [block]
            else:
                current = part
                current_blocks = [block]

    _flush_current()
    chunks = _merge_heading_only_chunks(chunks)

    # Remove internal fields before returning.
    for item in chunks:
        item.pop("_blocks", None)

    return chunks


def build_firebase_chunks(
    source: str,
    markdown_text: str,
    department: str = "",
    max_chars: int = 1800,
    overlap_chars: int = 120,
    max_table_rows_per_chunk: int = 4,
    image_path_map: dict[str, str] | None = None,
    image_url_prefix: str | None = None,
) -> list[dict]:
    """
    Convert markdown text into Firebase-ready chunk records.

    Output schema is compatible with save_chunks_to_firestore:
    {
      "content": str,
      "source": str,
      "chunk_index": int,
      "total_chunks": int,
      "department": str,
    }
    """
    rewritten_markdown = rewrite_markdown_image_links(
        markdown_text,
        image_path_map=image_path_map,
        image_url_prefix=image_url_prefix,
    )

    blocks = parse_markdown_blocks(rewritten_markdown, max_table_rows_per_chunk=max_table_rows_per_chunk)
    packed_chunks = pack_blocks_into_chunks(blocks, max_chars=max_chars, overlap_chars=overlap_chars)

    total = len(packed_chunks)
    return [
        {
            "content": item["content"],
            "retrieval_text": item.get("retrieval_text", item["content"]),
            "source": source,
            "chunk_index": idx,
            "total_chunks": total,
            "department": department,
            "metadata": item.get("metadata", {}),
        }
        for idx, item in enumerate(packed_chunks)
    ]


def build_firebase_chunks_from_file(
    markdown_path: str | Path,
    source: str | None = None,
    department: str = "",
    max_chars: int = 1800,
    overlap_chars: int = 120,
    max_table_rows_per_chunk: int = 4,
    image_path_map: dict[str, str] | None = None,
    image_url_prefix: str | None = None,
    upload_images: bool = False,
    storage_prefix: str = "",
    fallback_base_url: str = "http://127.0.0.1:8000/static/extracted_content",
    firestore_image_base_url: str = "http://127.0.0.1:8000/images/firestore",
) -> list[dict]:
    """Load markdown file and return Firebase-ready chunks."""
    path = Path(markdown_path)
    text = path.read_text(encoding="utf-8")
    resolved_source = source or path.name

    if upload_images:
        uploaded_map = upload_markdown_images(
            text,
            path.parent,
            storage_prefix or f"documents/{resolved_source}",
            source=resolved_source,
            fallback_base_url=fallback_base_url,
            firestore_image_base_url=firestore_image_base_url,
        )
        if uploaded_map:
            image_path_map = {**(image_path_map or {}), **uploaded_map}

    chunks = build_firebase_chunks(
        source=resolved_source,
        markdown_text=text,
        department=department,
        max_chars=max_chars,
        overlap_chars=overlap_chars,
        max_table_rows_per_chunk=max_table_rows_per_chunk,
        image_path_map=image_path_map,
        image_url_prefix=image_url_prefix,
    )
    return add_image_embeddings_to_chunks(chunks, path.parent)


def _cli() -> None:
    parser = argparse.ArgumentParser(description="Build Firebase-ready chunks from markdown.")
    parser.add_argument("--input", required=True, help="Path to markdown file")
    parser.add_argument("--source", default=None, help="Source id to store in Firestore")
    parser.add_argument("--department", default="", help="Optional department metadata")
    parser.add_argument("--max-chars", type=int, default=1800, help="Target max characters per chunk")
    parser.add_argument("--overlap-chars", type=int, default=120, help="Character overlap between chunks")
    parser.add_argument(
        "--max-table-rows-per-chunk",
        type=int,
        default=4,
        help="Split large markdown tables by this many data rows",
    )
    parser.add_argument(
        "--image-url-prefix",
        default="",
        help="Prefix to rewrite relative image paths (e.g., Firebase CDN base URL)",
    )
    parser.add_argument(
        "--image-map-json",
        default="",
        help="Path to JSON mapping: {\"images/image_000.png\":\"https://...\"}",
    )
    parser.add_argument(
        "--upload-images",
        action="store_true",
        help="Upload local image files referenced by the markdown to Firebase Storage before chunking",
    )
    parser.add_argument(
        "--storage-prefix",
        default="",
        help="Storage path prefix for uploaded images, e.g. documents/pms_manual",
    )
    parser.add_argument(
        "--fallback-base-url",
        default="http://127.0.0.1:8000/static/extracted_content",
        help="Local static base URL to use when Firebase Storage upload is unavailable",
    )
    parser.add_argument(
        "--firestore-image-base-url",
        default="http://127.0.0.1:8000/images/firestore",
        help="Base URL for images persisted in Firestore",
    )
    parser.add_argument("--preview", type=int, default=2, help="Print first N chunks")
    parser.add_argument(
        "--preview-mode",
        choices=["content", "metadata", "both"],
        default="both",
        help="Preview content, metadata, or both",
    )
    args = parser.parse_args()

    image_path_map: dict[str, str] | None = None
    if args.image_map_json:
        map_path = Path(args.image_map_json)
        image_path_map = json.loads(map_path.read_text(encoding="utf-8"))

    chunks = build_firebase_chunks_from_file(
        markdown_path=args.input,
        source=args.source,
        department=args.department,
        max_chars=args.max_chars,
        overlap_chars=args.overlap_chars,
        max_table_rows_per_chunk=args.max_table_rows_per_chunk,
        image_path_map=image_path_map,
        image_url_prefix=args.image_url_prefix or None,
        upload_images=args.upload_images,
        storage_prefix=args.storage_prefix,
        fallback_base_url=args.fallback_base_url,
        firestore_image_base_url=args.firestore_image_base_url,
    )

    print(f"Built {len(chunks)} chunks for source='{chunks[0]['source'] if chunks else args.source or Path(args.input).name}'.")
    if chunks and args.preview > 0:
        print("\nPreview:")
        for c in chunks[: args.preview]:
            print(f"\n--- chunk {c['chunk_index']}/{c['total_chunks'] - 1} ---")
            if args.preview_mode in ["content", "both"]:
                print("[content]")
                print(c["content"][:600])
            if args.preview_mode in ["metadata", "both"]:
                print("[metadata]")
                print(json.dumps(c.get("metadata", {}), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _cli()
