# AI INTEGRATION CONTRACT — Fakebook AI Sales Chatbot

> **File này là nguồn sự thật duy nhất** cho phần AI Server. Bạn chỉ cần đọc file này là dựng được server, **không cần biết** code frontend/backend của đội kia.
> Version hợp đồng: **v1.0** · Định dạng: REST + JSON · Mọi field/enum dưới đây là **bắt buộc đúng tên**.

---

## 1. BẠN ĐANG XÂY GÌ

Một **AI Server tư vấn bán hàng** cho shop **đồ gia dụng** (nồi cơm, lò vi sóng, máy xay/ép, máy hút bụi, quạt…) trên kênh Messenger giả lập. Nhiệm vụ của bạn:

1. **Nhận danh mục sản phẩm** từ backend (sync) → tự index thành Knowledge Base (RAG/vector tuỳ bạn).
2. **Trả lời câu hỏi của khách** dựa trên KB: gợi ý sản phẩm, giá, tình trạng — **không bịa**.
3. **Quyết định handoff**: khi nào cần chuyển cho nhân viên thật (số điện thoại, đặt hàng, khiếu nại, confidence thấp…).

Bạn **tự do chọn** model, vector DB, embedding, framework. Bạn **chỉ phải tuân thủ** 3 endpoint + schema + quy tắc trong file này.

---

## 2. VỊ TRÍ TRONG HỆ THỐNG

```txt
Khách → Frontend (Messenger giả) → Backend đội kia ──HTTP──► AI SERVER (BẠN)
                                        │  Authorization: Bearer <AI_API_KEY>
                                        ▼
                                   AI_BASE_URL = https://your-ai-server.com
```

- Backend gọi bạn qua biến `AI_BASE_URL`. Bạn **không** tiếp xúc trực tiếp với khách hay frontend.
- Mọi request từ backend đính kèm header `Authorization: Bearer <AI_API_KEY>` (nếu bạn yêu cầu key). Bạn tự kiểm tra key.
- Trong lúc bạn chưa xong, backend chạy **mock nội bộ** — nên cứ làm theo schema này, khi xong chỉ cần đưa URL là ghép.

---

## 3. QUY ƯỚC CHUNG

| Mục | Giá trị |
|---|---|
| Base URL | Bạn cung cấp (vd `https://your-ai-server.com`), backend nạp vào `AI_BASE_URL` |
| Content-Type | `application/json` (cả request & response) |
| Auth | Header `Authorization: Bearer <AI_API_KEY>` (tuỳ chọn nhưng nên có) |
| Charset | UTF-8 (tiếng Việt có dấu) |
| Envelope | Mọi response bọc `{ "success": boolean, "data": {…} }`; lỗi xem §7 |
| Timeout | Backend chờ tối đa **15 giây**. Quá hạn → backend tự handoff `AI_SERVER_ERROR`. Cố trả `/v1/chat` **< 5s** nếu được. |
| Tiền tệ | Số nguyên VND (vd `4390000` = 4.390.000đ). Không gửi chuỗi định dạng. |
| Ngôn ngữ trả lời | **Tiếng Việt**, giọng nhân viên tư vấn lịch sự. |

**Ba endpoint phải có:**

| # | Method | Path | Mục đích |
|---|---|---|---|
| 1 | GET | `/health` | Kiểm tra sống |
| 2 | POST | `/v1/kb/products/sync` | Nhận danh mục → index KB |
| 3 | POST | `/v1/chat` | Trả lời 1 tin nhắn khách |

---

## 4. ENDPOINT 1 — HEALTH CHECK

```http
GET {AI_BASE_URL}/health
```

**Response 200:**
```json
{ "status": "ok", "service": "ai-sales-chatbot", "version": "1.0.0" }
```
Backend dùng để bật badge "AI online/offline". Không cần auth cũng được.

---

## 5. ENDPOINT 2 — SYNC PRODUCT KNOWLEDGE BASE

