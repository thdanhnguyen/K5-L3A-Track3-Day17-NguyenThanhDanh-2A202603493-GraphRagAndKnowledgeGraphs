# Báo cáo Lab Day 17 — Agent Knowledge Base

**Họ tên:** Nguyễn Thành Danh · **MSSV:** 2A202603493 · **Provider / model:** `LLM_PROVIDER=openai`, `MODEL_STRONG=gpt-6-luna`, `MODEL_FAST=gpt-4o`

## 0. Đọc repo (mục 0.1)

1. **Tính công bằng & cộng token đa luồng (`kb/llm.py`):** Mọi hệ thống đều gọi chung hàm `chat()` (cùng client, model và `max_tokens` cho tầng `strong`), chỉ khác nhau ở ngữ cảnh truyền vào, ngoài ra cache ghi nhận lại `sec` gốc khi replay nên thời gian giữa các lần chạy vẫn công bằng. Bộ đếm `Usage` lưu theo từng thread (`threading.local()`), khi chạy song song qua `imap()` / `pmap()`, mỗi worker reset bộ đếm đầu lượt và dùng `_lock` để gọi `_merge()` cộng dồn token/thời gian vào `parent = usage()` của thread gọi.
2. **Metadata của trang trong `kb/crawl.py`:** Mỗi file trong `data/raw/*.md` có frontmatter gồm `url`, `title`, `section`, `prev`, `next`, `links`, `symbols` (và `slug` lấy từ tên file). Trong đó `prev`/`next` và `links` được dùng cho điều hướng `follow_links` trong Part 3 (`agentic_rag.py`) và cạnh cấu trúc `NEXT`/`LINKS_TO` trong Part 5 (`graph_build.py`); `symbols` dùng để tạo node `Symbol`/`Object` và cạnh `MENTIONS`/`MEMBER_OF` ở Part 5.
3. **Các loại câu hỏi trong `data/questions.json`:** Có 25 câu thuộc 6 loại: `single_hop` (13), `multi_hop` (4), `cross_component` (3), `aggregation` (2), `unanswerable` (2) và `conflict` (1). Dự đoán ban đầu: `flat` RAG sẽ yếu ở `multi_hop`, `cross_component`, `conflict` (vì top-6 chunk BM25 khó gom đủ bằng chứng rải ở nhiều trang hoặc hai chiều mâu thuẫn) và `unanswerable` (dễ bịa từ chunk có từ khóa gần giống).

## 1. Khám phá corpus

| Section | Số trang | Section | Số trang |
|---|---:|---|---:|
| `timeline-js` | 24 | `best-practices` | 7 |
| `timeline-react` | 21 | `integrations` | 6 |
| `examples` | 13 | `about` | 5 |
| `features` | 12 | `graph-nexus` | 3 |
| `installing` | 10 | `site` | 1 |
| `basics` | 8 | **Tổng** | **110** |

- **Trang dài nhất / ngắn nhất:** Dài nhất `graph-nexus-timeline-js-api` (41.246 ký tự)/ ngắn nhất `examples-teammessages` (105 ký tự).
- **Số cặp gần trùng:** **16 cặp** giữa `timeline-react-*` và `timeline-js-*` (ngưỡng Jaccard 5-word shingles ≥ 0.5).
- **Top symbol:** `Chart.load` (12 trang), `Chart.layout` (10), `Chart.foreground` (8), `Chart.expand` (6), `Chart.merge` (6), `Chart.options` (6), `Chart.setProperties` (6), `Graph.neighbours` (6).
- **Nhận xét:** Có 16 cặp trang gần trùng giữa Timeline JS và Timeline React khiến top-k chunk dễ bị chiếm chỗ bởi hai bản sao cùng nội dung. Ngoài ra, nhiều quy tắc tương tác liên thành phần (như `3D view` + `map mode`, hay `selfLinks` + `centrality`) và thông tin mâu thuẫn (xuất PDF cần PDFKit hay không) nằm rải trên 2–3 trang khác nhau, làm chunk retrieval đơn lẻ dễ thiếu vế hoặc bỏ sót mâu thuẫn.

## 2. Chunking, BM25, flat RAG

So sánh trên toàn bộ 23 câu có gold page (`fixed`: 499 chunk, `heading`: 808 chunk; `recall@6` trung bình: `fixed = 92.0%` vs `heading = 93.5%`):

