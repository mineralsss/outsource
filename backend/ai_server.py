from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Any

import requests
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

os.environ.setdefault("PRODUCT_KB_JSON", str(BASE_DIR / "data" / "products_kb.json"))
os.environ.setdefault("PRODUCT_CHUNKS_JSON", str(BASE_DIR / "data" / "chunks.json"))
os.environ.setdefault("PRODUCT_IMAGES_DIR", str(BASE_DIR / "data" / "images"))

import tools as agent_tools
from product_kb import IN_STOCK_STATUS, ProductKB, SearchHit, canonical_category_query, format_vnd, normalize_text

SERVICE_NAME = "ai-sales-chatbot"
SERVICE_VERSION = "1.0.0"
FALLBACK_MODEL_NAME = "langgraph-salesbot"
LOCAL_MODEL_NAME = "local-product-kb-v1"
DEEPSEEK_MODEL_NAME = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
INTENT_LLM_TIMEOUT_SECONDS = float(os.getenv("INTENT_LLM_TIMEOUT_SECONDS", "5"))
MAX_IMAGE_UPLOAD_BYTES = int(os.getenv("MAX_IMAGE_UPLOAD_BYTES", str(8 * 1024 * 1024)))
ALLOWED_IMAGE_CONTENT_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
MIN_PRODUCT_HIT_SCORE = float(os.getenv("MIN_PRODUCT_HIT_SCORE", "4.0"))
INTENT_VALUES = {
    "PRODUCT_SEARCH",
    "GENERAL_CHAT",
    "CUSTOMER_PHONE",
    "ORDER_INTENT",
    "COMPLAINT",
    "OUT_OF_KB",
    "ASK_HUMAN",
    "PRICE_NEGOTIATION",
}

PHONE_RE = re.compile(r"(?<!\d)(?:\+?84|0)(?:[\s.\-]?\d){8,10}(?!\d)")
PRODUCT_CODE_RE = re.compile(r"\bGDU\d{3,6}\b", re.IGNORECASE)
IMAGE_CODE_RE = re.compile(r"Mã sản phẩm:\s*([A-Za-z0-9_-]+)", re.IGNORECASE)
IMAGE_SUGGESTED_CODE_RE = re.compile(r"Mã gợi ý:\s*([A-Za-z0-9_-]+)", re.IGNORECASE)
IMAGE_STATE_RE = re.compile(r"Trạng thái:\s*([A-Za-z0-9_-]+)", re.IGNORECASE)
IMAGE_CONFIDENCE_RE = re.compile(r"Độ tin cậy:\s*(high|medium|low)", re.IGNORECASE)
IMAGE_SCORE_RE = re.compile(r"score:\s*(\d+(?:\.\d+)?)%", re.IGNORECASE)
ORDER_CONFIRM_PHRASES = (
    "chot",
    "chot don",
    "dat don",
    "dat hang",
    "giao hang",
    "lay cai nay",
    "lay con nay",
    "lay mau nay",
    "mua cai nay",
    "mua con nay",
    "mua mau nay",
    "ok chot",
    "ok lay",
    "order it",
    "place order",
    "ship cho",
    "take it",
)
ASK_HUMAN_PHRASES = (
    "call me",
    "gap nguoi",
    "gap nhan vien",
    "gap tu van vien",
    "hotline",
    "human",
    "nhan vien",
    "nguoi that",
    "staff",
    "tu van vien",
)
PRICE_NEGOTIATION_PHRASES = (
    "best price",
    "bot",
    "deal",
    "discount",
    "fix gia",
    "giam gia",
    "giam them",
    "mac ca",
    "re hon",
    "uu dai them",
)
COMPLAINT_PHRASES = (
    "bao hanh loi",
    "complaint",
    "doi tra",
    "hang hong",
    "hong",
    "khieu nai",
    "loi",
    "refund",
    "tra hang",
)
GENERAL_CHAT_PHRASES = (
    "cam on",
    "hello",
    "hi",
    "ok",
    "thanks",
    "thank you",
    "xin chao",
)


class ProductPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    productCode: str
    name: str
    imageUrl: str | None = None
    quantity: int = 0
    status: str = ""
    description: str = ""
    price: int = 0
    discountPercent: float = 0
    finalPrice: int | None = None
    brand: str = ""
    warranty: str = ""
    dimensions: str = ""
    color: str = ""
    source: str = ""
    productUrl: str | None = None


class SyncRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    source: str = "product_crm"
    syncMode: str = "full"
    products: list[ProductPayload] = Field(default_factory=list)


class CustomerPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = ""
    name: str = ""


class MessagePayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = ""
    text: str = ""
    type: str = "text"
    timestamp: str = ""


class HistoryItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    role: str
    content: str


class BusinessRules(BaseModel):
    model_config = ConfigDict(extra="ignore")

    allowCreateOrder: bool = False
    allowDiscountPromise: bool = False
    handoffWhenPhoneDetected: bool = True
    handoffWhenLowConfidence: bool = True
    minConfidence: float = 0.65


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    conversationId: str = ""
    customer: CustomerPayload = Field(default_factory=CustomerPayload)
    channel: str = "website"
    message: MessagePayload = Field(default_factory=MessagePayload)
    conversationHistory: list[HistoryItem] = Field(default_factory=list)
    businessRules: BusinessRules = Field(default_factory=BusinessRules)


@dataclass
class IntentClassification:
    intent: str
    confidence: float
    reason: str = ""
    model: str = LOCAL_MODEL_NAME
    error: str | None = None


_agent_graph: Any | None = None
_agent_graph_error: str | None = None


def _backend_path_from_env(name: str, default: Path) -> Path:
    raw = os.getenv(name)
    path = Path(raw) if raw else default
    return path if path.is_absolute() else BASE_DIR / path


def _success(data: dict) -> dict:
    return {"success": True, "data": data}


def _error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"success": False, "error": {"code": code, "message": message}},
    )


async def require_auth(authorization: str | None = Header(default=None)) -> None:
    expected_key = os.getenv("AI_API_KEY")
    if not expected_key:
        return
    expected_header = f"Bearer {expected_key}"
    if authorization != expected_header:
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHORIZED", "message": "Missing or invalid Authorization bearer token."},
        )


def _has_real_deepseek_key() -> bool:
    key = (os.getenv("DEEPSEEK_API_KEY") or "").strip()
    if not key:
        return False
    lowered = key.lower()
    return not (
        lowered.startswith("your-")
        or "your-" in lowered
        or "replace-with" in lowered
        or key == "your-d...here"
    )


def _get_agent_graph() -> Any | None:
    global _agent_graph, _agent_graph_error
    if _agent_graph is not None:
        return _agent_graph
    if _agent_graph_error is not None:
        return None
    try:
        from agent import graph
    except Exception as exc:
        _agent_graph_error = f"{type(exc).__name__}: {exc}"
        return None
    _agent_graph = graph
    return _agent_graph


def _history_messages(request: ChatRequest) -> list[tuple[str, str]]:
    messages: list[tuple[str, str]] = []
    for item in request.conversationHistory[-8:]:
        content = item.content.strip()
        if not content:
            continue
        role = "human" if item.role == "customer" else "ai"
        messages.append((role, content))
    text = request.message.text.strip()
    if text:
        messages.append(("human", text))
    return messages


def _json_object_from_text(text: str) -> dict:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            raise
        parsed = json.loads(match.group(0))
    if not isinstance(parsed, dict):
        raise ValueError("classifier response is not a JSON object")
    return parsed


def _history_for_intent(request: ChatRequest) -> list[dict[str, str]]:
    history: list[dict[str, str]] = []
    for item in request.conversationHistory[-6:]:
        content = item.content.strip()
        if not content:
            continue
        role = "assistant" if item.role == "assistant" else "customer"
        history.append({"role": role, "content": content[:600]})
    return history


def _retrieval_for_intent(hits: list[SearchHit]) -> list[dict[str, Any]]:
    products: list[dict[str, Any]] = []
    for hit in hits[:4]:
        product = hit.product
        products.append(
            {
                "productCode": product.productCode,
                "name": product.name,
                "brand": product.brand,
                "status": product.status,
                "score": round(hit.score, 3),
            }
        )
    return products


