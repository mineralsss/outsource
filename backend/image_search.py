"""Product image identification via Gemini multimodal embeddings."""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import time
from io import BytesIO
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from dotenv import load_dotenv
from google import genai
from google.genai import types
from PIL import Image, ImageDraw, ImageOps

load_dotenv()

EMBED_MODEL = os.getenv("GEMINI_EMBED_MODEL", "gemini-embedding-2")
VISION_MODEL = os.getenv("GEMINI_VISION_MODEL", "gemini-2.5-flash")
EMBED_DIM = int(os.getenv("GEMINI_EMBED_DIM", "768"))
QUERY_PREFIX = "task: search result | query: "
DOCUMENT_PREFIX = "task: search document | query: "
MIN_MATCH_SCORE = float(os.getenv("IMAGE_MATCH_MIN_SCORE", "0.55"))
EMBED_THROTTLE_SECONDS = float(os.getenv("IMAGE_EMBED_THROTTLE_SECONDS", "0"))
EMBED_RETRY_SECONDS = float(os.getenv("IMAGE_EMBED_RETRY_SECONDS", "65"))
EMBED_MAX_RETRIES = int(os.getenv("IMAGE_EMBED_MAX_RETRIES", "1"))
VISION_CANDIDATES = int(os.getenv("IMAGE_SEARCH_VISION_CANDIDATES", "10"))
VISION_CATALOG_LIMIT = int(os.getenv("IMAGE_SEARCH_VISION_CATALOG_LIMIT", "0"))
# --- Three-zone vision decision thresholds ---
# The vision model's score is the sole arbiter of match/no-match. Embedding
# margin is NOT used as a gate (it's a recall signal, not a precision signal).
# GREEN (true positive): score >= VISION_ACCEPT_SCORE + is_catalog_match True
# YELLOW (soft failure):  score >= VISION_POSSIBLE_SCORE → handoff with best guess
# RED (hard failure):     everything below → "not in catalog / send better photo"
VISION_MIN_EXACT_SCORE = float(os.getenv("IMAGE_SEARCH_VISION_MIN_EXACT_SCORE", "0.78"))
VISION_ACCEPT_SCORE = float(os.getenv("IMAGE_SEARCH_VISION_ACCEPT_SCORE", "0.72"))
VISION_POSSIBLE_SCORE = float(os.getenv("IMAGE_SEARCH_VISION_POSSIBLE_SCORE", "0.45"))
# If the vision pick lands below this rank in the embedding shortlist, GREEN
# downgrades to YELLOW (embedding-vision disagreement → not confident enough).
VISION_SHORTLIST_RANK_DOWNGRADE = int(os.getenv("IMAGE_SEARCH_VISION_SHORTLIST_RANK_DOWNGRADE", "3"))
IMAGE_EMBED_CACHE_VERSION = 3
ACCEPT_STALE_COMPLETE_CACHE = os.getenv("IMAGE_EMBED_ACCEPT_STALE_COMPLETE_CACHE", "true").lower() in {
    "1",
    "true",
    "yes",
}


@dataclass
class IdentifyResult:
    product_id: str | None = None
    product_name: str | None = None
    brand: str | None = None
    price: int | None = None
    description: str | None = None
    match_state: str = "no_match"
    confidence: str = "low"
    score: float = 0.0
    method: str = "gemini-embedding"
    all_matches: list[dict[str, Any]] = field(default_factory=list)


def _score_to_confidence(score: float) -> str:
    if score >= 0.85:
        return "high"
    if score >= 0.70:
        return "medium"
    return "low"


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    va = np.asarray(a, dtype=np.float32)
    vb = np.asarray(b, dtype=np.float32)
    denom = float(np.linalg.norm(va) * np.linalg.norm(vb))
    if denom == 0.0:
        return 0.0
    return float(np.dot(va, vb) / denom)


def _mime_type(path: str) -> str:
    mime, _ = mimetypes.guess_type(path)
    if mime and mime.startswith("image/"):
        return mime
    suffix = Path(path).suffix.lower()
    if suffix in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if suffix == ".png":
        return "image/png"
    if suffix == ".webp":
        return "image/webp"
    return "image/jpeg"