| Câu hỏi | Gold page(s) | `fixed` recall@6 | `heading` recall@6 |
|---|---|---:|---:|
| `q01` (single_hop) | `graph-nexus-integrations-webgl` | 1.00 | 1.00 |
| `q06` (multi_hop) | `...-self-links`, `...-graph-centrality` | 1.00 | 1.00 |
| `q09` (cross_component) | `...-map-mode`, `...-combos` | 0.50 | 0.50 |
| `q11` (conflict) | `...-pdf-export`, `...-security`, `...-third-party-libraries` | 0.67 | 1.00 |
| `q18` (multi_hop) | `...-deprecation-process`, `...-upgrading` | 0.50 | 0.50 |
| `q23` (multi_hop) | `...-performance`, `...-combos`, `...-layout-basics` | 1.00 | 1.00 |

- **Vai trò của breadcrumb & tokenizer tách `camelCase`:** Breadcrumb (`Page title > H2 > H3`) đưa tên tính năng/trang vào mọi section con (ví dụ mục `## Dependencies` vốn chỉ ghi `"None."` vẫn mang ngữ cảnh `"PDF Export > Dependencies"` giúp `q11` đạt 1.00 thay vì 0.67). Tokenizer tách dấu chấm và `camelCase` (`GraphNexus.webGLSupport` → `graphnexus.webglsupport`, `graphnexus`, `webglsupport`, `web`, `gl`, `support`) giúp câu hỏi ngôn ngữ tự nhiên ("WebGL support") khớp chính xác với tên hàm SDK.

## 3. Agentic loop

| Câu | Số bước | Chuỗi hành động | Dừng vì |
|---|---:|---|---|
| `q01` (dừng bước 1) | 1 | `answer()` | Judge đánh giá `sufficient=True` ngay sau `search` ban đầu |
| `q07` (dùng nhiều công cụ) | 3 | `search(...)` → `open_page(examples-centrality)` → `answer()` | Đủ ngữ cảnh (`sufficient=True`) sau khi mở trang ví dụ |
| `q24` (unanswerable) | 3 | `search(...)` × 3 | Bị kẹt (`added=0` ở bước 3), `sufficient=False` nên từ chối trả lời |

- **Chi phí so với `flat`:** Trung bình mỗi câu `agentic` gọi 2.3 lần (so với `1.0` của `flat`), tổng token trung bình là `1974 in / 109 out` (`778 in / 71 out` ở tầng `strong` + `1196 in / 38 out` ở tầng `fast`) so với `1004 in / 87 out` (100% tầng `strong`) của `flat`. Do `tool_search` mặc định lấy `k=4` (nhỏ hơn `k=6` của `flat`) và đa số câu `single_hop` dừng ở bước 1, cộng thêm model `fast` rẻ hơn 20×, chi phí/câu của `agentic` (`$0.0024`) thực tế thấp hơn `flat` (`$0.0029`).

## 4. Compiled wiki

- **Dòng `CONFLICT:` trích nguyên văn** (từ `data/wiki/export.md` và `data/wiki/_lint.md`, tổng 13 dòng):
  `CONFLICT: PDF export needs no extra dependencies [graph-nexus-features-pdf-export] vs PDF export uses PDFKit, with SVG-to-PDFKit also available optionally [graph-nexus-integrations-third-party-libraries]. A plain-JavaScript installation page also says PDF export has additional dependencies. [graph-nexus-installing-using-graph-nexus-with-plain-javascript]`
- **Kiểm tra trên trang gốc:** Chính xác. Trang `data/raw/graph-nexus-features-pdf-export.md` mục `## Dependencies` ghi "None. The PDF writer is built into Nexus...", trong khi `graph-nexus-about-security.md` ghi "Using PDF chart export requires importing PDFKit and optionally SVG-to-PDFKit" và `graph-nexus-integrations-third-party-libraries.md` ghi "PDF export uses PDFKit and can also use SVG-to-PDFKit."
- **Chi phí index wiki (`out/index_costs.json`):** 132 lời gọi LLM (110 `page_notes` + 22 `compile_topic`), 186.228 token vào / 53.243 token ra, tổng thời gian LLM 527.7s, chi phí $0.4466.

## 5. Knowledge graph

| Loại node / quan hệ | Số lượng | Lớp |
|---|---:|---|
| Nodes: `Symbol` (266), `Page` (110), `Section` (11), `Object` (11) | 398 | deterministic |
| Nodes: `Feature` (53), `Option` (37), `Value` (21), `Component` (18), `Method` (16), `Mode` (11), `Library` (11), `Event` (4) | 171 | llm |
| Edges: `MENTIONS` (434), `LINKS_TO` (347), `MEMBER_OF` (256), `IN_SECTION` (110), `NEXT` (95) | 1242 | deterministic |
| Edges: `CONFIGURED_BY` (50), `PART_OF` (36), `REQUIRES` (31), `DEFAULT_IS` (13), `ALTERNATIVE_TO` (6), `REPLACED_BY` (2), `INCOMPATIBLE_WITH` (2), `IGNORES` (1) | 141 | llm |
| Edges: `MENTIONED_IN` (214), `RELATED` (180) | 394 | derived |