def _classify_intent_with_llm(request: ChatRequest, hits: list[SearchHit]) -> IntentClassification:
    if not _has_real_deepseek_key():
        if hits:
            return IntentClassification(
                intent="PRODUCT_SEARCH",
                confidence=0.72,
                reason="LLM classifier unavailable; using retrieved product match only.",
                error="DEEPSEEK_API_KEY is not configured",
            )
        return IntentClassification(
            intent="GENERAL_CHAT",
            confidence=0.5,
            reason="LLM classifier unavailable and no product was retrieved.",
            error="DEEPSEEK_API_KEY is not configured",
        )

    system_prompt = (
        "You classify one customer message for a home-appliance sales chatbot. "
        "Return only compact JSON with keys intent, confidence, reason. "
        f"Allowed intents: {', '.join(sorted(INTENT_VALUES))}. "
        "Use PRODUCT_SEARCH when the customer asks about products, recommendations, specs, price, warranty, stock, or availability. "
        "Use ORDER_INTENT when the customer wants to buy, place, confirm, ship, or close an order. "
        "Use PRICE_NEGOTIATION when the customer asks for a special price, extra discount, bargaining, or price matching. "
        "Use COMPLAINT for complaints, returns, defects, bad experiences, refunds, or dissatisfaction. "
        "Use ASK_HUMAN when the customer asks for a real person, staff, consultant, phone callback, or hotline. "
        "Use OUT_OF_KB when the message asks for product/shop information but the supplied matchingProducts list is empty or clearly irrelevant. "
        "Use GENERAL_CHAT only for greetings, thanks, small talk, or non-product chat that needs no handoff. "
        "CUSTOMER_PHONE is allowed only when the message includes a phone number. "
        "Do not answer the customer."
    )
    user_payload = {
        "message": request.message.text.strip(),
        "recentHistory": _history_for_intent(request),
        "businessRules": request.businessRules.model_dump(),
        "matchingProducts": _retrieval_for_intent(hits),
    }
    payload = {
        "model": DEEPSEEK_MODEL_NAME,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ],
        "temperature": 0,
        "max_tokens": 180,
    }
    headers = {
        "Authorization": f"Bearer {os.getenv('DEEPSEEK_API_KEY')}",
        "Content-Type": "application/json",
    }

    try:
        response = requests.post(
            f"{DEEPSEEK_BASE_URL.rstrip('/')}/chat/completions",
            json=payload,
            headers=headers,
            timeout=INTENT_LLM_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"].strip()
        parsed = _json_object_from_text(content)
        intent = str(parsed.get("intent", "")).strip().upper()
        confidence = max(0.0, min(1.0, float(parsed.get("confidence", 0.0))))
        reason = str(parsed.get("reason") or "").strip()
    except Exception as exc:
        if hits:
            return IntentClassification(
                intent="PRODUCT_SEARCH",
                confidence=0.7,
                reason="LLM classifier failed; using retrieved product match only.",
                error=f"{type(exc).__name__}: {exc}",
            )
        return IntentClassification(
            intent="GENERAL_CHAT",
            confidence=0.5,
            reason="LLM classifier failed and no product was retrieved.",
            error=f"{type(exc).__name__}: {exc}",
        )

    if intent not in INTENT_VALUES:
        return IntentClassification(
            intent="PRODUCT_SEARCH" if hits else "GENERAL_CHAT",
            confidence=0.5,
            reason=f"LLM returned invalid intent: {intent}",
            model=DEEPSEEK_MODEL_NAME,
            error=f"invalid intent: {intent}",
        )
    return IntentClassification(intent=intent, confidence=confidence, reason=reason, model=DEEPSEEK_MODEL_NAME)


def _contains_normalized_phrase(text: str, phrase: str) -> bool:
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", text))


def _classify_rule_first_intent(text: str) -> IntentClassification | None:
    normalized = normalize_text(text)
    if not normalized:
        return None
    if any(_contains_normalized_phrase(normalized, phrase) for phrase in ORDER_CONFIRM_PHRASES):
        return IntentClassification(
            intent="ORDER_INTENT",
            confidence=0.98,
            reason="Order confirmation phrase detected before LLM intent routing.",
        )
    if any(_contains_normalized_phrase(normalized, phrase) for phrase in ASK_HUMAN_PHRASES):
        return IntentClassification(
            intent="ASK_HUMAN",
            confidence=0.96,
            reason="Human handoff phrase detected before LLM intent routing.",
        )
    if any(_contains_normalized_phrase(normalized, phrase) for phrase in PRICE_NEGOTIATION_PHRASES):
        return IntentClassification(
            intent="PRICE_NEGOTIATION",
            confidence=0.94,
            reason="Price negotiation phrase detected before LLM intent routing.",
        )
    if any(_contains_normalized_phrase(normalized, phrase) for phrase in COMPLAINT_PHRASES):
        return IntentClassification(
            intent="COMPLAINT",
            confidence=0.94,
            reason="Complaint phrase detected before LLM intent routing.",
        )
    if PRODUCT_CODE_RE.search(text) or canonical_category_query(text):
        return IntentClassification(
            intent="PRODUCT_SEARCH",
            confidence=0.92,
            reason="Product category/code phrase detected before LLM intent routing.",
        )
    if any(_contains_normalized_phrase(normalized, phrase) for phrase in GENERAL_CHAT_PHRASES):
        return IntentClassification(
            intent="GENERAL_CHAT",
            confidence=0.72,
            reason="General chat phrase detected before LLM intent routing.",
        )
    return None


def _intent_debug(classification: IntentClassification) -> dict[str, Any]:
    debug: dict[str, Any] = {
        "intent": classification.intent,
        "intentConfidence": classification.confidence,
        "intentModel": classification.model,
    }
    if classification.reason:
        debug["intentReason"] = classification.reason
    if classification.error:
        debug["intentError"] = classification.error
    return debug


def _meaningful_hits(query: str, hits: list[SearchHit]) -> list[SearchHit]:
    if PRODUCT_CODE_RE.search(query):
        return hits
    return [hit for hit in hits if hit.score >= MIN_PRODUCT_HIT_SCORE]


def _handoff_message(reason: str) -> tuple[str, list[str]]:
    if reason == "CUSTOMER_PHONE":
        return "Dạ em đã ghi nhận số điện thoại của mình và chuyển tư vấn viên hỗ trợ chốt đơn ạ.", ["Cần chốt đơn"]
    if reason == "ORDER_INTENT":
        return "Dạ em đã ghi nhận nhu cầu đặt hàng và chuyển tư vấn viên hỗ trợ chốt đơn cho mình ạ.", ["Cần chốt đơn"]
    if reason == "COMPLAINT":
        return "Dạ em xin lỗi vì trải nghiệm chưa tốt. Em sẽ chuyển tư vấn viên kiểm tra và hỗ trợ mình ngay ạ.", ["Khiếu nại"]
    if reason == "ASK_HUMAN":
        return "Dạ em sẽ chuyển tư vấn viên hỗ trợ trực tiếp cho mình ạ.", ["Yêu cầu gặp NV"]
    if reason == "PRICE_NEGOTIATION":
        return "Dạ giá em tư vấn theo giá đang có trong hệ thống. Phần ưu đãi thêm em chuyển tư vấn viên kiểm tra giúp mình ạ.", ["Thương lượng giá"]
    return "Dạ hiện em chưa tìm thấy sản phẩm phù hợp trong dữ liệu của shop. Em sẽ chuyển tư vấn viên kiểm tra thêm giúp mình ạ.", ["Ngoài dữ liệu"]


def _handoff_data(
    reason: str,
    request: ChatRequest,
    hits: list[SearchHit],
    classification: IntentClassification,
    started: float,
    model: str = LOCAL_MODEL_NAME,
) -> dict:
    reply, tags = _handoff_message(reason)
    debug = _intent_debug(classification)
    debug["classifiedIntent"] = classification.intent
    debug.update(
        {
            "intent": reason,
            "retrievalQuery": request.message.text.strip(),
            "model": model,
            "latencyMs": int((perf_counter() - started) * 1000),
            "phoneDetected": reason == "CUSTOMER_PHONE",
        }
    )
    return {
        "reply": reply,
        "confidence": max(classification.confidence, 0.66),
        "handoff": True,
        "handoffReason": reason,
        "tags": tags,
        "retrievedProducts": [hit.product.to_retrieved_product() for hit in hits[:3]],
        "debug": debug,
    }


def _format_product_line(hit: SearchHit) -> str:
    product = hit.product
    price = format_vnd(product.finalPrice or product.price)
    stock = "còn hàng" if product.status == IN_STOCK_STATUS else f"trạng thái {product.status or 'chưa rõ'}"
    brand = f", thương hiệu {product.brand}" if product.brand else ""
    return f"{product.name} ({price}, {stock}{brand})"


def _reply_for_hits(hits: list[SearchHit]) -> str:
    if not hits:
        return "Dạ hiện em chưa tìm thấy sản phẩm phù hợp trong dữ liệu của shop. Em sẽ chuyển tư vấn viên kiểm tra thêm giúp mình ạ."

    if len(hits) == 1:
        product = hits[0].product
        price = format_vnd(product.finalPrice or product.price)
        availability = "còn hàng" if product.status == IN_STOCK_STATUS else f"đang có trạng thái {product.status or 'chưa rõ'}"
        warranty = f" Bảo hành: {product.warranty}." if product.warranty else ""
        return (
            f"Dạ shop có {product.name}. Giá hiện tại {price}, sản phẩm {availability}."
            f"{warranty} Mình muốn em tư vấn thêm về dung tích, công suất hay chính sách bảo hành ạ?"
        )

    lines = ["Dạ em tìm thấy một số sản phẩm phù hợp:"]
    for index, hit in enumerate(hits[:3], 1):
        lines.append(f"{index}. {_format_product_line(hit)}")
    lines.append("Mình muốn ưu tiên giá tốt, thương hiệu hay dung tích/công suất ạ?")
    return "\n".join(lines)


def _general_reply() -> str:
    return "Dạ em có thể hỗ trợ mình tìm sản phẩm gia dụng, xem giá, tồn kho và thông tin bảo hành. Mình đang cần sản phẩm nào ạ?"


def _invoke_agent_reply(request: ChatRequest) -> tuple[str | None, str | None]:
    if os.getenv("AI_DISABLE_AGENT", "").lower() in {"1", "true", "yes"}:
        return None, "agent disabled by AI_DISABLE_AGENT"
    if not _has_real_deepseek_key():
        return None, "DEEPSEEK_API_KEY is not configured"

    graph = _get_agent_graph()
    if graph is None:
        return None, _agent_graph_error or "agent graph unavailable"

    try:
        result = graph.invoke({"messages": _history_messages(request)})
        final = result["messages"][-1]
        reply = str(getattr(final, "content", final) or "").strip()
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"

    return reply or None, None


def _with_low_confidence_handoff(data: dict, request: ChatRequest) -> dict:
    rules = request.businessRules
    if (
        not data.get("handoff")
        and rules.handoffWhenLowConfidence
        and float(data.get("confidence", 0.0)) < rules.minConfidence
    ):
        data["handoff"] = True
        data["handoffReason"] = "LOW_CONFIDENCE"
        data["tags"] = ["Cần kiểm tra"]
        data["reply"] = "Dạ em chưa đủ tự tin để tư vấn chính xác. Em sẽ chuyển tư vấn viên kiểm tra thêm giúp mình ạ."
        debug = data.setdefault("debug", {})
        debug["lowConfidenceThreshold"] = rules.minConfidence
    return data


def _chat_data(request: ChatRequest, kb: ProductKB) -> dict:
    started = perf_counter()
    text = request.message.text.strip()
    raw_hits = kb.search(text, limit=4) if text else []
    hits = _meaningful_hits(text, raw_hits)

    if not text:
        data = {
            "reply": "Dạ mình gửi tin nhắn hoặc hình ảnh sản phẩm để em hỗ trợ nhé.",
            "confidence": 0.7,
            "handoff": False,
            "handoffReason": None,
            "tags": [],
            "retrievedProducts": [],
            "debug": {
                "intent": "EMPTY_MESSAGE",
                "model": LOCAL_MODEL_NAME,
                "latencyMs": int((perf_counter() - started) * 1000),
            },
        }
        return _with_low_confidence_handoff(data, request)

    if request.businessRules.handoffWhenPhoneDetected and PHONE_RE.search(text):
        classification = IntentClassification(
            intent="CUSTOMER_PHONE",
            confidence=0.98,
            reason="Phone number entity detected before LLM intent routing.",
        )
        return _handoff_data("CUSTOMER_PHONE", request, hits, classification, started)

    classification = _classify_rule_first_intent(text) or _classify_intent_with_llm(request, hits)
    final_intent = classification.intent

    if final_intent == "CUSTOMER_PHONE" and request.businessRules.handoffWhenPhoneDetected:
        return _handoff_data("CUSTOMER_PHONE", request, hits, classification, started)
    if final_intent in {"COMPLAINT", "ASK_HUMAN"}:
        return _handoff_data(final_intent, request, hits, classification, started)
    if final_intent == "ORDER_INTENT":
        return _handoff_data("ORDER_INTENT", request, hits, classification, started)
    if final_intent == "PRICE_NEGOTIATION":
        return _handoff_data("PRICE_NEGOTIATION", request, hits, classification, started)
    if final_intent == "OUT_OF_KB" or (final_intent == "PRODUCT_SEARCH" and not hits):
        return _handoff_data("OUT_OF_KB", request, [], classification, started)

    product_question = final_intent == "PRODUCT_SEARCH" or bool(hits)
    fallback_reply = _reply_for_hits(hits) if product_question else _general_reply()
    agent_reply, agent_error = _invoke_agent_reply(request)
    reply = agent_reply or fallback_reply
    confidence = max(kb.confidence_for_hits(hits), classification.confidence) if hits else classification.confidence

    debug = _intent_debug(classification)
    debug.update(
        {
            "intent": "PRODUCT_SEARCH" if product_question else "GENERAL_CHAT",
            "retrievalQuery": text,
            "model": FALLBACK_MODEL_NAME if agent_reply else LOCAL_MODEL_NAME,
            "latencyMs": int((perf_counter() - started) * 1000),
        }
    )
    data = {
        "reply": reply,
        "confidence": confidence,
        "handoff": False,
        "handoffReason": None,
        "tags": [],
        "retrievedProducts": [hit.product.to_retrieved_product() for hit in hits[:3]],
        "debug": debug,
    }
    if agent_error:
        data["debug"]["agentFallbackReason"] = agent_error

    return _with_low_confidence_handoff(data, request)


def _parse_json_form_value(value: str, fallback: dict | list) -> dict | list:
    if not value:
        return fallback
    try:
        parsed = json.loads(value)
    except Exception:
        return fallback
    return parsed if isinstance(parsed, type(fallback)) else fallback


def _chat_request_from_form(
    conversation_id: str,
    customer_json: str,
    channel: str,
    text: str,
    conversation_history_json: str,
    business_rules_json: str,
) -> ChatRequest:
    customer = _parse_json_form_value(customer_json, {})
    history = _parse_json_form_value(conversation_history_json, [])
    business_rules = _parse_json_form_value(business_rules_json, {})
    return ChatRequest(
        conversationId=conversation_id,
        customer=CustomerPayload(**customer),
        channel=channel or "website",
        message=MessagePayload(id="image-message", text=text or "", type="image"),
        conversationHistory=[HistoryItem(**item) for item in history if isinstance(item, dict)],
        businessRules=BusinessRules(**business_rules),
    )


async def _save_upload_to_temp(upload: UploadFile) -> Path:
    content_type = (upload.content_type or "").lower()
    if content_type not in ALLOWED_IMAGE_CONTENT_TYPES:
        raise HTTPException(
            status_code=400,
            detail={"code": "UNSUPPORTED_IMAGE_TYPE", "message": "Only JPG, PNG, WEBP, and GIF images are supported."},
        )
    data = await upload.read()
    if not data:
        raise HTTPException(status_code=400, detail={"code": "EMPTY_IMAGE", "message": "Uploaded image is empty."})
    if len(data) > MAX_IMAGE_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail={"code": "IMAGE_TOO_LARGE", "message": "Uploaded image is too large."})

    suffix = Path(upload.filename or "").suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
        suffix = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}.get(content_type, ".jpg")
    with tempfile.NamedTemporaryFile(prefix="chat_upload_", suffix=suffix, delete=False) as temp_file:
        temp_file.write(data)
        return Path(temp_file.name)