Backend gọi sau khi admin import/upload Excel. Bạn nhận trọn danh mục và index lại.

```http
POST {AI_BASE_URL}/v1/kb/products/sync
Authorization: Bearer <AI_API_KEY>
Content-Type: application/json
```

### 5.1 Request body
```json
{
  "source": "product_crm",
  "syncMode": "full",
  "products": [
    {
      "productCode": "GDU0001",
      "name": "Nồi cơm điện Cuckoo 6.3 lít CR-3521S/CR-3521/BKSTVNCV",
      "imageUrl": "https://your-backend.com/static/products/GDU0001.jpeg",
      "quantity": 23,
      "status": "Còn hàng",
      "description": "Nồi cơm điện Cuckoo 6.3 lít … nấu đủ cơm cho tối đa 15 người…",
      "price": 4390000,
      "discountPercent": 12,
      "finalPrice": 3863200,
      "brand": "Cuckoo",
      "warranty": "24 tháng theo chính sách Hãng",
      "dimensions": "47cm x 40cm x 32cm (Dài x Rộng x Cao)",
      "color": "Không công bố",
      "source": "META.vn",
      "productUrl": "https://meta.vn/noi-com-dien-cuckoo-cr-3521s-6-3-lit-p31075"
    },
    {
      "productCode": "GDU0003",
      "name": "Nồi cơm cao tần Toshiba RC-10IX1PV 1 lít",
      "imageUrl": "https://your-backend.com/static/products/GDU0003.jpeg",
      "quantity": 22,
      "status": "Còn hàng",
      "description": "Nồi cơm cao tần Toshiba RC-10IX1PV 1 lít, đa chức năng nấu tự động, hẹn giờ 24 tiếng…",
      "price": 2490000,
      "discountPercent": 17,
      "finalPrice": 2066700,
      "brand": "Toshiba",
      "warranty": "12 tháng theo chính sách Hãng",
      "dimensions": "…",
      "color": "Không công bố",
      "source": "META.vn",
      "productUrl": "https://meta.vn/..."
    }
  ]
}
```

`syncMode`: `"full"` = thay toàn bộ KB bằng danh sách này (xoá cũ, index mới). (`"upsert"` để dành tương lai — hiện chỉ cần hỗ trợ `full`.)

### 5.2 Schema 1 product (bảng field)

| Field | Kiểu | Bắt buộc | Ý nghĩa |
|---|---|---|---|
| `productCode` | string | ✅ | Khoá định danh, unique (vd `GDU0001`) |
| `name` | string | ✅ | Tên sản phẩm |
| `imageUrl` | string \| null | — | URL ảnh **tuyệt đối** (bóc từ Excel). Có thể null. |
| `quantity` | int | ✅ | Tồn kho |
| `status` | string | ✅ | Tình trạng nguyên văn, vd `"Còn hàng"`. **Chỉ coi là còn hàng khi đúng chuỗi này.** |
| `description` | string | — | Mô tả |
| `price` | int (VND) | — | Giá gốc |
| `discountPercent` | number | — | % giảm (0–100) |
| `finalPrice` | int (VND) | — | Giá sau giảm (đã tính sẵn) — **ưu tiên báo giá này** |
| `brand` | string | — | Thương hiệu |
| `warranty` | string | — | Bảo hành |
| `dimensions` | string | — | Kích thước |
| `color` | string | — | Màu sắc |
| `source` | string | — | Nguồn (vd `META.vn`) |
| `productUrl` | string | — | URL trang sản phẩm gốc |

