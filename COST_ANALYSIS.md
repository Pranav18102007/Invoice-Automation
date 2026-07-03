# Cost Analysis — AI Invoice Processing System

A data-grounded breakdown of what it costs to run this Gmail-triggered, AI-powered invoice
processing pipeline, based on **real measured usage** rather than spec-sheet estimates.

> **TL;DR:** At a measured **~₹0.17 (≈ $0.002) per invoice**, AI extraction is effectively
> free. The entire running cost for a small business (~500 invoices/month) is **under ₹100/month**.
> The compute cost is negligible — the value lives in the automation and the human hours saved.

---

## 1. Methodology — measured, not estimated

Rather than estimating token counts theoretically, this analysis anchors on **actual OpenAI
spend** recorded during development and testing.

| Metric | Value |
|---|---|
| Total OpenAI spend (all test runs) | **$0.10** |
| Approx. individual invoice extractions performed | **~50** (5–7 invoices × ~8–12 full pipeline runs) |
| **Measured cost per invoice** | **≈ $0.002  (≈ ₹0.17)** |
| Model used | `gpt-4.1-mini` (vision-capable) |
| Invoice mix | Predominantly **scanned** (vision path — the more expensive case) |

Because the test invoices skewed scanned (image-based, requiring vision-tier processing),
this measured figure represents a **conservative upper bound**. Digital (text-based) invoices
cost meaningfully less.

---

## 2. Cost at scale

Extrapolating from the measured ~$0.002/invoice:

| Volume (invoices) | OpenAI cost (USD) | OpenAI cost (INR) |
|---|---|---|
| 100 | ~$0.20 | ~₹17 |
| 1,000 | ~$2.00 | ~₹170 |
| 10,000 | ~$20 | ~₹1,700 |
| 100,000 | ~$200 | ~₹17,000 |

**Key insight:** even at 10,000 invoices/month, AI cost stays under ₹2,000. Compute is not
the constraint — it never becomes the dominant cost.

---

## 3. Where the money goes

Per scanned-invoice extraction, cost is distributed roughly as:

| Component | Approx. tokens | Share of cost |
|---|---|---|
| Vision image input (page render at 150 DPI) | ~2,000–2,500 | ~60–70% |
| System prompt (sent on every call) | ~1,200 | ~25% |
| JSON output (all fields + summaries + line items) | ~500–600 | ~10% |

The **image** and the **repeated system prompt** dominate — which is exactly where the
optimization levers (Section 5) apply.

---

## 4. Supporting services — effectively free at realistic volume

| Service | Free tier | When you'd pay |
|---|---|---|
| **Airtable** | 1,000 records/base | ~1,000 invoices; paid ≈ $20/mo (~₹1,700) for 50,000 records |
| **Google Drive** | 15 GB | ~50,000+ PDFs (invoices ≈ 100–300 KB each) |
| **Gmail API** | Free | — |
| **Hosting** | Free tier (Render / Railway / PythonAnywhere) | Only at higher traffic |

**Total running cost for a small business (~500 invoices/month): ~₹85 OpenAI + ₹0 everything
else ≈ under ₹100/month.**

---

## 5. Optimization levers — with honest verdicts

An honest engineering assessment: at this cost level, most optimizations save less than the
time spent implementing them. Included here for completeness, with a truthful "worth it?" call.

| Lever | How it helps | Honest verdict |
|---|---|---|
| **Trim the system prompt** | ~1,200 tokens sent every call (~25% of cost); a 30% trim saves ~7–8% overall | ✅ **Worth it** — free, also slightly faster |
| **Lower vision DPI (150 → 120)** | Fewer image tokens | ⚠️ **Test first** — only if accuracy holds; never trade correctness for pennies |
| **Prompt caching (system prompt)** | OpenAI auto-discounts repeated prompt prefixes | ℹ️ **Automatic** — nothing to build; good to know it exists |
| **Content caching** | Reuse identical inputs | ❌ **Not applicable** — every invoice is unique |
| **Batch API (~50% off)** | Bulk jobs processed within 24h | 🔸 **Situational** — only for non-urgent bulk (e.g. month-end); doesn't fit real-time processing |
| **Cheaper-model routing** | Send only low-confidence scans to a bigger model | ❌ **Not needed** — `gpt-4.1-mini` already accurate enough on tested invoices |

**Bottom line:** at ~₹0.17/invoice, aggressive optimization is not economically justified below
massive scale (100,000+/month). The trimmed prompt is the one free win. *Concluding that an
optimization isn't worth it — and knowing why — is itself the analysis.*

---

## 6. Platform (Make.com) vs. custom code

The system was originally prototyped on Make.com, then rebuilt as custom Python.

| | Make.com | Custom Python |
|---|---|---|
| Cost model | Per **operation** (~10 modules ≈ 10 ops/invoice) | Per **API token** (~₹0.17/invoice) |
| ~1,000 invoices/month | Approaches paid-plan limits (~$9–16/mo) | ~₹170 OpenAI, no platform ceiling |
| Scaling to 100,000/month | Requires expensive higher tiers | Scales linearly, no per-op limit |
| Control / flexibility | Limited to available modules | Full control |

**Takeaway:** the rebuild removed the per-operation cost ceiling. Make would cost ~$16/month
at 1,000 invoices; the coded version costs ~₹170 in OpenAI and scales to 100,000 without
hitting any platform limit.

---

## 7. Pricing basis (cost → price)

Because running cost is negligible, pricing reflects **value delivered**, not cost incurred.

| Model | Indicative range | Notes |
|---|---|---|
| One-time custom build + deployment | ₹15,000 – ₹25,000 | Reflects engineering effort; running cost trivial |
| Setup + monthly service | ₹10,000–20,000 setup + ₹1,500–4,000/mo | Monthly covers support, monitoring, maintenance |
| Actual monthly running cost (500 inv/mo) | **< ₹100** | ~95%+ gross margin on a service fee |

**Core lesson:** the cost to *run* AI automation is negligible; the price reflects the value of
the automation and the human hours it saves. That gap is the margin — and it is large.

---

## 8. Data-quality caveat (intentional honesty)

Extraction accuracy on poor-quality scanned invoices is imperfect and non-deterministic — the
same scan can yield slightly different figures across runs. This system addresses that with a
**deterministic validation layer** that cross-checks the AI's output with arithmetic and format
rules, and flags uncertain invoices for human review rather than trusting them blindly.

Cost figures above assume this human-in-the-loop model. The system is designed to **flag, not
silently auto-approve** — which is what makes low per-invoice cost compatible with financial-grade
reliability.

---

*Figures are grounded in real measured usage ($0.10 total spend) and current published pricing
at the time of writing. Token counts are approximate and vary with invoice complexity, page
count, and image resolution. Verify against live provider dashboards for precise per-call cost.*