def _image_confidence(tool_text: str) -> tuple[float, str | None]:
    match = IMAGE_CONFIDENCE_RE.search(tool_text)
    label = match.group(1).lower() if match else None
    if label == "high":
        return 0.9, label
    if label == "medium":
        return 0.76, label
    if label == "low":
        return 0.62, label
    return 0.66, label


def _image_score(tool_text: str) -> float | None:
    match = IMAGE_SCORE_RE.search(tool_text)
    if not match:
        return None
    return max(0.0, min(1.0, float(match.group(1)) / 100.0))


def _has_real_gemini_key() -> bool:
    key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not key:
        return False
    lowered = key.lower()
    return not (
        lowered.startswith("your-")
        or "your-" in lowered
        or "replace-with" in lowered
    )


def _image_tool_error(tool_text: str) -> str | None:
    if tool_text.startswith("Lỗi"):
        return tool_text
    return None


def _image_state(tool_text: str) -> str | None:
    match = IMAGE_STATE_RE.search(tool_text)
    return match.group(1).strip().lower() if match else None


def _image_product_code(tool_text: str) -> str | None:
    match = IMAGE_CODE_RE.search(tool_text)
    if match:
        return match.group(1).upper()
    return None


def _image_suggested_code(tool_text: str) -> str | None:
    match = IMAGE_SUGGESTED_CODE_RE.search(tool_text)
    return match.group(1).upper() if match else None