### 5.3 Định dạng "document" khuyến nghị khi index (cho RAG)
Convert mỗi product thành 1 đoạn text rồi chunk/embed:
```txt
Mã sản phẩm: GDU0001
Tên sản phẩm: Nồi cơm điện Cuckoo 6.3 lít CR-3521S/CR-3521/BKSTVNCV
Thương hiệu: Cuckoo
Giá gốc: 4.390.000đ
Giảm giá: 12%
Giá sau giảm: 3.863.200đ
Tình trạng: Còn hàng
Số lượng: 23
Mô tả: Nồi cơm điện Cuckoo 6.3 lít … nấu đủ cơm cho tối đa 15 người…
Bảo hành: 24 tháng theo chính sách Hãng
Kích thước: 47cm x 40cm x 32cm (Dài x Rộng x Cao)
Màu sắc: Không công bố
Nguồn: META.vn
URL: https://meta.vn/noi-com-dien-cuckoo-cr-3521s-6-3-lit-p31075
```
Giữ lại **metadata** `{productCode, name, finalPrice, status, imageUrl, productUrl}` để gắn vào kết quả retrieval (cần cho `/v1/chat` trả `retrievedProducts`).

### 5.4 Response 200
```json
{ "success": true, "data": {
  "received": 30, "indexed": 30, "failed": 0,
  "indexName": "products", "embeddingModel": "your-embedding-model-name"
}}
```

---

## 6. ENDPOINT 3 — CHAT COMPLETION (quan trọng nhất)

Backend gọi mỗi khi khách gửi 1 tin. Bạn trả lời + quyết định handoff.

```http
POST {AI_BASE_URL}/v1/chat
Authorization: Bearer <AI_API_KEY>
Content-Type: application/json
```

### 6.1 Request body
```json
{
  "conversationId": "conv_123",
  "customer": { "id": "fake_fb_user_001", "name": "Nguyễn Văn A" },
  "channel": "fake_facebook",
  "message": {
    "id": "msg_001",
    "text": "Shop có nồi cơm Toshiba nào không?",
    "type": "text",
    "timestamp": "2026-06-25T10:00:00Z"
  },
  "conversationHistory": [
    { "role": "customer",  "content": "Shop có nồi cơm điện không?" },
    { "role": "assistant", "content": "Dạ shop có nhiều mẫu nồi cơm điện ạ." }
  ],
  "businessRules": {
    "allowCreateOrder": false,
    "allowDiscountPromise": false,
    "handoffWhenPhoneDetected": true,
    "handoffWhenLowConfidence": true,
    "minConfidence": 0.65
  }
}
```

| Field | Kiểu | Ý nghĩa |
|---|---|---|
| `conversationId` | string | ID hội thoại (để bạn nhóm context nếu muốn) |
| `customer.id` / `.name` | string | Khách giả lập |
| `channel` | string | Luôn `"fake_facebook"` ở MVP |
| `message.text` | string | **Tin hiện tại của khách** — cái cần trả lời |
| `conversationHistory` | array | Lịch sử gần nhất (≤10 lượt), `role` ∈ `customer\|assistant` |
| `businessRules` | object | Ràng buộc backend áp xuống — bạn **phải tôn trọng** (xem §6.4) |

### 6.2 Response body (thành công, có sản phẩm)
```json
{ "success": true, "data": {
  "reply": "Dạ shop hiện có một số mẫu nồi cơm Toshiba như Toshiba RC-10IX1PV 1 lít (2.066.700đ) và Toshiba RC-18JFM(H)VN 1.8 lít (590.490đ). Mẫu RC-10IX1PV phù hợp gia đình nhỏ, còn RC-18JFM(H)VN nấu được nhiều hơn ạ.",
  "confidence": 0.91,
  "handoff": false,
  "handoffReason": null,
  "tags": [],
  "retrievedProducts": [
    {
      "productCode": "GDU0003",
      "name": "Nồi cơm cao tần Toshiba RC-10IX1PV 1 lít",
      "price": 2490000,
      "finalPrice": 2066700,
      "imageUrl": "https://your-backend.com/static/products/GDU0003.jpeg",
      "status": "Còn hàng",
      "productUrl": "https://meta.vn/..."
    },
    {
      "productCode": "GDU0004",
      "name": "Nồi cơm điện nắp gài 1.8 lít Toshiba RC-18JFM(H)VN",
      "price": 729000,
      "finalPrice": 590490,
      "imageUrl": "https://your-backend.com/static/products/GDU0004.jpeg",
      "status": "Còn hàng",
      "productUrl": "https://meta.vn/..."
    }
  ],
  "debug": {
    "intent": "PRODUCT_SEARCH",
    "retrievalQuery": "nồi cơm Toshiba",
    "model": "your-model-name",
    "latencyMs": 1200,
    "inputTokens": 1200,
    "outputTokens": 180
  }
}}
```

