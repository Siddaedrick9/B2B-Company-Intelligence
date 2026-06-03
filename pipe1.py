#pipeline.py

# ============================================================
# COMPANY INTELLIGENCE ENRICHMENT PIPELINE
# ============================================================

#Subtask 1

# ========= 1. IMPORTS =========
import os, re, json, time, ast
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse
from rapidfuzz import fuzz
import google.generativeai as genai
from dotenv import load_dotenv
load_dotenv()
# ========= 2. CONFIGURATION =========

# API_KEY = input("🔑 Enter your OpenAI API Key: ").strip()
# client = OpenAI(api_key=API_KEY)


# API_KEY = input("🔑 Enter your Gemini API Key: ").strip()
API_KEY = os.getenv("GEMINI_API_KEY")
if not API_KEY:
    # Fallback for local testing if .env isn't set
    API_KEY = input("🔑 Enter your Gemini API Key: ").strip()

    
genai.configure(api_key=API_KEY)
client = genai.GenerativeModel(
    model_name="gemini-2.5-flash-lite",        # fast + free tier
    generation_config={"temperature": 0.2, "max_output_tokens": 600}
)


HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

# Pages we care about — fuzzy match against these
TARGET_KEYWORDS = [
    "about", "about-us", "about_us", "company", "who-we-are",
    "contact", "contact-us", "contact_us", "reach-us",
    "services", "solutions", "what-we-do", "offerings",
    "products", "home",
]

# ========= 3. SMART LINK DISCOVERY =========

def get_base_url(url: str) -> str:
    if not url.startswith("http://") and not url.startswith("https://"):
        url = "https://" + url
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"

def fetch_html(url: str, timeout: int = 10) -> str | None:
    """Fetch with retry + delay."""
    for attempt in range(3):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=timeout)
            if resp.status_code == 200:
                return resp.text
            time.sleep(1.5 * (attempt + 1))
        except Exception:
            time.sleep(2)
    return None

def try_sitemap(base_url: str) -> list[str]:
    """Try to pull URLs from sitemap.xml."""
    urls = []
    for path in ["/sitemap.xml", "/sitemap_index.xml", "/sitemap/"]:
        html = fetch_html(base_url + path)
        if html and "<loc>" in html:
            locs = re.findall(r"<loc>(.*?)</loc>", html, re.IGNORECASE)
            urls.extend(locs)
            break
    return urls

def score_url(url: str) -> int:
    """Return fuzzy match score of URL against target keywords."""
    path = urlparse(url).path.lower().replace("/", " ").replace("-", " ").replace("_", " ")
    best = max(fuzz.partial_ratio(path, kw) for kw in TARGET_KEYWORDS)
    return best

def discover_relevant_urls(base_url: str, max_pages: int = 6) -> list[str]:
    """
    Strategy:
    1. Try sitemap first
    2. Fall back to crawling home page links
    3. Fuzzy-score all URLs, pick top N
    """
    candidates = []

    # --- Strategy 1: Sitemap ---
    sitemap_urls = try_sitemap(base_url)
    if sitemap_urls:
        candidates.extend(sitemap_urls)

    # --- Strategy 2: Parse homepage links ---
    html = fetch_html(base_url)
    if html:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup.find_all("a", href=True):
            href = tag["href"].strip()
            full = urljoin(base_url, href)
            # Keep only same-domain links
            if urlparse(full).netloc == urlparse(base_url).netloc:
                candidates.append(full)

    # Always include homepage
    candidates.append(base_url)

    # Deduplicate
    seen = set()
    unique = []
    for u in candidates:
        u_clean = u.rstrip("/")
        if u_clean not in seen:
            seen.add(u_clean)
            unique.append(u_clean)

    # Score and sort
    scored = sorted(unique, key=score_url, reverse=True)

    # Always keep homepage; take top max_pages
    result = [base_url.rstrip("/")]
    for u in scored:
        if u.rstrip("/") != base_url.rstrip("/") and len(result) < max_pages:
            result.append(u)

    return result