def _hits_for_image_result(request: ChatRequest, kb: ProductKB, product_code: str | None) -> list[SearchHit]:
    if product_code:
        hits = kb.search(product_code, limit=3)
        if hits:
            return hits
    query = request.message.text.strip()
    return kb.search(query, limit=3) if query else []


def _image_reply(
    tool_text: str,
    hits: list[SearchHit],
    product_code: str | None,
    match_state: str | None,
    score: float | None,
) -> tuple[str, bool, str | None, list[str]]:
    if tool_text.startswith("Lỗi"):
        return (
            "Dạ hiện em chưa nhận diện được ảnh sản phẩm. Em sẽ chuyển tư vấn viên kiểm tra thêm giúp mình ạ.",
            True,
            "OUT_OF_KB",
            ["Ngoài dữ liệu"],
        )

    if match_state == "possible_match" and hits:
        product = hits[0].product
        price = format_vnd(product.finalPrice or product.price)
        availability = "còn hàng" if product.status == IN_STOCK_STATUS else f"đang có trạng thái {product.status or 'chưa rõ'}"
        reason_line = ""
        reason_match = re.search(r"Lý do:\s*(.+)", tool_text)
        if reason_match:
            reason_line = f" Lý do: {reason_match.group(1).strip()}"
        return (
            f"Dạ ảnh này có vẻ gần nhất với {product.name}. Giá hiện tại {price}, sản phẩm {availability}.{reason_line} "
            "Em chưa đủ chắc chắn để xác nhận tuyệt đối, nên em chuyển tư vấn viên kiểm tra thêm giúp mình ạ.",
            True,
            "LOW_CONFIDENCE",
            ["Cần kiểm tra"],
        )

    if not product_code:
        if score is not None and score >= 0.25:
            return (
                "Dạ em thấy ảnh này có vẻ là ảnh sản phẩm, nhưng em chưa xác định chắc được mẫu cụ thể. "
                "Mình có thể chụp cận hơn một góc sản phẩm, phần logo hoặc tem thông số để em kiểm tra lại giúp mình ạ.",
                True,
                "LOW_CONFIDENCE",
                ["Cần kiểm tra"],
            )
        return (
            "Dạ em chưa thấy đủ dấu hiệu để xác định sản phẩm cụ thể trong ảnh này. "
            "Nếu được, mình gửi thêm ảnh cận hơn hoặc có một sản phẩm rõ một góc chụp để em kiểm tra tiếp giúp mình ạ.",
            True,
            "OUT_OF_KB",
            ["Ngoài dữ liệu"],
        )

    if hits:
        return f"Từ ảnh, em nhận diện gần nhất là:\n{_reply_for_hits(hits)}", False, None, []

    return (
        f"Dạ em nhận diện được mã {product_code}, nhưng mã này chưa khớp ProductKB hiện tại. Em sẽ chuyển tư vấn viên kiểm tra thêm giúp mình ạ.",
        True,
        "OUT_OF_KB",
        ["Ngoài dữ liệu"],
    )