### 6.3 Bảng field response (`data`)

| Field | Kiểu | Bắt buộc | Ghi chú |
|---|---|---|---|
| `reply` | string | ✅ | Câu trả lời tiếng Việt hiển thị cho khách |
| `confidence` | number 0–1 | ✅ | Độ tự tin. `< businessRules.minConfidence` (0.65) ⇒ **phải** `handoff:true` reason `LOW_CONFIDENCE` |
| `handoff` | boolean | ✅ | Có cần chuyển người thật không |
| `handoffReason` | enum \| null | ✅ | Bắt buộc nếu `handoff:true`. Enum ở §6.5 |
| `tags` | string[] | — | Nhãn hiển thị UI (vd `["Cần chốt đơn"]`) |
| `retrievedProducts` | array | — | Sản phẩm tìm được (để UI vẽ product card). Rỗng nếu không liên quan |
| `retrievedProducts[].productCode` | string | ✅* | *bắt buộc nếu có sản phẩm. Phải khớp KB |
| `retrievedProducts[].name/price/finalPrice/status/imageUrl/productUrl` | — | — | Lấy từ metadata đã index |
| `debug` | object | — | `intent, retrievalQuery, model, latencyMs, inputTokens, outputTokens` — để dashboard log |

### 6.4 Tôn trọng `businessRules`
- `allowCreateOrder=false` → **không** tự tạo đơn; khách muốn đặt → handoff `ORDER_INTENT`.
- `allowDiscountPromise=false` → **không** hứa giảm giá ngoài `discountPercent`/`finalPrice` trong KB; khách mặc cả → handoff `PRICE_NEGOTIATION`.
- `handoffWhenPhoneDetected=true` → phát hiện số điện thoại → handoff `CUSTOMER_PHONE`.
- `handoffWhenLowConfidence=true` + `confidence<minConfidence` → handoff `LOW_CONFIDENCE`.

---

## 6.5 / 7. QUY TẮC HANDOFF (enum + điều kiện)

`handoffReason` — **enum cố định**, dùng đúng giá trị:

| `handoffReason` | Kích hoạt khi | `tags` gợi ý |
|---|---|---|
| `CUSTOMER_PHONE` | Khách gửi số điện thoại (vd `0987654321`) | `["Cần chốt đơn"]` |
| `ORDER_INTENT` | Khách muốn đặt/mua/chốt đơn | `["Cần chốt đơn"]` |
| `COMPLAINT` | Khách khiếu nại/phàn nàn | `["Khiếu nại"]` |
| `LOW_CONFIDENCE` | `confidence < 0.65` | `["Cần kiểm tra"]` |
| `OUT_OF_KB` | Không tìm thấy thông tin trong KB | `["Ngoài dữ liệu"]` |
| `ASK_HUMAN` | Khách yêu cầu gặp người thật | `["Yêu cầu gặp NV"]` |
| `PRICE_NEGOTIATION` | Khách đòi giá đặc biệt/giảm thêm | `["Thương lượng giá"]` |
| `AI_SERVER_ERROR` | *(backend tự set khi gọi bạn lỗi/timeout — bạn không cần trả)* | — |