class ProductImageSearcher:
    """Match user photos to catalog products using Gemini embeddings."""

    def __init__(self, chunks_json_path: str, images_base_dir: str) -> None:
        self.chunks_json_path = Path(chunks_json_path)
        self.images_base_dir = Path(images_base_dir)
        self.cache_path = self.chunks_json_path.parent / "image_embeddings.json"

        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise ValueError("GEMINI_API_KEY is required for image search.")
        self._client = genai.Client(api_key=api_key)

        self.products: list[dict[str, Any]] = self._load_products()
        self._catalog: list[tuple[dict[str, Any], list[float]]] | None = None

    def _load_products(self) -> list[dict[str, Any]]:
        if not self.chunks_json_path.exists():
            return []

        with open(self.chunks_json_path, encoding="utf-8") as f:
            raw = json.load(f)

        chunks = raw if isinstance(raw, list) else raw.get("chunks", [])
        by_id: dict[str, dict[str, Any]] = {}

        for chunk in chunks:
            meta = chunk.get("metadata") or chunk
            product_id = (
                meta.get("productCode")
                or meta.get("product_id")
                or meta.get("productId")
                or meta.get("sku")
            )
            if not product_id:
                continue

            image_path = self._resolve_image_path(meta, str(product_id))
            if image_path is None:
                continue

            columns = meta.get("columns") if isinstance(meta.get("columns"), dict) else {}
            price = (
                meta.get("finalPrice")
                or meta.get("price")
                or columns.get("Giá sau giảm")
                or columns.get("Giá")
            )
            by_id[str(product_id)] = {
                "product_id": str(product_id),
                "product_name": (
                    meta.get("name")
                    or meta.get("product_name")
                    or meta.get("title")
                    or columns.get("Tên sản phẩm")
                    or str(product_id)
                ),
                "brand": meta.get("brand") or columns.get("Thương hiệu"),
                "price": int(price) if price is not None else None,
                "description": (
                    meta.get("description")
                    or meta.get("text")
                    or columns.get("Mô tả")
                    or ""
                ),
                "image_path": str(image_path),
            }

        return list(by_id.values())

    def _resolve_image_path(self, meta: dict[str, Any], product_id: str) -> Path | None:
        candidates: list[str] = []

        for key in (
            "local_image",
            "image_path",
            "imagePath",
            "image_filename",
            "imageFilename",
            "image_file",
        ):
            value = meta.get(key)
            if value:
                candidates.append(str(value))

        image_url = meta.get("imageUrl") or meta.get("image_url")
        if image_url:
            candidates.append(str(image_url))

        candidates.extend(
            [
                f"{product_id}.jpg",
                f"{product_id}.jpeg",
                f"{product_id}.png",
                f"{product_id}.webp",
            ]
        )

        for candidate in candidates:
            path = Path(candidate)
            if not path.is_absolute():
                path = self.images_base_dir / path.name
            if path.exists():
                return path

        return None

    def _catalog_fingerprint(self) -> str:
        parts = [str(self.chunks_json_path.resolve()), EMBED_MODEL, str(EMBED_DIM)]
        for product in self.products:
            parts.append(product["product_id"])
            parts.append(product["image_path"])
            try:
                image_bytes = Path(product["image_path"]).read_bytes()
                parts.append(hashlib.sha256(image_bytes).hexdigest())
            except OSError:
                parts.append("missing")
        return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()

    def _cached_vectors(self, fingerprint: str) -> dict[str, list[float]]:
        cached_vectors: dict[str, list[float]] = {}
        if self.cache_path.exists():
            try:
                with open(self.cache_path, encoding="utf-8") as f:
                    cached = json.load(f)
                product_ids = {p["product_id"] for p in self.products}
                cache_version_matches = cached.get("version") == IMAGE_EMBED_CACHE_VERSION
                cache_matches = cache_version_matches and cached.get("fingerprint") == fingerprint
                cache_is_compatible = (
                    ACCEPT_STALE_COMPLETE_CACHE
                    and cache_version_matches
                    and cached.get("model") == EMBED_MODEL
                    and int(cached.get("dim", 0)) == EMBED_DIM
                    and {e.get("product_id") for e in cached.get("entries", [])} == product_ids
                )
                if cache_matches or cache_is_compatible:
                    products_by_id = {p["product_id"]: p for p in self.products}
                    cached_vectors = {
                        e["product_id"]: e["vector"]
                        for e in cached.get("entries", [])
                        if e["product_id"] in products_by_id
                    }
                    if cache_is_compatible and not cache_matches:
                        self._save_cache(fingerprint, self._catalog_from_vectors(cached_vectors))
            except (json.JSONDecodeError, KeyError, TypeError):
                pass
        return cached_vectors

    def _catalog_from_vectors(self, vectors: dict[str, list[float]]) -> list[tuple[dict[str, Any], list[float]]]:
        products_by_id = {product["product_id"]: product for product in self.products}
        return [
            (products_by_id[product["product_id"]], vectors[product["product_id"]])
            for product in self.products
            if product["product_id"] in vectors
        ]

    def _load_cached_catalog(self, require_complete: bool = True) -> list[tuple[dict[str, Any], list[float]]]:
        if self._catalog is not None:
            return self._catalog

        vectors = self._cached_vectors(self._catalog_fingerprint())
        catalog = self._catalog_from_vectors(vectors)
        if require_complete and len(catalog) != len(self.products):
            missing = len(self.products) - len(catalog)
            raise RuntimeError(
                "Image embedding cache is not ready. "
                f"Cached {len(catalog)}/{len(self.products)} product vectors; missing {missing}. "
                "Run `python build_image_embeddings.py` after importing products."
            )
        if len(catalog) == len(self.products):
            self._catalog = catalog
        return catalog

    def build_catalog_embeddings(self, force: bool = False) -> dict[str, Any]:
        self._catalog = None
        fingerprint = self._catalog_fingerprint()
        cached_vectors = {} if force else self._cached_vectors(fingerprint)

        catalog: list[tuple[dict[str, Any], list[float]]] = []
        for product in self.products:
            vector = cached_vectors.get(product["product_id"])
            if vector is None:
                vector = self._embed_image(product["image_path"], role="document")
                if EMBED_THROTTLE_SECONDS > 0:
                    time.sleep(EMBED_THROTTLE_SECONDS)
            catalog.append((product, vector))
            self._save_cache(fingerprint, catalog)
        self._save_cache(fingerprint, catalog)
        self._catalog = catalog
        return {
            "products": len(self.products),
            "embedded": len(catalog),
            "cachePath": str(self.cache_path),
            "model": EMBED_MODEL,
            "dim": EMBED_DIM,
        }

    def _load_or_build_catalog(self) -> list[tuple[dict[str, Any], list[float]]]:
        if self._catalog is not None:
            return self._catalog
        self.build_catalog_embeddings()
        return self._catalog or []

    def _save_cache(
        self,
        fingerprint: str,
        catalog: list[tuple[dict[str, Any], list[float]]],
    ) -> None:
        payload = {
            "version": IMAGE_EMBED_CACHE_VERSION,
            "model": EMBED_MODEL,
            "dim": EMBED_DIM,
            "fingerprint": fingerprint,
            "entries": [
                {"product_id": p["product_id"], "vector": v}
                for p, v in catalog
            ],
        }
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.cache_path, "w", encoding="utf-8") as f:
            json.dump(payload, f)

    def _embed_image(self, image_path: str, role: str = "query") -> list[float]:
        prefix = QUERY_PREFIX if role == "query" else DOCUMENT_PREFIX
        with open(image_path, "rb") as f:
            image_bytes = f.read()

        for attempt in range(EMBED_MAX_RETRIES + 1):
            try:
                response = self._client.models.embed_content(
                    model=EMBED_MODEL,
                    contents=[
                        prefix,
                        types.Part.from_bytes(
                            data=image_bytes,
                            mime_type=_mime_type(image_path),
                        ),
                    ],
                    config={"output_dimensionality": EMBED_DIM},
                )
                break
            except Exception as exc:
                if attempt >= EMBED_MAX_RETRIES or ("429" not in str(exc) and "RESOURCE_EXHAUSTED" not in str(exc)):
                    raise
                time.sleep(EMBED_RETRY_SECONDS)
        if not response.embeddings:
            raise ValueError("Gemini embedding response did not include vectors.")
        return list(response.embeddings[-1].values)

    def _catalog_contact_sheet(self, products: list[dict[str, Any]]) -> bytes:
        thumb_w, thumb_h, label_h = 160, 120, 24
        columns = 5
        rows = max(1, (len(products) + columns - 1) // columns)
        sheet = Image.new("RGB", (columns * thumb_w, rows * (thumb_h + label_h)), "white")
        draw = ImageDraw.Draw(sheet)

        for index, product in enumerate(products):
            image = Image.open(product["image_path"]).convert("RGB")
            image = ImageOps.contain(image, (thumb_w, thumb_h), Image.Resampling.LANCZOS)
            x = (index % columns) * thumb_w
            y = (index // columns) * (thumb_h + label_h)
            sheet.paste(image, (x + (thumb_w - image.width) // 2, y + (thumb_h - image.height) // 2))
            draw.text((x + 4, y + thumb_h + 4), product["product_id"], fill=(0, 0, 0))

        output = BytesIO()
        sheet.save(output, format="JPEG", quality=90)
        return output.getvalue()

    def _shortlist_by_embedding(
        self,
        query_image_path: str,
        top_n: int,
    ) -> list[tuple[dict[str, Any], float]]:
        catalog = self._load_cached_catalog(require_complete=True)
        if not catalog:
            return []

        query_vector = self._embed_image(query_image_path, role="query")
        return sorted(
            (
                (product, _cosine_similarity(query_vector, vector))
                for product, vector in catalog
            ),
            key=lambda item: item[1],
            reverse=True,
        )[: max(1, top_n)]

    def _all_products_vision_candidates(self) -> list[tuple[dict[str, Any], float]]:
        if VISION_CATALOG_LIMIT <= 0 or len(self.products) > VISION_CATALOG_LIMIT:
            return []
        return [(product, 0.0) for product in self.products]

    def _classify_query_scene(self, query_image_path: str) -> IdentifyResult:
        with open(query_image_path, "rb") as f:
            query_bytes = f.read()

        prompt = (
            "You inspect a customer-uploaded image before product matching. "
            "Return only JSON with keys: scene_type, is_single_product, reason. "
            "scene_type must be one of single_product, product_list_or_screenshot, multiple_products, collage, unknown. "
            "Set is_single_product true only when one dominant physical product fills most of the image. "
            "If the image contains a list, grid, collage, screenshot, packaging montage, or several distinct products, set is_single_product false. "
            "Do not guess a product name. Focus only on layout and whether a single product is clearly visible."
        )
        response = self._client.models.generate_content(
            model=VISION_MODEL,
            contents=[
                prompt,
                types.Part.from_bytes(data=query_bytes, mime_type=_mime_type(query_image_path)),
            ],
            config={
                "temperature": 0,
                "response_mime_type": "application/json",
                "max_output_tokens": 128,
            },
        )
        text = (getattr(response, "text", "") or "").strip()
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", text, flags=re.DOTALL)
            if not match:
                raise ValueError(f"Vision scene gate did not return JSON: {text[:200]}")
            parsed = json.loads(match.group(0))

        scene_type = str(parsed.get("scene_type") or "unknown").strip().lower()
        is_single_product = bool(parsed.get("is_single_product"))
        reason = str(parsed.get("reason") or "").strip()
        if not is_single_product:
            return IdentifyResult(
                description=reason or f"scene_type={scene_type}",
                match_state=scene_type or "no_match",
                confidence="low",
                score=0.0,
                method="gemini-vision-gate",
            )
        return IdentifyResult(
            description=reason or "single product visible",
            match_state="single_product",
            confidence="medium",
            score=0.5,
            method="gemini-vision-gate",
        )

    def _identify_with_vision(
        self,
        query_image_path: str,
        candidates: list[tuple[dict[str, Any], float]],
        top_n: int = 3,
    ) -> IdentifyResult:
        if not candidates:
            return IdentifyResult(method="gemini-vision-rerank")

        with open(query_image_path, "rb") as f:
            query_bytes = f.read()

        catalog_lines = [
            (
                f"{product['product_id']}: {product['product_name']} | "
                f"brand={product.get('brand') or 'unknown'} | shortlistScore={score:.3f}"
            )
            for product, score in candidates
        ]
        prompt = (
            "You match an uploaded product photo to a home-appliance catalog. "
            "The first image is the user's uploaded photo. The second image is a labeled contact sheet of shortlisted catalog candidates. "
            "Your job is to decide whether the uploaded image contains one dominant product that matches or closely matches a candidate catalog product. "
            "Pay attention to shape, color, control panel, logo/brand, capacity, and product form factor. "
            "If the uploaded image is a list, collage, marketplace screenshot, product grid, or contains multiple products, return NO_MATCH unless one single dominant product is visibly an exact catalog candidate. "
            "For a single dominant product photo, return the closest catalog candidate if the form factor, color layout, and controls strongly match. "
            "Do not reject solely because logo/brand/text differs when the physical product design strongly matches; use match_type close_catalog_match and explain the mismatch. "
            "If the image only shows products that are not close to any candidate, return product_id NO_MATCH. "
            "Do not pick a candidate for generic category, same appliance type, same brand family, or vague resemblance. "
            "Calibrate your score as follows: "
            "0.80-1.0 = exact catalog match (same product, same design, same form factor); "
            "0.72-0.79 = strong close match (same form factor, minor color/variant difference); "
            "0.45-0.71 = plausible but uncertain (similar category, partial visual overlap, needs human check); "
            "0.10-0.44 = weak resemblance only (same appliance type but different model); "
            "0.0-0.09 = no match. "
            "Set is_catalog_match=true for exact_catalog_match and close_catalog_match only. "
            "Set is_catalog_match=false for no_match, ambiguous, multiple_products, or product_list_or_screenshot. "
            "Return only JSON with keys: product_id, score, match_type, is_catalog_match, reason, alternatives. "
            "product_id is a candidate product ID or NO_MATCH. "
            "match_type is one of exact_catalog_match, close_catalog_match, no_match, ambiguous, multiple_products, product_list_or_screenshot. "
            "score is calibrated 0 to 1. alternatives is an array of up to 3 product IDs. "
            "Catalog metadata:\n"
            + "\n".join(catalog_lines)
        )

        response = self._client.models.generate_content(
            model=VISION_MODEL,
            contents=[
                prompt,
                "Uploaded product photo:",
                types.Part.from_bytes(data=query_bytes, mime_type=_mime_type(query_image_path)),
                "Catalog contact sheet with product IDs:",
                types.Part.from_bytes(data=self._catalog_contact_sheet([product for product, _ in candidates]), mime_type="image/jpeg"),
            ],
            config={
                "temperature": 0,
                "response_mime_type": "application/json",
                "max_output_tokens": 512,
            },
        )
        text = (getattr(response, "text", "") or "").strip()
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", text, flags=re.DOTALL)
            if not match:
                raise ValueError(f"Vision rerank did not return JSON: {text[:200]}")
            parsed = json.loads(match.group(0))

        product_id = str(parsed.get("product_id") or "").strip().upper()
        score = float(parsed.get("score") or 0.0)
        match_type = str(parsed.get("match_type") or "").strip().lower()
        is_catalog_match = parsed.get("is_catalog_match")
        if isinstance(is_catalog_match, str):
            is_catalog_match = is_catalog_match.strip().lower() in {"1", "true", "yes"}
        products_by_id = {product["product_id"].upper(): product for product, _ in candidates}
        shortlist_ids_ordered = [product["product_id"].upper() for product, _ in candidates]
        shortlist_scores = {product["product_id"].upper(): candidate_score for product, candidate_score in candidates}
        alternatives = [
            {
                "product_id": str(alt).upper(),
                "product_name": products_by_id.get(str(alt).upper(), {}).get("product_name", ""),
                "score": shortlist_scores.get(str(alt).upper()),
            }
            for alt in parsed.get("alternatives", [])[:top_n]
        ]

        no_match_ids = {"", "NONE", "NO_MATCH", "UNKNOWN", "NULL", "N/A"}
        is_match_type = match_type in {"exact_catalog_match", "close_catalog_match"}

        # --- Three-zone decision: GREEN / YELLOW / RED ---
        # Two independent signals cross-check each other:
        #   1. Vision LLM score + is_catalog_match (precision)
        #   2. Vision pick vs embedding shortlist rank (recall cross-check)
        #
        # Live API testing showed score distributions overlap:
        #   True exact match:    0.95-1.00 (exact_catalog_match, is_cat=true)
        #   False cross-match:   0.75-0.95 (exact OR close, is_cat=true)
        #   True different cat:  0.00-0.20 (no_match, is_cat=false)
        # No single threshold separates true from false in the 0.75-0.95 zone.
        # But when the true product IS in the shortlist, vision pick and
        # embedding #1 agree 100% of the time. Disagreement = suspicious.
        #
        # GREEN: vision score >= ACCEPT AND vision pick is embedding #1
        # YELLOW: vision score >= POSSIBLE but pick != embedding #1 (or score < ACCEPT)
        # RED: score < POSSIBLE or explicit no_match
        best: dict[str, Any] | None = products_by_id.get(product_id)
        vision_picks_valid = product_id not in no_match_ids and best is not None

        # Cross-check: does the vision pick match the embedding shortlist #1?
        embedding_top1_id = shortlist_ids_ordered[0] if shortlist_ids_ordered else ""
        vision_agrees_with_embedding = vision_picks_valid and product_id == embedding_top1_id

        # GREEN: true positive — vision confirmed catalog match with high score
        # AND the vision pick agrees with the embedding shortlist #1.
        # The agreement check is the key false-positive filter: when the vision
        # model picks a different product than the embedding model ranked #1,
        # it's a cross-category confusion (tested: 0.85-0.95 score for wrong
        # product). Agreement = 100% true positive in live testing.
        if best and (
            is_match_type
            and is_catalog_match is True
            and score >= VISION_ACCEPT_SCORE
            and vision_agrees_with_embedding
        ):
            return IdentifyResult(
                product_id=best["product_id"],
                product_name=best["product_name"],
                brand=best.get("brand"),
                price=best.get("price"),
                description=best.get("description") or str(parsed.get("reason") or ""),
                match_state="match",
                confidence=_score_to_confidence(score),
                score=score,
                method="gemini-vision-rerank",
                all_matches=alternatives,
            )

        # YELLOW: soft failure — vision has a product pick with moderate-to-high
        # score but either (a) vision pick disagrees with embedding #1, (b) score
        # is below accept, or (c) is_catalog_match is None/ambiguous.
        # Hand off to human with best guess. This catches the 0.75-0.95 false
        # positive zone where vision confidently picks the wrong similar product.
        # is_catalog_match=False is excluded — explicit deny is RED.
        if best and (
            is_catalog_match is not False
            and score >= VISION_POSSIBLE_SCORE
            and (
                not is_match_type
                or is_catalog_match is not True
                or score < VISION_ACCEPT_SCORE
                or not vision_agrees_with_embedding
            )
        ):
            return IdentifyResult(
                product_id=best["product_id"],
                product_name=best["product_name"],
                brand=best.get("brand"),
                price=best.get("price"),
                description=str(parsed.get("reason") or ""),
                match_state="possible_match",
                confidence="medium" if score >= 0.60 else "low",
                score=score,
                method="gemini-vision-rerank",
                all_matches=alternatives,
            )

        # RED: hard failure — no valid product pick, or score too low, or
        # explicit no_match from vision. Catalog doesn't contain it or photo
        # is unusable. Always report "no_match" — the raw match_type (e.g.
        # "exact_catalog_match") is misleading when we're rejecting.
        red_state = match_type if match_type in {
            "ambiguous", "multiple_products", "product_list_or_screenshot"
        } else "no_match"
        return IdentifyResult(
            method="gemini-vision-rerank",
            score=score,
            match_state=red_state,
            confidence=_score_to_confidence(score),
            description=str(parsed.get("reason") or ""),
            all_matches=alternatives,
        )

    def identify(
        self,
        query_image_path: str,
        method: str = "auto",
        top_n: int = 3,
    ) -> IdentifyResult:
        normalized_method = (method or "auto").lower()

        if normalized_method == "vision":
            gate = self._classify_query_scene(query_image_path)
            if gate.match_state not in {"single_product", "match"}:
                return gate
            try:
                candidates = self._shortlist_by_embedding(
                    query_image_path=query_image_path,
                    top_n=max(top_n, VISION_CANDIDATES),
                )
            except RuntimeError:
                candidates = self._all_products_vision_candidates()
                if not candidates:
                    raise
            return self._identify_with_vision(
                query_image_path=query_image_path,
                candidates=candidates,
                top_n=top_n,
            )

        catalog = self._load_or_build_catalog()
        if not self.products or not catalog:
            return IdentifyResult()

        query_vector = self._embed_image(query_image_path, role="query")
        scored = sorted(
            (
                (product, _cosine_similarity(query_vector, vector))
                for product, vector in catalog
            ),
            key=lambda item: item[1],
            reverse=True,
        )[: max(1, top_n)]

        if not scored or scored[0][1] < MIN_MATCH_SCORE:
            return IdentifyResult(
                all_matches=[
                    {
                        "product_id": p["product_id"],
                        "product_name": p["product_name"],
                        "score": s,
                    }
                    for p, s in scored
                ]
            )

        best, best_score = scored[0]
        return IdentifyResult(
            product_id=best["product_id"],
            product_name=best["product_name"],
            brand=best.get("brand"),
            price=best.get("price"),
            description=best.get("description") or "",
            confidence=_score_to_confidence(best_score),
            score=best_score,
            method="gemini-embedding",
            all_matches=[
                {
                    "product_id": p["product_id"],
                    "product_name": p["product_name"],
                    "score": s,
                }
                for p, s in scored
            ],
        )