def _image_chat_data(request: ChatRequest, kb: ProductKB, image_path: Path) -> dict:
    started = perf_counter()
    requested_method = os.getenv("IMAGE_SEARCH_METHOD", "auto")
    tool_text = agent_tools.identify_product_from_image.invoke(
        {"image_path": str(image_path), "method": requested_method}
    ).strip()
    match_state = _image_state(tool_text)
    product_code = _image_product_code(tool_text)
    suggested_code = _image_suggested_code(tool_text)
    if match_state == "possible_match" and not product_code:
        product_code = suggested_code
    confidence, confidence_label = _image_confidence(tool_text)
    score = _image_score(tool_text)
    tool_error = _image_tool_error(tool_text)
    hits = _hits_for_image_result(request, kb, product_code)
    reply, handoff, handoff_reason, tags = _image_reply(tool_text, hits, product_code, match_state, score)

    data = {
        "reply": reply,
        "confidence": confidence,
        "handoff": handoff,
        "handoffReason": handoff_reason,
        "tags": tags,
        "retrievedProducts": [hit.product.to_retrieved_product() for hit in hits[:3]],
        "debug": {
            "intent": "IMAGE_PRODUCT_SEARCH",
            "model": LOCAL_MODEL_NAME,
            "latencyMs": int((perf_counter() - started) * 1000),
            "imageSearch": {
                "method": "tool",
                "requestedMethod": requested_method,
                "visionEnabled": _has_real_gemini_key(),
                "productId": product_code,
                "matchState": match_state,
                "score": score,
                "confidence": confidence_label,
                "visionError": tool_error,
                "tool": "identify_product_from_image",
            },
        },
    }
    return _with_low_confidence_handoff(data, request)