**Khi handoff:** vẫn trả 1 câu `reply` lịch sự; set `handoff:true` + `handoffReason` + `tags`. Backend sẽ chuyển hội thoại sang trạng thái nhân viên và **ngừng gọi bạn** cho các tin sau (tới khi admin Resume).

### Ví dụ handoff — khách gửi số điện thoại
Request `message.text`: `"Số em là 0987654321, shop gọi tư vấn giúp em."`
```json
{ "success": true, "data": {
  "reply": "Dạ em đã ghi nhận số điện thoại của mình và chuyển tư vấn viên hỗ trợ chốt đơn ạ.",
  "confidence": 0.98,
  "handoff": true,
  "handoffReason": "CUSTOMER_PHONE",
  "tags": ["Cần chốt đơn"],
  "retrievedProducts": [],
  "debug": { "intent": "ORDER_INTENT", "phoneDetected": true }
}}
```

---

## 8. QUY TẮC HÀNH VI AI (bắt buộc)

1. **Không tự tạo đơn.** Khách muốn đặt → handoff `ORDER_INTENT`.
2. **Không hứa giảm giá** ngoài dữ liệu KB → handoff `PRICE_NEGOTIATION` nếu khách ép.
3. **Không bịa sản phẩm.** Chỉ nói về sản phẩm có trong KB.
4. **Không nói "còn hàng"** nếu `status` của sản phẩm khác `"Còn hàng"`.
5. **Thiếu dữ liệu** → nói chưa đủ thông tin + handoff `OUT_OF_KB`. Không đoán bừa.
6. **Khách gửi số điện thoại** → handoff `CUSTOMER_PHONE`.
7. **Khách muốn đặt hàng** → handoff `ORDER_INTENT`.
8. **Khách khiếu nại** → handoff `COMPLAINT`.
9. **Luôn trả lời tiếng Việt**, giọng lịch sự như nhân viên tư vấn bán hàng.
10. **Khi giới thiệu**, ưu tiên sản phẩm **`status="Còn hàng"`**; báo `finalPrice` (giá sau giảm) là chính.

---

## 9. HỢP ĐỒNG LỖI (Error Contract)

Nếu bạn xử lý lỗi nội bộ, trả HTTP phù hợp + body:
```json
{ "success": false, "error": { "code": "INTERNAL_ERROR", "message": "mô tả ngắn" } }
```
- Backend coi **mọi** trường hợp timeout (>15s), 5xx, hoặc không kết nối được là `AI_SERVER_ERROR` và tự handoff → hội thoại chuyển `PAUSED`, hiển thị: *"AI hiện chưa phản hồi được. Cuộc hội thoại đã được chuyển sang trạng thái cần hỗ trợ."*
- ⇒ Hãy cố **luôn trả 200 với handoff** thay vì để lỗi, khi có thể (vd KB rỗng → 200 + `OUT_OF_KB`, đừng để 500).

---

## 10. BẢNG THAM CHIẾU NHANH (types)

```ts
// Enum
type HandoffReason =
  | "CUSTOMER_PHONE" | "ORDER_INTENT" | "COMPLAINT" | "LOW_CONFIDENCE"
  | "OUT_OF_KB" | "ASK_HUMAN" | "PRICE_NEGOTIATION" | "AI_SERVER_ERROR";

// POST /v1/chat — request
interface ChatRequest {
  conversationId: string;
  customer: { id: string; name: string };
  channel: "fake_facebook";
  message: { id: string; text: string; type: "text"; timestamp: string };
  conversationHistory: { role: "customer" | "assistant"; content: string }[];
  businessRules: {
    allowCreateOrder: boolean; allowDiscountPromise: boolean;
    handoffWhenPhoneDetected: boolean; handoffWhenLowConfidence: boolean;
    minConfidence: number;
  };
}

// POST /v1/chat — response.data
interface ChatResponseData {
  reply: string;
  confidence: number;                 // 0..1
  handoff: boolean;
  handoffReason: HandoffReason | null;
  tags: string[];
  retrievedProducts: {
    productCode: string; name: string;
    price: number; finalPrice: number;
    imageUrl: string | null; status: string; productUrl: string | null;
  }[];
  debug?: Record<string, unknown>;
}
```