# ========= 4. HTML CLEANING & TOKEN OPTIMIZATION =========

BOILERPLATE_TAGS = ["script", "style", "noscript", "iframe",
                    "nav", "footer", "header", "aside",
                    "figure", "svg", "img", "form", "button"]

def clean_html(html: str) -> str:
    """Strip boilerplate, return clean plain text."""
    soup = BeautifulSoup(html, "html.parser")

    # Remove noise tags
    for tag in soup(BOILERPLATE_TAGS):
        tag.decompose()

    # Remove hidden elements
    for tag in soup.find_all(style=re.compile(r"display\s*:\s*none", re.I)):
        tag.decompose()

    text = soup.get_text(separator=" ", strip=True)

    # Collapse whitespace
    text = re.sub(r"\s+", " ", text).strip()

    # Keep only first 3000 chars per page to limit tokens
    return text[:3000]

def extract_contact_hints(html: str) -> dict:
    """
    Regex pre-extraction of emails/phones so the LLM
    doesn't have to hallucinate them.
    """
    emails = list(set(re.findall(
        r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}", html
    )))
    # Filter out image/asset false-positives
    emails = [e for e in emails if not re.search(r"\.(png|jpg|svg|gif|css|js)$", e, re.I)]

    phones = list(set(re.findall(
        r"(?:\+?\d[\d\s\-().]{7,}\d)", html
    )))
    phones = [p.strip() for p in phones if len(re.sub(r"\D", "", p)) >= 7]

    return {"emails": emails[:5], "phones": phones[:3]}


# ========= 5. SCRAPE & AGGREGATE =========

def scrape_company(base_url: str) -> tuple[str, dict]:
    """
    Returns aggregated text + hard-extracted contact hints.
    """
    urls = discover_relevant_urls(base_url)
    print(f"  📄 Scraping {len(urls)} pages: {urls}")

    all_text = []
    all_emails = []
    all_phones = []

    for url in urls:
        html = fetch_html(url)
        if not html:
            continue
        hints = extract_contact_hints(html)
        all_emails.extend(hints["emails"])
        all_phones.extend(hints["phones"])
        cleaned = clean_html(html)
        if cleaned:
            label = urlparse(url).path or "/"
            all_text.append(f"[Page: {label}]\n{cleaned}")
        time.sleep(0.5)  # polite crawling

    # Deduplicate contacts
    contact_hints = {
        "emails": list(set(all_emails))[:5],
        "phones": list(set(all_phones))[:3],
    }

    # Combine text, cap at ~12000 chars total (~3k tokens)
    combined = "\n\n".join(all_text)
    combined = combined[:12000]

    return combined, contact_hints


# ========= 6. AI ENRICHMENT =========

SYSTEM_PROMPT = """
You are a B2B company intelligence analyst.
Your job: extract structured information from scraped website text.

Rules:
- ONLY use information explicitly present in the provided text.
- If a field cannot be found, use exactly "" (empty string) or [] for arrays.
- NEVER fabricate, hallucinate, or infer contact details not in the text.
- For outreach_opener: write one personalized cold-outreach opening line
  referencing a real detail from the company.
- Return ONLY valid JSON. No markdown, no explanation.
"""

OUTPUT_SCHEMA = """
Return exactly this JSON structure:
{
  "website_name": "Short display name of the website/brand",
  "company_name": "Full legal or formal company name",
  "address": "Full address if found, else empty string",
  "mobile_number": "Primary phone/mobile if found, else empty string",
  "mail": ["email1@domain.com", "email2@domain.com"],
  "core_service": "1-2 sentence description of primary service/product",
  "target_customer": "Who they primarily sell to",
  "probable_pain_point": "Key challenge their customers likely face",
  "outreach_opener": "One personalized cold-outreach opening sentence"
}
"""