def _create_product_kb() -> ProductKB:
    return ProductKB(
        store_path=_backend_path_from_env("PRODUCT_KB_JSON", BASE_DIR / "data" / "products_kb.json"),
        seed_chunks_path=_backend_path_from_env("PRODUCT_CHUNKS_JSON", BASE_DIR / "data" / "chunks.json"),
        public_base_url=os.getenv("AI_PUBLIC_BASE_URL", "http://127.0.0.1:8000"),
    )


def create_app(kb: ProductKB | None = None) -> FastAPI:
    app = FastAPI(title="SalesBot AI Server", version=SERVICE_VERSION)
    cors_origins = [
        origin.strip()
        for origin in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
        if origin.strip()
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    images_dir = _backend_path_from_env("PRODUCT_IMAGES_DIR", BASE_DIR / "data" / "images")
    if images_dir.exists():
        app.mount("/static/products", StaticFiles(directory=images_dir), name="product-images")

    app.state.kb = kb or _create_product_kb()
    agent_tools._product_kb = app.state.kb

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        message = str(exc.errors()[0].get("msg", "Invalid request.")) if exc.errors() else "Invalid request."
        return _error_response(422, "VALIDATION_ERROR", message)

    @app.exception_handler(HTTPException)
    async def http_exception_handler(_: Request, exc: HTTPException) -> JSONResponse:
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        return _error_response(exc.status_code, detail.get("code", "HTTP_ERROR"), detail.get("message", str(exc.detail)))

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_: Request, exc: Exception) -> JSONResponse:
        return _error_response(500, "INTERNAL_ERROR", f"{type(exc).__name__}: {exc}")

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok", "service": SERVICE_NAME, "version": SERVICE_VERSION}

    @app.post("/v1/kb/products/sync")
    async def sync_products(request: SyncRequest, _: None = Depends(require_auth)) -> dict:
        if request.syncMode != "full":
            raise HTTPException(status_code=400, detail={"code": "UNSUPPORTED_SYNC_MODE", "message": "Only syncMode='full' is supported."})
        result = app.state.kb.sync_full([product.model_dump() for product in request.products], source=request.source)
        return _success(result)

    @app.post("/v1/chat")
    async def chat(request: ChatRequest, _: None = Depends(require_auth)) -> dict:
        return _success(_chat_data(request, app.state.kb))

    @app.post("/v1/chat/image")
    async def chat_image(
        conversationId: str = Form(default=""),
        customer: str = Form(default="{}"),
        channel: str = Form(default="website"),
        text: str = Form(default=""),
        conversationHistory: str = Form(default="[]"),
        businessRules: str = Form(default="{}"),
        image: UploadFile = File(...),
        _: None = Depends(require_auth),
    ) -> dict:
        temp_path: Path | None = None
        try:
            temp_path = await _save_upload_to_temp(image)
            request = _chat_request_from_form(conversationId, customer, channel, text, conversationHistory, businessRules)
            return _success(_image_chat_data(request, app.state.kb, temp_path))
        finally:
            if temp_path and temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    pass

    return app


app = create_app()