---

## 11. DEFINITION OF DONE (checklist cho bạn làm AI)

- [ ] `GET /health` trả `{status:"ok",...}`.
- [ ] `POST /v1/kb/products/sync` nhận `products[]`, index KB, trả `{received,indexed,failed}`.
- [ ] `POST /v1/chat` trả đúng schema `ChatResponseData` (tên field y hệt).
- [ ] Trả lời **tiếng Việt**, báo `finalPrice`, ưu tiên `status="Còn hàng"`.
- [ ] `retrievedProducts[].productCode` luôn khớp KB; có `imageUrl/productUrl/finalPrice/status`.
- [ ] Phát hiện **số điện thoại** → `handoff:true, CUSTOMER_PHONE`.
- [ ] **Đặt hàng / khiếu nại / mặc cả / yêu cầu gặp người** → handoff đúng reason.
- [ ] `confidence < 0.65` → `handoff:true, LOW_CONFIDENCE`.
- [ ] Không bịa sản phẩm; thiếu dữ liệu → `OUT_OF_KB`.
- [ ] Tôn trọng `businessRules`. Auth bằng `Bearer` key. Trả `< 5s` khi có thể; không để 5xx (ưu tiên 200 + handoff).

---

## 12. TEST NHANH (cURL)

```bash
# Health
curl -s $AI_BASE_URL/health

# Sync KB (rút gọn)
curl -s -X POST $AI_BASE_URL/v1/kb/products/sync \
  -H "Authorization: Bearer $AI_API_KEY" -H "Content-Type: application/json" \
  -d '{"source":"product_crm","syncMode":"full","products":[
       {"productCode":"GDU0003","name":"Nồi cơm cao tần Toshiba RC-10IX1PV 1 lít",
        "quantity":22,"status":"Còn hàng","price":2490000,"discountPercent":17,
        "finalPrice":2066700,"brand":"Toshiba","productUrl":"https://meta.vn/..."}]}'

# Chat — tư vấn
curl -s -X POST $AI_BASE_URL/v1/chat \
  -H "Authorization: Bearer $AI_API_KEY" -H "Content-Type: application/json" \
  -d '{"conversationId":"conv_1","customer":{"id":"u1","name":"A"},"channel":"fake_facebook",
       "message":{"id":"m1","text":"Shop có nồi cơm Toshiba nào không?","type":"text","timestamp":"2026-06-25T10:00:00Z"},
       "conversationHistory":[],
       "businessRules":{"allowCreateOrder":false,"allowDiscountPromise":false,
        "handoffWhenPhoneDetected":true,"handoffWhenLowConfidence":true,"minConfidence":0.65}}'

# Chat — handoff số điện thoại
curl -s -X POST $AI_BASE_URL/v1/chat \
  -H "Authorization: Bearer $AI_API_KEY" -H "Content-Type: application/json" \
  -d '{"conversationId":"conv_1","customer":{"id":"u1","name":"A"},"channel":"fake_facebook",
       "message":{"id":"m2","text":"Số em là 0987654321, shop gọi giúp em","type":"text","timestamp":"2026-06-25T10:01:00Z"},
       "conversationHistory":[],
       "businessRules":{"allowCreateOrder":false,"allowDiscountPromise":false,
        "handoffWhenPhoneDetected":true,"handoffWhenLowConfidence":true,"minConfidence":0.65}}'
```

---

**Tóm lại cho bạn làm AI:** dựng 3 endpoint trên · tôn trọng tên field/enum y hệt · trả lời tiếng Việt từ KB · biết khi nào handoff. Có thắc mắc field nào, hỏi đội backend — nhưng **đừng đổi tên field** trong file này.