def llm_enrich(text: str, contact_hints: dict, url: str) -> dict:

    hint_block = ""
    if contact_hints["emails"] or contact_hints["phones"]:
        hint_block = f"""
[REGEX-EXTRACTED CONTACTS — use these directly, do not invent others]
Emails found: {contact_hints['emails']}
Phones found: {contact_hints['phones']}
"""

    user_message = f"""
Company URL: {url}
{hint_block}
---SCRAPED CONTENT---
{text}
---END CONTENT---

{OUTPUT_SCHEMA}
"""

    # Gemini takes a single combined prompt
    full_prompt = f"{SYSTEM_PROMPT}\n\n{user_message}"

    response = client.generate_content(full_prompt)
    raw = response.text.strip()

    # Gemini sometimes wraps output in ```json ... ``` — strip it
    raw = re.sub(r"^```json\s*", "", raw)
    raw = re.sub(r"\s*```$",     "", raw)

    return json.loads(raw)


# ========= 7. VALIDATION & SANITIZATION =========

REQUIRED_KEYS = [
    "website_name", "company_name", "address",
    "mobile_number", "mail", "core_service",
    "target_customer", "probable_pain_point", "outreach_opener",
]

def sanitize(data: dict, url: str) -> dict:
    """Ensure schema stability — no missing keys, no broken types."""
    result = {}
    for key in REQUIRED_KEYS:
        val = data.get(key, "")
        if key == "mail":
            if not isinstance(val, list):
                val = [val] if val else []
        else:
            if not isinstance(val, str):
                val = str(val) if val else ""
        result[key] = val

    # If LLM left website_name blank, derive from URL
    if not result["website_name"]:
        result["website_name"] = urlparse(url).netloc.replace("www.", "").split(".")[0].title()

    return result


# ========= 8. REQUIRED FUNCTION =========

def enrich_company(url: str) -> dict:
    """
    Input: Company URL
    Output: Structured company profile (STRICT FORMAT)
    """
    print(f"\n🔍 Processing: {url}")
    base = get_base_url(url)

    # Scrape
    text, contact_hints = scrape_company(base)
    if not text:
        print("  ⚠️  No text scraped — returning empty profile")
        return sanitize({}, url)

    # Enrich via LLM
    raw_data = llm_enrich(text, contact_hints, url)

    # Validate & return
    return sanitize(raw_data, url)




# ========= 9. MAIN EXECUTION =========


if __name__ == "__main__":
    print("=" * 60)
    print("  COMPANY INTELLIGENCE PIPELINE")
    print("=" * 60)

    raw_input_str = input(
        "\n📥 Paste your array of company URLs (JSON format):\n> "
    ).strip()

    # Parse input — accept both JSON array and newline-separated
    try:
        urls = json.loads(raw_input_str)
        if isinstance(urls, str):          # single URL in quotes
            urls = [urls]
    except json.JSONDecodeError:
        # Fallback: treat as newline/comma separated plain text
        urls = [u.strip().strip('"').strip("'") for u in
                re.split(r"[\n,]+", raw_input_str) if u.strip()]


    print(f"\n✅ Received {len(urls)} URL(s): {urls}\n")

    results = []
    for url in urls:
        try:
            data = enrich_company(url)
            results.append(data)
            print(f"  ✅ Done: {data.get('company_name', url)}")
        except Exception as e:
            print(f"  ❌ Error processing {url}: {e}")
            results.append(sanitize({}, url))

    # Save to JSON
    with open("results.json", "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)
    print("\n💾 Saved to results.json")

    # Print final output
    print("\n=== FINAL OUTPUT ===\n")
    print(json.dumps(results, indent=2, ensure_ascii=False))


#Paste your google API key.
#Paste this string for demo.
# https://www.anthropic.com, https://stripe.com, www.linkedin.com, www.nasa.gov, www.isro.gov.in