- **Tỉ lệ triple bị loại:** Trong **141** triple thô do `gpt-6-luna` trích xuất, 0% bị loại vì sai ontology và 0% bị loại vì sai evidence (model tuân thủ chặt ontology đóng và trích dẫn nguyên văn từ trang).
- **3 triple hữu ích nhất:**
  1. `ent:pdf chart export -[REQUIRES]-> ent:pdfkit` (`graph-nexus-about-security`, `"Using PDF chart export requires importing PDFKit"`)
  2. `sym:Chart.layout -[REQUIRES]-> sym:GraphNexus.create` (`graph-nexus-basics-loading-data`)
  3. `ent:scale wrapping -[INCOMPATIBLE_WITH]-> ent:time series charts` (`graph-nexus-timeline-react-scales`)
- **1 triple sai/nhiễu lọt qua bộ lọc:** `ent:deprecated api -[REPLACED_BY]-> ent:something better` (`graph-nexus-about-deprecation-process`, evidence: `"it's been replaced by something better"`). Triple này lọt qua vì `REPLACED_BY` nằm trong `RELATIONS` và chuỗi evidence xuất hiện nguyên văn trên trang, dù thực thể trích ra quá chung chung, không mang tên API cụ thể.

## 6. GraphRAG

- **`q11` — Trang lọt vào subgraph so với top-6 của `flat`:**
  - `flat` top-6: `third-party-libraries`, `about-security`, `basics-architecture`, `graph-nexus`, `chart-export`, `pdf-export` (có đủ 3 gold page).
  - `graph` (với `HUB_DEGREE=40`): Subgraph đạt 47 node, 88 cạnh, bao trùm 25 trang (trong đó có cả 3 gold page). Tuy nhiên `textualize` chỉ giữ top-6 trang cho phần `Passages`: `pdf-export`, `graph-nexus`, `timeline-js-export`, `timeline-react-export`, `basics-architecture`, `third-party-libraries` (lọt mất `about-security`). Đặc biệt, với `pdf-export`, `textualize` chọn đoạn `Introduction` thay vì `Dependencies`, còn `Facts:` không biểu diễn được khẳng định phủ định "không cần thư viện" vì ontology không có quan hệ phủ định. Kết quả `graph` trả lời một chiều theo PDFKit và chỉ đạt `0.5`.
- Nếu bỏ hub cut-off (`HUB_DEGREE = 10^9`): Subgraph phình to gấp 3 lần lên 143 node, 232 cạnh, các trang Timeline tràn vào cạnh tranh hạng khiến `third-party-libraries` bị đẩy khỏi top-6 `Passages` (thay bằng `chart-export`), làm ngữ cảnh nhiễu hơn (1.734 token thay vì tập trung vào PDF).

## 7. Benchmark

| system | accuracy | gold-page recall | latency (s) | LLM calls | tokens in / out | cost / q (USD) | errors |
|---|---|---|---|---|---|---|---|
| closed_book | 6% | 0% | 6.12 | 1.0 | 51 / 472 | 0.0048 | 0 |
| flat | 84% | 93% | 2.63 | 1.0 | 1004 / 87 | 0.0029 | 0 |
| agentic | 94% | 92% | 4.15 | 2.3 | 1974 / 109 | 0.0024 | 0 |
| wiki | 64% | 100% | 2.17 | 1.0 | 1493 / 109 | 0.0041 | 0 |
| graph | 72% | 78% | 2.01 | 1.0 | 1971 / 92 | 0.0049 | 0 |
| hybrid | 86% | 98% | 2.19 | 1.0 | 2160 / 103 | 0.0053 | 0 |

1. **Hệ thống thắng theo loại câu:**
   - `agentic` dẫn đầu tổng thể (**94%**) và thắng ở `single_hop` (**96%**), `cross_component` (**100%**, nhờ `q09` lấy đủ chi tiết combo trong map mode) và `aggregation` (**100%**, `q07` gọi `search` + `open_page` nên tìm đủ cả Betweenness, PageRank và EigenCentrality).
   - `wiki` là hệ thống duy nhất đạt **100%** ở `conflict` (`q11`), nhờ pha biên dịch đã chủ động đối chiếu chéo và ghi dòng `CONFLICT:`.
   - `agentic`, `wiki`, `graph`, `hybrid` đều đạt **100%** ở `unanswerable` (`q24`, `q25`), trong khi `flat` chỉ đạt **50%** (bịa lệnh cài đặt từ `timeline-js-getting-started` cho Svelte ở `q25`).
   - `hybrid` đạt recall cao nhất (**98%**) và **86%** accuracy (cao hơn `graph` đơn lẻ +14 điểm %), ngang `agentic` và `flat` ở `multi_hop` (**88%**).
2. **Recall và accuracy:** Recall cao không đảm bảo accuracy cao. Ở `q21` (`aggregation`), `wiki` có `recall=1.0` nhưng đạt **0.0** vì quá trình tóm tắt ≤ 10 fact/trang đã làm rơi danh sách 17 ngôn ngữ WebGL không hỗ trợ. Ở `q12`, cả `flat`, `agentic`, `wiki`, `graph`, `hybrid` đều có `recall=1.0` nhưng chỉ đạt **0.5** vì chunk lấy về thiếu đoạn gợi ý dùng SVG cho Unicode.
3. **Điểm hòa vốn của `wiki` và `graph`:** Theo giá trong `.env` (`strong: $2/$10`, `fast: $0.10/$0.50`), chi phí dựng `wiki` là **$0.4466** và `graph` là **$1.6573**. Trong khi đó chi phí truy vấn mỗi câu của `wiki` (`$0.0041`), `graph` (`$0.0049`) và `hybrid` (`$0.0053`) đều **đắt hơn** `flat` (`$0.0029`) và `agentic` (`$0.0024`) do context chứa thêm bảng fact/wiki dài (`1493–2160` token vào so với `1004` của `flat`). Vì không tiết kiệm được token lúc hỏi, **`wiki` và `graph` không bao giờ hòa vốn** về chi phí thuần túy trên tập câu hỏi này.
4. **Kiểm tra tay 5 câu & thiên lệch judge:**
   - `flat / q11` (0.5): đồng ý (trả lời một phía PDFKit).
   - `wiki / q11` (1.0): đồng ý (nêu rõ cả hai phía mâu thuẫn).
   - `flat / q25` (0.0): đồng ý (bịa câu trả lời cho Svelte).
   - `wiki / q07` (0.0, "Failed to parse judge output"): **không đồng ý** — câu trả lời nêu đúng cả 3 độ đo centrality, đáng `1.0` nhưng judge lỗi parse JSON.
   - `agentic / q09` (1.0): đồng ý.
   - Tỉ lệ đồng ý: **4/5 (80%)**. Việc dùng cùng `gpt-6-luna` cho cả generator và judge có thể gây thiên lệch tự ưu tiên văn phong/cách diễn đạt của chính mình (self-preference) hoặc thiên vị câu trả lời dài, dù ở đây lỗi chủ yếu đến từ giới hạn `max_tokens=300` của judge.
5. **Giới hạn kết quả & Bootstrap CI 95% (1000 lần lấy mẫu lại trên 25 câu):** Cỡ mẫu nhỏ (25 câu, đặc biệt `conflict` chỉ có 1 câu), chạy 1 lần mỗi hệ thống và bảng giá có thể mang tính tham chiếu. Khoảng tin cậy 95% hiệu accuracy: `agentic − flat = +10.0 pp [+2.0, +20.0]` (không chứa 0, có ý nghĩa thống kê); `flat − wiki = +20.0 pp [+4.0, +36.0]` (không chứa 0); `hybrid − flat = +2.0 pp [-8.0, +14.0]` và `agentic − hybrid = +8.0 pp [0.0, +18.0]` (chứa 0, chưa đủ bằng chứng tách biệt).

## 8. Khuyến nghị

> "Với một bộ tài liệu SDK thật của công ty (~100–500 trang), em sẽ chọn **Agentic RAG** (kết hợp **Compiled Wiki lint** chạy định kỳ để rà soát mâu thuẫn tài liệu) vì trên số liệu đo được, `agentic` đạt độ chính xác cao nhất (**94%**, vượt `flat` +10 điểm % với 95% CI `[+2, +20]`), xử lý tốt cả câu hỏi nhiều bước lẫn câu hỏi ngoài phạm vi (**100%** `unanswerable`) mà không tốn chi phí index LLM ban đầu và vẫn giữ chi phí mỗi truy vấn thấp nhất (**$0.0024/câu**). `graph`/`hybrid` tốn **$1.66** chi phí index nhưng không hòa vốn và vẫn thua `agentic` (`72%`/`86%` so với `94%`) do mất thông tin chi tiết khi nén thành triple và chỉ chọn 1 chunk/trang. Riêng bước `compile_wiki` chỉ tốn **$0.45** rất đáng chạy như một công cụ kiểm thử chất lượng tài liệu để phát hiện các `CONFLICT:` ẩn như lỗi PDFKit của SDK."*
