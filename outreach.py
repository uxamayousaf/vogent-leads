"""
VOGENT OUTREACH QUEUE (Phase 2, Step A)
Runs right after the morning job search. Picks today's best direct-hire leads,
finds each company's founder / CEO / owner with Apify, and sends a ranked
"Outreach" tab to your Google Sheet with ready-to-send LinkedIn messages.

Your LinkedIn account is never used. You only edit the SETTINGS section.
"""
import datetime as dt
import glob
import hashlib
import json
import math
import unicodedata
import os
import re
import time
from urllib.parse import quote

import requests

# ============================ SETTINGS ============================
DAILY_TOTAL = 0                          # 0 = no daily limit: every eligible lead is queued (emails still 22 a day)
MAX_COMPANY_SIZE = 50                    # founder-led companies: 1 to 50 staff (unknown size ranked last)
REGION_MAX_SIZE = {"Sweden": 200}        # Sweden only (from 23 Nov): up to 200 staff, ranked after 1-50


def max_size(l):
    return REGION_MAX_SIZE.get(l.get("region"), MAX_COMPANY_SIZE)
SMALL_COMPANY = 50
WEEKDAYS_ONLY = True                     # Monday to Friday (Pakistan time)
REGION_ORDER = {"USA": 1, "Canada": 2, "UK": 3, "Singapore": 4, "Malaysia": 5, "Australia": 6, "New Zealand": 7,
                "Ireland": 8, "Netherlands": 9, "Germany": 10, "Sweden": 11, "Denmark": 12}   # regions are mixed in the ranking
# Role names are labels only: any role that meets the criteria can be pitched (RevOps excluded).
FIXED_FIRST_ROLE = "CRM Automation"
DATA_ROLES = ["AI Automation", "Customer Service", "Bookkeeping", "Performance Marketing", "SEO", "Lead Generation",
              "Social Media", "Content Writing", "Email Marketing", "Design & Video", "Website Support"]
ROLE_RANK = {FIXED_FIRST_ROLE: 1, **{r: i + 2 for i, r in enumerate(DATA_ROLES)}}
ROLES = list(ROLE_RANK)                  # VA, AI Automation, RevOps: never contacted automatically
ROLE_REGIONS = {}                        # every role in every region
GHL_ONLY_FOR_CRM = False                 # CRM Automation = GHL or HubSpot (or other CRM) jobs
APIFY_ACTOR = "harvestapi~linkedin-company-employees"
APIFY_MAX_PEOPLE = 40                    # most people looked up in one pass
# Job boards, job aggregators and "entry level, commission" style posts are never contacted
NOT_EMPLOYER_NAME_WORDS = ["careers", "jobs", "job board", "jobboard", "hiring", "hunter", "recruit",
                           "staffing", "talent", "wiraa", "remotehunter", "jobot", "dice", "ziprecruiter",
                           "abilitylinks", "linkedin", "indeed", "glassdoor", "upwork", "fiverr", "shyftoff", "mediabistro",
                           "jobgether", "town of", "city of", "county", "government", "ministry",
                           "municipality", "university", "school district", "college", "authority",
                           "department", "district", "state of", "commonwealth", "public schools"]
NOT_EMPLOYER_TITLE_WORDS = ["entry level client", "client relations associate", "booking hotels",
                            "travel agent", "brand ambassador", "commission only", "commission-only"]
APIFY_DAILY_BUDGET_USD = 0.15            # whole Apify budget per weekday: Upwork first, the rest for LinkedIn founders
FOUNDER_TITLES = ["Founder", "Co-Founder", "CEO", "Owner", "President", "Managing Director"]
SPECIALISTS = {
    "Lead Generation": "appointment setters and lead generation specialists",
    "Social Media": "social media specialists",
    "Content Writing": "content writers",
    "Email Marketing": "email marketing specialists",
    "Design & Video": "designers and video editors",
    "Website Support": "website specialists (WordPress, Shopify, Webflow)",
    "CRM Automation": "GoHighLevel specialists",
    "Virtual Assistant": "remote support specialists",
    "AI Automation": "AI and automation specialists",
    "Customer Service": "customer support specialists",
    "RevOps": "RevOps and sales operations specialists",
    "Bookkeeping": "experienced remote bookkeepers",
    "Performance Marketing": "performance marketing specialists",
    "SEO": "SEO specialists",
}
# ---------- Email (Phase 2, Step B) ----------
EMAIL_ENABLED = True
EMAIL_START_DATE = "2026-10-13"          # warm-up: week 1 = 10 a day, week 2 = 20, then 30
EMAIL_LOOKUP_MAX = 150                   # companies checked for an email address each day (was 90)
# Email slots go to these regions first (best reply rates), then the rest in ranking order (from 26 Nov)
EMAIL_REGION_FIRST = ["Australia", "Singapore", "UK", "New Zealand", "Ireland", "Sweden"]
SENDER_NAME = "Usama Yousaf"
SENDER_TITLE = "Founder, Vogent Labs"
SIGNATURE = f"{SENDER_NAME}\n{SENDER_TITLE}"   # every email; no website line (better for spam filters)
LINKEDIN_URL = "linkedin.com/in/uxamayousaf"
CALENDLY_URL = "https://calendly.com/vogentlabs"
LINKEDIN_IN_FIRST_EMAIL_AFTER_DAYS = 14   # first email gets the LinkedIn link once warm-up is done
EMAIL_SPECIALISTS = {
    "Lead Generation": "appointment setters and lead generation specialists",
    "Social Media": "social media specialists",
    "Content Writing": "content writers",
    "Email Marketing": "email marketing specialists",
    "Design & Video": "designers and video editors",
    "Website Support": "website specialists (WordPress, Shopify, Webflow)",
    "CRM Automation": "GoHighLevel specialists",
    "Virtual Assistant": "remote support staff",
    "AI Automation": "AI and automation specialists",
    "Customer Service": "customer support specialists",
    "RevOps": "RevOps and sales operations specialists",
    "Bookkeeping": "experienced remote bookkeepers",
    "Performance Marketing": "performance marketing specialists",
    "SEO": "SEO specialists",
}
# ==================================================================

WEBAPP_URL = os.environ["SHEET_WEBAPP_URL"]
TOKEN = os.environ["SHEET_TOKEN"]
APIFY_TOKEN = os.environ.get("APIFY_TOKEN", "").strip()
PKT = dt.timezone(dt.timedelta(hours=5))
WORK_ORDER = {"Remote": 0, "Remote (LinkedIn filter)": 1, "Not confirmed": 1, "Remote (check)": 1, "Remote (mentioned)": 1, "Not stated": 2, "Hybrid": 3, "On-site": 4}
OUTREACH_WORK_TYPES = ["Remote"]   # the post itself says remote (never On-site, Hybrid or unconfirmed)
EMAIL_DAILY = 25                         # new emails per day (best-ranked leads first, any region).
                                         # 22 new + 3 follow-ups each = about 80 sends a day, under the 95 cap
TITLE_RANK = ["founder", "co-founder", "ceo", "chief executive", "owner", "president",
              "managing director", "principal", "partner", "coo", "general manager"]


def norm(s):
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def co_key(name):
    """One company, one row: 'Blueprint Manufacturing Co.' = 'Blueprint Manufacturing',
    'A Full Renovation – Projects' = 'A Full Renovation'."""
    n = re.split(r"\s+[–—|]\s+|\s+-\s+", str(name or ""))[0]
    n = re.sub(r"[,.]?\s+(?:co|company|llc|inc|incorporated|ltd|limited|corp|corporation|group|pllc|lp|llp)\.?$",
               "", n.strip(), flags=re.I)
    return norm(n) or norm(name)


def slug(url):
    m = re.search(r"linkedin\.com/company/([^/?#]+)", str(url or ""))
    return m.group(1).lower() if m else ""


def post(payload):
    """Sends to the Sheet. The Sheet can be slow while it is sending emails (it makes other work wait),
    so it waits up to 6 minutes per try, tries 3 times in total, and never stops the run if the Sheet stays busy.
    (3 tries keep the outreach job inside its 30-minute GitHub limit.)
    Safe to repeat: the Sheet never adds the same company twice."""
    payload["token"] = TOKEN
    text = ""
    for attempt, wait in enumerate([0, 60, 120]):
        if wait:
            print(f"Sheet busy, trying again in {wait}s (try {attempt + 1} of 3)")
            time.sleep(wait)
        try:
            r = requests.post(WEBAPP_URL, json=payload, timeout=360)
            text = r.text
            if r.status_code == 200 and not text.lstrip().startswith("<"):   # an error page starts with "<"
                return text
            print("Sheet answered:", text[:200])
        except Exception as e:
            print("Sheet not reachable:", e)
    print("Sheet did not answer after 3 tries. Rows are kept safe: re-run this job later.")
    return text


# ---------- 1. Load today's leads from the job search ----------
def load_candidates():
    leads = []
    for path in glob.glob("candidates/**/*.json", recursive=True):
        try:
            with open(path) as fh:
                leads.extend(json.load(fh))
        except Exception as e:
            print("Could not read", path, e)
    return leads


ONSITE_OUTREACH = False   # on-site / hybrid jobs at 2-10 staff are no longer queued (they stay on the Leads tab)


def onsite_ask(l):
    """On-site / hybrid job at a company with 1 to 10 staff: worth asking if they would hire remotely."""
    return l.get("work_type") in ("On-site", "Hybrid") and l.get("size_min") is not None and l["size_min"] <= 10


def skip_reason(l):
    """Why a remote lead is not pitched (for the daily Skipped tab)."""
    if not l.get("direct", True):
        return "Agency / recruiter"
    if is_nonprofit(l):
        return "Nonprofit / school / association"
    size_min = l.get("size_min")
    if size_min is not None and size_min > max_size(l):
        return f"More than {max_size(l)} staff ({l.get('size')})"
    if size_min is None and not re.search(r"GHL|HubSpot", str(l.get("priority") or "")) and str(l.get("site") or "") != "indeed":
        return "Company size unknown (no small-business signal)"
    return "Not eligible"


SKIPPED = []


def note_skip(l, reason):
    if l.get("work_type") == "Remote" and len(SKIPPED) < 400:
        SKIPPED.append({"reason": reason, "title": l.get("title", ""), "company": l.get("company", ""),
                        "url": l.get("url", ""), "category": l.get("category", ""), "size": l.get("size", ""),
                        "source": l.get("source", "LinkedIn")})


def job_key(url):
    """One key per job post (its link), so the same job is never pitched twice, even after 45 days."""
    return "JOB|" + hashlib.md5(str(url or "").split("?")[0].rstrip("/").encode()).hexdigest()[:16]


def is_reddit(l):
    return str(l.get("site") or "") == "reddit"


def is_simplyhired(l):
    return str(l.get("site") or "") == "simplyhired"


def eligible(l):
    if is_simplyhired(l):                  # GoHighLevel leads: no size, country or unknown-size limits
        comp, title = str(l.get("company", "")).lower(), str(l.get("title", "")).lower()
        return bool(l.get("work_type") in OUTREACH_WORK_TYPES and l.get("direct", True)
                    and not any(w in comp for w in NOT_EMPLOYER_NAME_WORDS)
                    and not any(w in title for w in NOT_EMPLOYER_TITLE_WORDS)
                    and not is_nonprofit(l)
                    and norm(l.get("company")) not in ("confidential", "confidentialcompany", "stealth", "stealthstartup")
                    and all(str(l.get(k) or "").strip() for k in ("company", "title", "url")))
    if l.get("work_type") not in OUTREACH_WORK_TYPES and not (ONSITE_OUTREACH and onsite_ask(l)):
        return False                       # office jobs only at 1-10 staff companies (asked about remote)
    if l.get("region") not in REGION_ORDER:
        return False
    if l.get("category") in ("RevOps",):
        return False                       # US companies hire RevOps locally
    if l.get("category") == "CRM Automation" and GHL_ONLY_FOR_CRM and "GHL" not in (l.get("priority") or ""):
        return False
    if not l.get("direct", True):
        return False                       # staffing / recruiting / outsourcing: never contacted
    comp, title = str(l.get("company", "")).lower(), str(l.get("title", "")).lower()
    if any(w in comp for w in NOT_EMPLOYER_NAME_WORDS) or any(w in title for w in NOT_EMPLOYER_TITLE_WORDS):
        return False                       # job boards, aggregators, entry-level commission posts
    size_min = l.get("size_min")
    if size_min is not None and size_min > max_size(l):
        return False
    if is_nonprofit(l) or norm(l.get("company")) in ("confidential", "confidentialcompany", "stealth", "stealthstartup"):
        return False                       # nonprofits, associations, credit unions, hidden company names
    if size_min is None and not re.search(r"GHL|HubSpot", str(l.get("priority") or "")) and \
            str(l.get("site") or "") != "indeed":
        return False                       # unknown size: GHL / HubSpot posts, or Indeed (7 Dec; max 20 a day in total)
    return all(str(l.get(k) or "").strip() for k in ("company", "title", "url"))


GROWING = set()                          # companies posting 2+ matching roles today


NONPROFIT_IND = re.compile(r"non-?profit|philanthrop|civic|social organization|government|public policy|"
                           r"religious|fund-?raising|museums?|libraries", re.I)
NONPROFIT_NAME = re.compile(r"\b(foundation|council|association|society|charity|charitable|institute|"
                            r"federation|ministries|church|alliance|credit union|university|college|school|board|"
                            r"asu)\b", re.I)
UNKNOWN_SIZE_MAX = 20                    # unknown-size companies per day, and only with a strong signal


BIG_HEALTH_RE = re.compile(r"\bupmc\b|\bhospitals?\b|medical cent(?:er|re)|health ?(?:care )?system", re.I)


def is_nonprofit(l):
    """Nonprofits and public bodies rarely buy offshore staffing: ranked lower, never removed."""
    site = str(l.get("website") or "").lower()
    if BIG_HEALTH_RE.search(str(l.get("company") or "")):
        return True                        # big hospital systems (UPMC, "... Medical Center"): never pitched
    return bool(NONPROFIT_IND.search(str(l.get("industry") or "")) or NONPROFIT_NAME.search(str(l.get("company") or ""))
                or re.search(r"\.org(?:\.[a-z]{2})?(?:/|$)", site) or re.search(r"\.edu(?:/|$)", site)
                or "linkedin.com/school/" in str(l.get("company_url") or "").lower())


def size_tier(l):
    """1-10 staff first, then 11-20, then 21-50, then 51-200 (Sweden only), unknown size last."""
    size_min, staff = l.get("size_min"), l.get("staff_count")
    if size_min is None:
        return 4
    if size_min <= 10:
        return 0
    if staff is not None and staff <= 20:
        return 1
    return 2 if size_min <= 50 else 3


# Roles that are easiest to staff, in this order. Others only fill the day if these are not enough.
ROLE_PRIORITY = [
    ("GHL / CRM", lambda t, c: c == "CRM Automation" and bool(re.search(
        r"\bcrm\b|hubspot|go\s?high\s?level|highlevel|high level|\bghl\b|lead\s?connector|funnel|"
        r"marketing automation", t, re.I))),
    ("Tech", None),                                    # developers, QA, DevOps, data, AI (checked in role_tier)
    ("Automation (Zapier, Make, n8n)", None),           # checked in role_tier (needs the job post too)
    ("Klaviyo Email Marketing", None),
    ("Amazon PPC", None),
    ("SDR", lambda t, c: bool(re.search(r"sales development|\bsdr\b|\bbdr\b|business development rep", t, re.I))),
    ("SEO", lambda t, c: bool(re.search(r"\bseo\b|search engine", t, re.I))),
    ("Performance Marketer", lambda t, c: bool(re.search(r"performance market|paid (?:media|search|social|ads)|"
                                                     r"\bppc\b|media buyer|google ads|meta ads|facebook ads", t, re.I))),
    ("WordPress Developer", lambda t, c: bool(re.search(r"wordpress", t, re.I))),
    ("Content & Graphics", lambda t, c: bool(re.search(r"graphic|content creator|content designer|visual designer",
                                                       t, re.I))),
    ("Executive Assistant", lambda t, c: bool(re.search(r"executive assistant|virtual assistant|personal assistant|"
                                                        r"\bea\b|\bva\b", t, re.I))),
]


TECH_ROLE_RE = re.compile(r"developer|engineer|programmer|full[- ]?stack|front[- ]?end|back[- ]?end|devops|\bqa\b|"
                          r"\bsdet\b|\btester\b|data (?:analyst|engineer|scientist)|machine learning|\bml\b|"
                          r"site reliability|\bsre\b|\bbi developer|power bi", re.I)


def is_tech_role(title):
    return bool(TECH_ROLE_RE.search(str(title or "")))


def role_tier(l):
    t, c = str(l.get("title") or ""), str(l.get("category") or "")
    if re.search(r"GHL|HubSpot", str(l.get("priority") or "")):
        return 0                                       # the post names GoHighLevel or HubSpot: top, whatever the title
    d = t + " " + str(l.get("desc") or "")
    names = [n for n, _ in ROLE_PRIORITY]
    if is_tech_role(t):
        return names.index("Tech")                     # tech roles come right after GHL / CRM
    if re.search(r"automation|zapier|n8n|make\.com|integromat|workflow|integration|no-?code", t, re.I) and \
            re.search(r"zapier|\bn8n\b|make\.com|integromat", d, re.I):
        return names.index("Automation (Zapier, Make, n8n)")
    if re.search(r"klaviyo|email|retention|lifecycle|\bcrm\b", t, re.I) and re.search(r"klaviyo", d, re.I):
        return names.index("Klaviyo Email Marketing")
    if re.search(r"amazon", t, re.I) and not re.search(r"\baws\b|web services", t, re.I) and \
            re.search(r"\bppc\b|\bads\b|advertis|sponsored", d, re.I):
        return names.index("Amazon PPC")
    for i, (_, test) in enumerate(ROLE_PRIORITY):
        if test and test(t, c):
            return i
    return len(ROLE_PRIORITY)                          # any other qualifying remote role: only to fill the day


def rank_key(l):
    """Best first: role priority (your list), then smallest companies, then 'open worldwide', GoHighLevel, newest."""
    try:
        newest = -dt.date.fromisoformat(str(l.get("posted"))[:10]).toordinal()
    except ValueError:
        newest = 0
    ghl = 0 if "GHL" in str(l.get("priority") or "") else 1
    tier = role_tier(l)
    if l.get("region") == "Sweden" and is_tech_role(l.get("title")) and tier == [n for n, _ in ROLE_PRIORITY].index("Tech"):
        tier = 0.5                                     # Sweden tech: right after GHL / CRM, ahead of other tech (23 Nov)
    return (tier, 1 if onsite_ask(l) else 0, size_tier(l), 0 if l.get("worldwide") else 1, ghl, newest)


# ---------- 2. Find decision makers with Apify ----------
def apify_run(body, cost_cap):
    return apify_run_actor(APIFY_ACTOR, body, cost_cap)


def apify_run_actor(actor, body, cost_cap):
    base = "https://api.apify.com/v2"
    run = requests.post(f"{base}/acts/{actor}/runs",
                        params={"token": APIFY_TOKEN, "maxTotalChargeUsd": round(cost_cap, 2)},
                        json=body, timeout=60).json()["data"]
    run_id, dataset = run["id"], run["defaultDatasetId"]
    status = ""
    for _ in range(90):                                   # wait up to ~15 minutes
        time.sleep(10)
        status = requests.get(f"{base}/actor-runs/{run_id}", params={"token": APIFY_TOKEN},
                              timeout=30).json()["data"]["status"]
        if status in ("SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"):
            break
    print("Apify run status:", status)
    items = requests.get(f"{base}/datasets/{dataset}/items",
                         params={"token": APIFY_TOKEN, "clean": "true"}, timeout=60).json()
    return items if isinstance(items, list) else []


def apify_people(company_urls, second_pass=False, budget=APIFY_DAILY_BUDGET_USD):
    """Pass 1: senior people (CXO, Owner / Partner). Pass 2: founder-type job titles for the misses."""
    if not APIFY_TOKEN or not company_urls or budget < 0.06:
        return []
    max_people = int((budget - 0.02) / 0.004)             # $0.02 start + about $0.004 per person
    body = {
        "companies": company_urls,
        "companyBatchMode": "all_at_once",
        "profileScraperMode": "Short ($4 per 1k)",
        "maxItems": max(5, min(max_people, 2 * len(company_urls), APIFY_MAX_PEOPLE)),
    }
    if second_pass:
        body["jobTitles"] = FOUNDER_TITLES
    else:
        body["seniorityLevelIds"] = ["310", "320"]        # CXO, Owner / Partner
    try:
        return apify_run(body, budget)
    except Exception as e:
        print("Apify lookup failed:", e)
        return []


def clean_name(n):
    n = re.sub(r"\(.*?\)|\[.*?\]", "", str(n or ""))          # "(Let's connect)" etc.
    n = n.split(",")[0]                                          # ", MBA" / ", CPA"
    n = re.sub(r"[^\w\s.'-]", "", n, flags=re.UNICODE)           # emojis and symbols
    return re.sub(r"\s+", " ", n).strip()


def person_info(item):
    first = clean_name(item.get("firstName"))
    last = clean_name(item.get("lastName"))
    name = (first + " " + last).strip() or clean_name(item.get("fullName") or item.get("name"))
    url = item.get("linkedinUrl") or item.get("profileUrl") or item.get("linkedInUrl") or item.get("url") or ""
    title = str(item.get("headline") or "")
    comp_url, comp_name = "", ""
    positions = item.get("currentPosition") or item.get("currentPositions") or item.get("experience") or []
    if isinstance(positions, dict):
        positions = [positions]
    if positions and isinstance(positions[0], dict):
        p = positions[0]
        title = p.get("position") or p.get("title") or title
        comp_url = p.get("companyLinkedinUrl") or p.get("companyUrl") or p.get("companyLinkedInUrl") or ""
        comp_name = p.get("companyName") or p.get("company") or ""
    return {"first": first or name.split(" ")[0] if name else "", "name": name, "url": url,
            "title": str(title).strip(), "comp_slug": slug(comp_url), "comp_name": norm(comp_name)}


def title_score(title):
    t = title.lower()
    for i, word in enumerate(TITLE_RANK):
        if word in t:
            return i
    return len(TITLE_RANK)


def match_people(targets, items):
    people = [person_info(i) for i in items if isinstance(i, dict)]
    people = [p for p in people if p["name"] and p["url"]]
    best = {}
    for t in targets:
        t_slug, t_name = slug(t["company_url"]), norm(t["company"])
        cands = [p for p in people if (t_slug and p["comp_slug"] == t_slug)
                 or (t_name and p["comp_name"] and (p["comp_name"] == t_name
                     or t_name in p["comp_name"] or p["comp_name"] in t_name))]
        if cands:
            best[t["company"]] = sorted(cands, key=lambda p: title_score(p["title"]))[0]
    return best


# ---------- 2b. Free founder lookup (no Apify, no LinkedIn login) ----------
FOUNDER_WORDS = ["founder", "co-founder", "ceo", "chief executive", "owner", "president",
                 "managing director", "principal", "partner"]


def ddg_search(query):
    """Public web search (DuckDuckGo). Returns [(url, title)]."""
    from urllib.parse import parse_qs, unquote, urlparse
    try:
        r = requests.get("https://html.duckduckgo.com/html/", params={"q": query}, headers=UA, timeout=20)
        out = []
        for href, title in re.findall(r'class="result__a"[^>]*href="([^"]+)"[^>]*>([\s\S]*?)</a>', r.text):
            if "uddg=" in href:
                href = unquote(parse_qs(urlparse(href).query).get("uddg", [""])[0])
            out.append((href, re.sub(r"<[^>]+>", "", title).strip()))
        return out
    except Exception:
        return []
    finally:
        time.sleep(2)


def free_founder(company, people=None):
    """1) the public 'Employees at' box on the company page, 2) a public web search."""
    for name, url, title in (people or []):
        if any(w in title.lower() for w in FOUNDER_WORDS):
            return {"name": clean_name(name), "first": clean_name(name).split(" ")[0], "url": url, "title": title}
    return None                                          # no web search: "Find founder ↗" button instead
    words = [w for w in re.findall(r"[a-z0-9]+", company.lower()) if len(w) > 2][:3]
    for url, title in ddg_search(f'"{company}" founder OR CEO OR owner site:linkedin.com/in'):
        if "linkedin.com/in/" not in url:
            continue
        t = title.lower()
        if not any(w in t for w in FOUNDER_WORDS) or not all(w in t for w in words[:2]):
            continue                                       # must be a founder-type title AT this company
        parts = [x.strip() for x in re.split(r"\s[-|–]\s", title)]
        name = clean_name(parts[0])
        if 2 <= len(name.split()) <= 4:
            return {"name": name, "first": name.split(" ")[0], "url": url.split("?")[0],
                    "title": parts[1] if len(parts) > 1 else ""}
    return None


def linkedin_company_url(company):
    return "https://www.linkedin.com/search/results/companies/?keywords=" + quote(company)


def _old_linkedin_company_url(company):
    for url, title in ddg_search(f'"{company}" site:linkedin.com/company'):
        if "linkedin.com/company/" in url and norm(company)[:8] in norm(title):
            return url.split("?")[0]
    return ""


# ---------- Upwork GHL leads (Apify), named clients only ----------
UPWORK_ENABLED = True
UPWORK_ACTOR = "flash_mage~upwork"
UPWORK_QUERIES = ["GoHighLevel", "HighLevel", "GHL"]   # Upwork: GoHighLevel jobs only
UPWORK_LIMIT = 90                        # newest GHL jobs checked per day (11 Dec: was 45; about $0.30)
UPWORK_COST_CAP_USD = 0.30
RECONTACT_DAYS = 45                      # from 27 Nov: a company that posts a NEW job 45+ days after we contacted it
                                         # can be contacted again (never after a reply, opt-out or bounce)
UPWORK_RECONTACT_DAYS = 30               # a past Upwork client posting a NEW GHL job after 30+ days is contacted again
FOUNDER_LOOKUP = False                   # paid founder search off: you find founders on LinkedIn ("Find founder" link)
GHL_SKILLS = [("funnels", ["funnel"]), ("workflows", ["workflow", "automation"]), ("pipelines", ["pipeline"]),
              ("SMS follow-ups", ["sms", "text follow"]), ("email campaigns", ["email marketing", "email campaign",
              "email sequence", "newsletter"]), ("calendars", ["calendar", "appointment"]),
              ("landing pages", ["landing page"]), ("integrations", ["zapier", "make.com", "webhook", "api"]),
              ("A2P setup", ["a2p", "10dlc"]), ("lead follow-up", ["lead follow", "follow-up", "nurture"]),
              ("CRM management", ["crm"])]
NOT_A_NAME = {"growth", "digital", "email", "content", "performance", "social", "affiliate", "b2b", "paid",
              "inbound", "outbound", "real", "full", "part", "senior", "junior", "new", "local", "online", "sales",
              "lead", "funnel", "automation", "marketing", "seo", "ai", "virtual", "executive", "medical", "custom",
              "we", "i", "our", "this", "the", "you", "your", "gohighlevel", "highlevel", "ghl", "upwork",
              "meta", "google", "facebook", "zapier", "make", "hubspot", "crm", "looking", "about", "company",
              "seeking", "hiring", "remote", "ideal", "responsibilities", "requirements", "us", "it", "they"}


def get_path(d, path, default=None):
    for k in path.split("."):
        if not isinstance(d, dict):
            return default
        d = d.get(k)
    return default if d is None else d


GENERIC_WORDS = set("""a an and the of for to in on at by with we us our you your i me my they it this that these
there here who what when where why how very important short below above overview job role position title
looking hiring seeking need needed help about company business team operations marketing sales growth
digital assistant manager specialist expert support services service solutions systems group agency media
labs studio partners consulting holdings llc inc ltd co founder owner ceo real estate remote full part time
long term ongoing new local online virtual executive medical custom lead leads funnel automation ai seo
summary description responsibilities requirements qualifications benefits compensation details project
apply application proposal note please thank thanks hello hi welcome intro introduction background mission
key what's we're you'll we've it's let's value values vision culture story offer stack full-stack
who what why how""".split())


# Phrases and product names that look like company names but are not the client
NOT_A_COMPANY_RE = re.compile(r"account[- ]based|looker|google|microsoft|hubspot|salesforce|highlevel|"
                              r"zapier|monday|notion|shopify|wordpress|linkedin|facebook|meta ads|tiktok|amazon|"
                              r"apple|canva|slack|openai|chatgpt|claude", re.I)


# Software tools a job post mentions ("we use Reply.io") are never the client
TOOL_NAMES = {"reply", "instantly", "apollo", "smartlead", "lemlist", "clay", "outreach", "salesloft", "pipedrive",
              "zoho", "keap", "clickfunnels", "kajabi", "activecampaign", "mailchimp", "klaviyo", "twilio", "calendly",
              "airtable", "clickup", "asana", "trello", "intercom", "gong", "vapi", "retell", "bland", "n8n", "lindy",
              "close", "woodpecker", "lemlist", "seamless", "zoominfo", "phantombuster", "expandi", "dripify",
              "waalaxy", "heyreach", "manychat", "systeme", "stripe", "quickbooks", "xero", "gusto", "jobber",
              "servicetitan", "housecall pro", "podium", "birdeye", "yext", "semrush", "ahrefs", "webflow", "wix",
              "squarespace", "figma", "loom", "zoom", "gmail", "outlook", "chatgpt", "gemini", "perplexity"}
# Industry words: a "name" made only of these is a description ("Residential Construction & Remodeling")
INDUSTRY_WORDS = set("""residential commercial construction remodeling remodel renovation roofing plumbing hvac
electrical landscaping cleaning janitorial insurance financial finance health healthcare wellness dental legal law
realty property properties mortgage home homes ecommerce e-commerce software tech technology design web creative
coaching education travel restaurant fitness beauty salon spa auto automotive logistics transportation
manufacturing dealership medspa med clinic practice chiropractic therapy physical solar energy pest control
moving storage painting flooring kitchen bath remodelers builders building contractors contracting""".split())


NOT_A_NAME_START = {"build", "building", "create", "develop", "design", "launch", "manage", "grow", "scale", "run",
                    "help", "head", "director", "chief", "vp", "setup", "set", "hire", "hiring", "need", "join", "path",
                    "become", "drive", "generate", "implement", "optimize", "own", "lead", "senior", "looking"}


def upwork_job_key(url):
    """One key per Upwork job (the ~0123... id in its link)."""
    m = re.search(r"~(\w+)", str(url or ""))
    return "upjob" + (m.group(1).lower() if m else norm(url))


def client_name(desc, title=""):
    """Only returns a name the job post itself states, and only if it looks like a real company name.
    Never a heading that starts with a verb or job word ('Build AI-Powered ... Systems', 'Head of Marketing')
    and never words taken from the job title."""
    pats = [
        r"(?im)^\s*company\s*:\s*([A-Z][^\n]{1,50})$",
        r"(?m)^\s*About\s+([A-Z][\w&'.-]*(?:\s+[A-Z&][\w&'.-]*){0,4})\s*$",
        r"\b([A-Z][\w&'.-]*(?:\s+(?:[A-Z&][\w&'.-]*|of|and)){0,4}\s+(?:LLC|Inc\.?|Ltd\.?|Co\.|Group|Solutions|"
        r"Systems|Agency|Media|Marketing(?: AI)?|Realty|Remodeling|Labs|Wellness|Partners|Holdings|Consulting|Studio))\b",
        r"(?m)(?:^|[.!?]\s+)([A-Z][\w&'.-]*(?:\s+(?:[A-Z&][\w&'.-]*|of|and)){0,4})\s+(?:is|are|seeks|helps|"
        r"connects|has been|specializes|was founded)\b",
    ]
    for p in pats:
        for m in re.finditer(p, desc):
            name = re.sub(r"\s+", " ", m.group(1)).strip(" .,:")
            first = name.split(" ")[0].lower()
            if first in NOT_A_NAME or len(name) < 3 or name.lower() in NOT_A_NAME or NOT_A_COMPANY_RE.search(name):
                continue
            if first in NOT_A_NAME_START or (title and name.lower() in str(title).lower()):
                continue
            if re.sub(r"\.(?:io|com|ai|co|app)$", "", name.lower()).strip() in TOOL_NAMES:
                continue                                   # a software tool the post mentions
            words_only = [t.lower().strip("'’&.,") for t in re.split(r"[\s-]+", name) if t.strip("&")]
            if words_only and all(t in INDUSTRY_WORDS or t in GENERIC_WORDS for t in words_only):
                continue                                   # a business type, not a name
            tokens = [t.lower().strip("'’&.,") for t in re.split(r"[\s-]+", name)]
            if tokens and tokens[0] in GENERIC_WORDS:
                continue                                   # "What We Value We", "Our Team" ...
            distinctive = [t for t in tokens if t and t not in GENERIC_WORDS]
            if not distinctive:
                continue                                   # e.g. "Very Important We", "There", "Below"
            confirmed = (p == pats[0] or p == pats[2] or
                         len(re.findall(re.escape(name.split(" ")[0]), desc)) >= 2)
            if confirmed:
                return name
    return ""


# Domains that never identify the client (tools, social sites, mail providers)
NOT_CLIENT_DOMAINS = re.compile(r"monday|hunter|smartlead|instantly|lemlist|clay|asana|clickup|trello|atlassian|jira|"
                                r"salesforce|pipedrive|intercom|mailchimp|klaviyo|semrush|ahrefs|looker|quickbooks|xero|"
                                r"gusto|docusign|calendly|zendesk|freshdesk|gorgias|aircall|ringcentral|twilio|"
                                r"upwork|gohighlevel|highlevel|leadconnector|msgsndr|hubspot|google|youtube|youtu\.be|"
                                r"loom|calendly|facebook|fb\.com|instagram|linkedin|twitter|x\.com|tiktok|zapier|"
                                r"make\.com|gmail|yahoo|outlook|hotmail|icloud|bit\.ly|tinyurl|canva|notion|figma|"
                                r"dropbox|wix|squarespace|shopify\.com|wordpress\.(?:com|org)|godaddy|clickfunnels|"
                                r"kajabi|stripe|paypal|slack|zoom|example|apple\.com|microsoft|amazon|github|airtable|"
                                r"typeform|jotform|vimeo|medium\.com|trustpilot|yelp|apollo\.io|n8n|openai|chatgpt", re.I)


def client_from_domain(desc):
    """Anonymous posts often still show the client's own website or email: 'see acme-roofing.com'.
    Returns (company name, website) or ('', '')."""
    for m in re.finditer(r"(?:https?://)?(?:www\.)?([a-z0-9][a-z0-9-]{1,40}\.(?:com|co|io|net|org|us|ai|agency|"
                         r"marketing|biz|pro|app|health|law|realty|homes))\b(?![.@\w])", desc, re.I):
        dom = m.group(1).lower()
        if NOT_CLIENT_DOMAINS.search(dom):
            continue
        before = desc[max(0, m.start() - 60):m.start()].lower()
        if re.search(r"\b(?:use|using|used|uses|tools?|platforms?|software|like|via|with|in|on|familiar|experience|"
                     r"knowledge|proficien|stack|integrat)\W*(?:\w+\W+){0,3}$", before) and \
                not re.search(r"\b(?:our|my|visit|website|site|check out|about us|learn more|see)\b", before):
            continue                       # a tool they use, not the client's own website
        stem = dom.rsplit(".", 1)[0]
        name = " ".join(w.capitalize() for w in re.split(r"[-_]", stem) if w)
        if len(stem) >= 3 and name.lower() not in NOT_A_NAME:
            return name, "https://" + dom
    for m in re.finditer(r"\b[\w.+-]+@([a-z0-9-]{2,40}\.(?:com|co|io|net|org|us|ai|agency))\b", desc, re.I):
        dom = m.group(1).lower()
        if not NOT_CLIENT_DOMAINS.search(dom):
            stem = dom.rsplit(".", 1)[0]
            return " ".join(w.capitalize() for w in re.split(r"[-_]", stem) if w), "https://" + dom
    return "", ""


def proposal_keyword(desc):
    """Many posts say 'Start your proposal with the word X'. We put X first, as asked."""
    m = re.search(r"(?i)(?:start|begin)\s+(?:your|the)\s+(?:proposal|application|cover letter|response)[^.\n]{0,30}?"
                  r"(?:with|using)\s+(?:(?:the\s+)?(?:word|words|phrase)s?)?\s*:?\s*([\s\S]{0,70})", desc)
    if not m:
        return ""
    tail = m.group(1)
    q = re.search(r"[\"“'‘]\s*([^\"”'’\n]{2,50}?)\s*[.,!]?\s*[\"”'’]", tail)
    if q:
        return q.group(1).strip(" .,")
    caps = re.match(r"\s*([A-Z][A-Z0-9' ]{1,40}[A-Z0-9])\b", tail)
    return caps.group(1).strip() if caps else ""


def commission_heavy(desc):
    d = desc.lower()
    return "commission" in d and bool(re.search(r"commission[- ]only|base pay|\$\s?[1-9](?:\.\d+)?\s*/\s*h(?:ou)?r|"
                                                  r"\$\s?\d{2,3}\s*/\s*month base", d))


UPWORK_STATS = {"checked": 0, "named": 0, "new": 0}
UPWORK_HIDDEN = []       # 11 Dec: real GHL jobs not queued (no client name ...), shown on the Leads tab with the reason
UPWORK_COUNTRY = {"United States": "USA", "USA": "USA", "Canada": "Canada", "United Kingdom": "UK", "UK": "UK",
                  "Australia": "Australia", "New Zealand": "New Zealand", "Ireland": "Ireland", "Singapore": "Singapore",
                  "Malaysia": "Malaysia", "Netherlands": "Netherlands", "Germany": "Germany", "Sweden": "Sweden",
                  "Denmark": "Denmark"}


def upwork_skill_tags(it):
    """The job's skills list (Upwork 'skills' chips), wherever the scraper puts them."""
    out = []
    def walk(x, key=""):
        if isinstance(x, dict):
            for k, v in x.items():
                if k in ("prefLabel", "name", "label") and isinstance(v, str) and "skill" in key.lower():
                    out.append(v)
                walk(v, k if "skill" in k.lower() else key)
        elif isinstance(x, list):
            for v in x:
                walk(v, key)
        elif isinstance(x, str) and "skill" in key.lower():
            out.append(x)
    walk(it)
    return out


def upwork_hidden_leads():
    """Leads-tab rows for real GHL Upwork jobs that were not queued, so nothing is hidden (11 Dec)."""
    out, seen = [], set()
    for h in UPWORK_HIDDEN:
        key = upwork_job_key(h["url"])
        if key in seen:
            continue
        seen.add(key)
        out.append({"id": "UPHIDE|" + key, "title": h["title"], "url": h["url"], "company": "Upwork client",
                    "company_url": h["url"], "priority": "⭐ GHL", "source": "Upwork", "region": h["region"],
                    "size": "Unknown", "role": "GoHighLevel", "no_messages": True, "category": "CRM Automation",
                    "work_type": "Remote", "skills": "", "notes": "Not queued: Upwork, " + h["reason"]})
    return out


def upwork_link(it):
    """The job's Upwork link. Some results come without one: then an Upwork search for that exact title,
    so the row is never dropped by the Sheet (it needs a link)."""
    link = str(it.get("link") or it.get("url") or "")
    if link.startswith("http"):
        return link
    cipher = str(it.get("ciphertext") or get_path(it, "data.opening.ciphertext", "") or "")
    if cipher:
        return "https://www.upwork.com/jobs/" + (cipher if cipher.startswith("~") else "~" + cipher)
    return "https://www.upwork.com/nx/search/jobs/?q=" + requests.utils.quote(str(it.get("title") or "GoHighLevel"))


def upwork_leads(today, start_rank):
    if not (UPWORK_ENABLED and APIFY_TOKEN):
        return []
    # 11 Dec: any client country (was US / Canada only). Still hourly, ongoing jobs only.
    body = {"query": UPWORK_QUERIES, "limit": UPWORK_LIMIT, "sort": "newest", "hourly": True, "fixed": False,
            "project_length": ["ongoing"]}
    try:
        items = apify_run_actor(UPWORK_ACTOR, body, UPWORK_COST_CAP_USD)
    except Exception as e:
        print("Upwork lookup failed:", e)
        return []
    leads, seen = [], set()
    drop = {"no_name": 0, "not_verified": 0, "not_us": 0, "commission": 0, "big": 0, "duplicate": 0}
    for it in items:
        desc = str(get_path(it, "data.opening.description", "") or "")
        country = str(get_path(it, "buyer.location.country", "") or "")
        region = UPWORK_COUNTRY.get(country, country) or "Unknown"     # 11 Dec: every country
        size = get_path(it, "buyer.company.profile.size")
        spent = get_path(it, "buyer.stats.totalCharges.amount", 0) or 0
        verified = get_path(it, "buyer.isPaymentMethodVerified", True)
        if not UPWORK_GHL_RE.search(str(it.get("title") or "") + " " + desc + " " + " ".join(upwork_skill_tags(it))):
            drop["not_ghl"] = drop.get("not_ghl", 0) + 1
            continue                     # Upwork: GoHighLevel jobs only (11 Dec: title, the WHOLE post or its skills list)
        title = str(it.get("title") or "")
        hidden = lambda why: UPWORK_HIDDEN.append({"title": title or "GoHighLevel job", "url": upwork_link(it),
                                                   "region": region, "reason": why, "desc": desc})
        if not verified:
            drop["not_verified"] += 1
            hidden("payment method not verified")
            continue                     # payment method verified (new clients with $0 spent are fine)
        name, website = client_name(desc, it.get("title") or ""), ""
        if not name:
            name, website = client_from_domain(desc)       # website or email domain in the post
        # Senior / Lead / Manager titles are allowed on Upwork (remote by nature)
        if not (desc and name):
            drop["no_name"] += 1
            hidden("client name not in the post")
            continue                                       # we can only reach clients we can name
        if commission_heavy(desc):
            drop["commission"] += 1
            hidden("commission-heavy pay")
            continue
        if not CRM_UPWORK_TITLE.search(title) and re.search(
                r"\b(?:senior|sr\.?|lead|head|director|vp|chief|principal|manager|strategist|\bgm\b|"
                r"general manager|account executive|sales rep|sales representative|fractional)\b", title, re.I):
            drop["wrong_role"] = drop.get("wrong_role", 0) + 1
            hidden("senior / sales title")
            continue                       # non-GHL Upwork jobs follow the same title rules as LinkedIn
        if isinstance(size, (int, float)) and size > MAX_COMPANY_SIZE:
            drop["big"] += 1
            hidden(f"company too big ({int(size)} staff)")
            continue
        if norm(name) in seen:
            drop["duplicate"] += 1
            continue
        seen.add(norm(name))
        d = desc.lower()
        skills = [n for n, words in GHL_SKILLS if any(w in d for w in words)][:3]
        leads.append({"company": name, "region": region, "size": str(int(size)) if isinstance(size, (int, float)) else "Unknown",
                      "title": str(it.get("title") or "GoHighLevel role"), "url": upwork_link(it),
                      "skills": skills, "keyword": proposal_keyword(desc), "desc": desc, "website": website})
    print(f"Upwork: {len(items)} GHL jobs checked, {len(leads)} with a named client", drop)
    UPWORK_STATS.update({"checked": len(items), "named": len(leads), **drop})
    return leads


# ---------- {Years}: the experience a job post asks for ("3+ years"), or "" ----------
_NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}
_YEARS_RE = re.compile(
    r"(?:(?:at least|minimum(?: of)?|min\.?|over|more than)\s+)?"
    r"\b(\d{1,2}|one|two|three|four|five|six|seven|eight)\s*(?:\+|plus)?\s*"
    r"(?:(?:-|to|\u2013)\s*\d{1,2}\s*\+?\s*)?(?:years?|yrs?)\b(?:\s*\+)?([^.;\n]{0,70})", re.I)


def extract_years(text):
    """'3+ years', '3-5 years', 'at least 2 years', 'two years' of EXPERIENCE -> '3+ years'.
    Nothing found, 0 years or more than 8 years -> '' (the message then says 'experienced in')."""
    for m in _YEARS_RE.finditer(str(text or "")):
        tail = m.group(2).lower()
        before = str(text)[max(0, m.start() - 40):m.start()].lower()
        if not re.search(r"experience|\bexp\b|background|track record|working (?:in|with|as)|hands-on|in (?:a|an) ",
                         tail + " " + before):
            continue                       # "10 years in business", "a 2-year contract" are not experience
        if re.search(r"in business|founded|old\b|of age|warranty|contract|guarantee|history", tail):
            continue
        n = m.group(1).lower()
        n = _NUM_WORDS.get(n, None) if not n.isdigit() else int(n)
        if not n or n > 8:
            return ""
        return f"{n}+ years"
    return ""


def upwork_proposal(lead, first):
    skills = lead["skills"] or ["your GoHighLevel setup"]
    s_txt = skills[0] if len(skills) == 1 else ", ".join(skills[:-1]) + " and " + skills[-1]
    top = f"{lead['keyword']}\n\n" if lead["keyword"] else ""
    hi = f"Hi {first}," if first else "Hi there,"
    return (f"{top}{hi}\n\nYou need someone to own {s_txt} in GoHighLevel long term, and that is exactly the "
            f"work our GHL specialists do every day.\n\nI'm Usama, founder of Vogent Labs. We place dedicated "
            f"GoHighLevel specialists who join your team in days, not weeks, and stay with you long term, at a much "
            f"lower cost than a local hire. We handle everything on our side, so it stays hassle free for you.\n\n"
            f"Quick question so I can match the right person: what is the one thing this hire must get right in the "
            f"first 30 days?\n\nUsama")


UPWORK_GHL_RE = re.compile(r"go\s?high\s?level|\bhigh\s?level\b|\bghl\b|lead\s?connector", re.I)
CRM_UPWORK_TITLE = re.compile(r"go\s?high\s?level|high\s?level|\bghl\b|hubspot|\bcrm\b|funnel|automation|"
                              r"zapier|workflow|lead\s?connector|snapshot|saas mode", re.I)


def upwork_role_messages(lead, first):
    """Upwork jobs that are not GHL / HubSpot roles (an SDR, a VA...): the normal LinkedIn sequence for the real role."""
    title = re.split(r"\s+[–—|-]\s+|\s*\(|,|:", str(lead.get("title") or ""))[0].strip() or "open role"
    t = title.lower()
    cat = ("Lead Generation" if re.search(r"sales development|\bsdr\b|\bbdr\b|appointment|setter|lead gen", t) else
           "Virtual Assistant" if re.search(r"assistant|\bva\b|admin", t) else
           "SEO" if "seo" in t else "Performance Marketing" if re.search(r"ads|media buyer|ppc|marketing", t) else
           "Website Support" if re.search(r"wordpress|developer|website", t) else
           "Design & Video" if re.search(r"design|graphic|video", t) else "Customer Service")
    l = {"company": lead["company"], "role": title, "category": cat, "skills": ""}
    role, company = msg_role(l), clean_company(lead["company"])
    f = fix_case(first)
    note = (f"Hi {f}, " if f else "Hi, ") + (f"noticed {company} is hiring for {article(role)}. Curious, have you found "
                                             f"the right person out of the applicants yet, or still going through them? "
                                             f"Thought it'd be good to connect!")
    if len(note) > 300:
        note = note[:297].rsplit(" ", 1)[0] + "..."
    return [note] + linkedin_messages(l, first)


def upwork_b(lead, first):
    """Version B for an Upwork client (contacted on LinkedIn / email). GHL / HubSpot jobs: '{Tool} Specialist'."""
    d = str(lead.get("desc") or "") + " " + str(lead.get("title") or "")
    if CRM_UPWORK_TITLE.search(str(lead.get("title") or "")):
        tool = "HubSpot" if re.search(r"hubspot", d, re.I) and not re.search(r"high\s?level|\bghl\b", d, re.I) \
            else "GoHighLevel"
        role = f"{tool} Specialist"
        skills = b_skills({"skills": [tool] + [x for x in lead.get("skills") or [] if x]})
    else:
        role = re.split(r"\s+[\u2013\u2014|-]\s+|\s*\(|,|:", str(lead.get("title") or ""))[0].strip() or "open role"
        role = msg_role({"role": role, "title": role, "category": ""})
        skills = b_skills({"skills": lead.get("skills") or []})
    if not skills:
        return None
    return b_linkedin({"company": lead["company"], "region": lead.get("region"), "desc": lead.get("desc")},
                      first, role=role, skills=skills)


def upwork_messages(lead, first):
    """Upwork clients are contacted on LinkedIn, so they get the same sequence as LinkedIn rows,
    written for GoHighLevel: connection note, DM after accept, follow-up 1, follow-up 2."""
    first = fix_case(first)
    company = clean_company(lead["company"])
    d = str(lead.get("desc") or "") + " " + str(lead.get("title") or "")
    tool = "HubSpot" if re.search(r"hubspot", d, re.I) and not re.search(r"high\s?level|\bghl\b", d, re.I) else "GoHighLevel"
    skills = [x for x in lead.get("skills") or [] if x]
    note = (f"Hi {first}, " if first else "Hi, ") + (
        f"noticed {company} is hiring for {tool} help. Curious, have you found the right person out of the "
        f"applicants yet, or still going through them? Thought it'd be good to connect!")
    if len(note) > 300:
        note = note[:297].rsplit(" ", 1)[0] + "..."
    sk = join_skills(skills[:3])
    who = (f"We work with remote professionals experienced in {join_skills([tool] + skills[:2])}, and there's no "
           f"upfront fee: you only pay once your hire starts." if sk
           else f"We work with remote {tool} specialists who do this work every day, and there's no upfront fee: "
                f"you only pay once your hire starts.")
    dm = (f"Thanks for connecting, {first}!" if first else "Thanks for connecting!") + \
        f" Saw your {tool} opening at {company}. {who} Would it help to see a couple of profiles that match your post?"
    hard = (f"finding someone strong in both {tool} and {skills[0]} is not easy" if skills
            else f"finding a strong {tool} specialist is not easy")
    fu1 = (f"{'Hi ' + first if first else 'Hi'}, {hard}, which is why I reached out. At Vogent Labs, we place dedicated remote "
           f"professionals at a much lower cost than a local hire, and if the person isn't the right fit, we replace "
           f"them free. Happy to share a couple of profiles that match your {tool} post if useful.")
    fu2 = (f"{'Hey ' + first if first else 'Hi'}, checking back on the {tool} opening. If you're still hiring, I can "
           f"send a couple of relevant profiles today, with nothing to pay until your hire starts. Or if it's easier to "
           f"talk it through, you can pick a time here: {CALENDLY_URL}. If you've already filled it, no worries at all!")
    return [note, dm, fu1, fu2]


def upwork_note(lead, first):
    skills = lead["skills"][:2]
    s_txt = " and ".join(skills) if skills else "GoHighLevel"
    hi = f"Hi {first}," if first else "Hi,"
    note = (f"{hi} saw {lead['company']} is looking for GoHighLevel help with {s_txt}. How is the search going "
            f"so far? Would be glad to connect.")
    return note if len(note) <= 300 else note[:297].rsplit(" ", 1)[0] + "..."


# ---------- 3. Messages ----------
def specialists(lead, table):
    if lead.get("category") == "CRM Automation":
        blob = (str(lead.get("priority")) + " " + str(lead.get("title")) + " " + str(lead.get("skills"))).lower()
        if "ghl" in blob or "highlevel" in blob:
            return "GoHighLevel specialists"
        if "hubspot" in blob:
            return "HubSpot specialists"
        return "CRM and automation specialists"
    return table.get(lead.get("category"), "remote specialists")


def article(role):
    first = role.split(" ")[0] if role else ""
    if first.isupper() and len(first) > 1:                 # acronyms: "an SEO", "an SDR", "a CRM"
        return ("an " if first[0] in "AEFHILMNORSX" else "a ") + role
    return ("an " if role[:1].lower() in "aeiou" else "a ") + role



def is_emoji_char(ch):
    """Emojis and picture symbols only; letters and normal punctuation like @ & . stay (same as find_leads.py)."""
    o = ord(ch)
    return unicodedata.category(ch) in ("So", "Cs") or 0xFE00 <= o <= 0xFE0F or o == 0x200D or 0x1F000 <= o <= 0x1FAFF


def fix_case(name):
    """'ALI' or 'ali' -> 'Ali'; names already in normal case stay as they are ('McKenzie')."""
    name = str(name or "").strip()
    if name and (name.isupper() or name.islower()):
        return "-".join(part.capitalize() for part in name.split("-"))
    return name


def clean_company(name):
    """Company name for messages: drops emojis, decorative symbols and Inc / LLC (same as find_leads.py)."""
    out = "".join(ch for ch in str(name or "") if not is_emoji_char(ch))
    out = re.sub(r"\s{2,}", " ", out).strip()
    short = re.sub(r"(?:,?\s+(?:inc|llc|l\.l\.c|ltd|corp|corporation|pllc|llp|lp)\.?)+$", "", out, flags=re.I).strip()
    return short or out or str(name or "").strip()


BARE_ROLE_RE = re.compile(r"^(?:(?:senior|sr\.?|junior|jr\.?)\s+)?(?:manager|specialist|coordinator|assistant|associate|"
                          r"director|executive|consultant|analyst|administrator|officer|representative|designer|"
                          r"developer|engineer|writer|editor|strategist|lead)$", re.I)


def full_role(role, title):
    """A bare word like 'Manager' gets the rest of the title back: 'Manager, Paid Media' -> 'Paid Media Manager'."""
    clean = re.sub(r"^[^\w]+", "", str(title or ""))
    clean = re.sub(r"^(?:remote|hybrid|on-?site)\s*[|:\-\u2013\u2014]\s*", "", clean, flags=re.I)
    if not role or not BARE_ROLE_RE.match(role) or not clean.lower().startswith(role.lower()):
        return role
    rest = re.sub(r"^[\s,:|\-\u2013\u2014]+", "", clean[len(role):])
    rest = re.split(r"\s+[-|\u2013\u2014/]\s+|\s*[|(\[,:]", rest)[0].strip()
    return f"{rest} {role}" if rest and len(rest) <= 40 else role


def msg_role(lead):
    """Short role used in every message. Virtual Assistant roles are never called VA."""
    # The real job title; only "Virtual Assistant" / "VA" titles become "assistant" (never VA in outreach copy)
    if re.search(r"virtual assistant|\bva\b", str(lead.get("role") or lead.get("title") or ""), re.I):
        return "assistant"
    role = str(lead.get("role") or "").strip()
    role = re.sub(r"^(?:(?:remote|hybrid|part[- ]time|full[- ]time|freelance|contract|temporary|temp)\s+)+", "",
                  role, flags=re.I).strip() or role          # also cleans leads found before this change
    role = full_role(role, lead.get("title"))                # "Manager" -> "Paid Media & Acquisition Manager"
    role = keep_role_end(role, 45)                            # keeps "Representative", never ends on "and"
    return role or "open"


def keep_role_end(role, limit=45):
    """Too long: drop words from the START so the role word stays ('Automotive Business Development
    Representative' -> 'Business Development Representative'); otherwise cut at a word break."""
    if len(role) <= limit:
        return role
    m = re.match(r"^(.{3,45}?)\s+(?:and|&)\s+", role)       # "Executive Assistant and Operations Coordinator"
    if m and ROLE_END_RE.search(m.group(1)):
        return m.group(1)                                     # -> "Executive Assistant"
    words = role.split(" ")
    if ROLE_END_RE.search(role):
        while len(words) > 1 and len(" ".join(words)) > limit:
            words.pop(0)
        while len(words) > 1 and words[0].lower() in ("and", "or", "&", "of", "for", "with", "to", "the", "a", "an", "in"):
            words.pop(0)
        out = " ".join(words)
        if len(out) <= limit and ROLE_END_RE.search(out):
            return out
    words = role[:limit].rsplit(" ", 1)[0].split(" ")
    while len(words) > 1 and words[-1].lower() in ("and", "or", "&", "of", "for", "with", "to", "the", "a", "an", "in"):
        words.pop()
    return " ".join(words)


ROLE_END_RE = re.compile(r"(?:specialist|manager|coordinator|assistant|associate|representative|executive|designer|"
                         r"developer|engineer|writer|editor|strategist|analyst|consultant|administrator|officer|"
                         r"setter|buyer|lead|director|accountant|bookkeeper|marketer|agent)s?$", re.I)



# Skills used in messages (the Leads tab keeps the full list as found):
# named tools first (GoHighLevel, QuickBooks...), then specific tasks, vague words last or dropped.
GENERIC_SKILLS = {"research", "scheduling", "social media", "data entry", "workflows", "calendar management",
                  "inbox management", "dashboards"}
# Role-typical skills when a job post has no usable skills (messages only)
DEFAULT_SKILLS = {
    "CRM Automation": ["CRM setup", "automations", "pipeline management"],
    "SEO": ["on-page SEO", "keyword research", "Search Console"],
    "Performance Marketing": ["Google Ads", "Meta Ads", "conversion tracking"],
    "Customer Service": ["ticketing", "live chat", "phone support"],
    "Bookkeeping": ["QuickBooks", "reconciliations", "month-end close"],
    "Lead Generation": ["prospecting", "lead lists", "appointment setting"],
    "Social Media": ["Instagram", "TikTok", "content calendars"],
    "Content Writing": ["blog posts", "SEO writing", "copywriting"],
    "Email Marketing": ["email campaigns", "automated flows", "list segmentation"],
    "Design & Video": ["Photoshop", "Canva", "video editing"],
    "Website Support": ["WordPress", "site updates", "landing pages"],
    "Virtual Assistant": ["calendar management", "inbox management", "travel booking"],
}


# Words that belong to each field, so a Bookkeeper's hook never says "returns and refunds"
SKILL_FIELD = {
    "CRM Automation": r"crm|hubspot|highlevel|ghl|zapier|\bmake\b|automation|workflow|pipeline|funnel|salesforce|"
                      r"zoho|keap|activecampaign|pipedrive|\bsms\b|email",
    "SEO": r"seo|keyword|backlink|link build|search console|ahrefs|semrush|on-page|technical|content|analytics|\bga4\b",
    "Performance Marketing": r"\bads\b|ppc|google|meta|facebook|tiktok|\bga4\b|analytics|conversion|campaign|"
                             r"bidding|roas|\bsem\b|tracking|media",
    "Customer Service": r"support|ticket|zendesk|freshdesk|gorgias|intercom|chat|phone|returns|refunds|order|"
                        r"customer|crm|help|shopify",
    "Bookkeeping": r"quickbooks|xero|invoic|payable|receivable|reconcil|payroll|month-end|financial|ledger|"
                   r"billing|\btax\b|accounting|sage|netsuite|expense|excel",
    "Lead Generation": r"\blead|prospect|apollo|linkedin|sales navigator|cold|outreach|appointment|crm|\blist|email",
    "Social Media": r"social|instagram|tiktok|facebook|linkedin|content|canva|community|reels|\bugc\b|analytics|"
                    r"copywriting|video",
    "Content Writing": r"writ|copy|blog|seo|content|\bedit|proofread|wordpress|newsletter",
    "Email Marketing": r"email|klaviyo|mailchimp|flows|automation|segmentation|newsletter|copy|campaign|hubspot",
    "Design & Video": r"photoshop|illustrator|figma|canva|after effects|premiere|video|motion|design|brand|\b3d\b|"
                      r"blender|landing page|\bui\b|\bux\b|indesign|editing|animation",
    "Website Support": r"wordpress|shopify|webflow|wix|squarespace|html|css|landing page|\bsite\b|elementor|seo|"
                       r"javascript|php",
    "Virtual Assistant": r"calendar|inbox|email|data entry|scheduling|travel|admin|crm|google workspace|excel",
}


# Tech tools (from the job post) used in messages for tech roles
TECH_SKILLS = {"Python", "TypeScript", "JavaScript", "React Native", "React", "Next.js", "Node.js", "Angular", "Vue.js",
               "Django", "Flask", "FastAPI", "Laravel", "PHP", "Ruby on Rails", "Golang", "Java", ".NET", "C#", "Kotlin",
               "Swift", "Flutter", "AWS", "Azure", "GCP", "Docker", "Kubernetes", "Terraform", "CI/CD", "PostgreSQL",
               "MySQL", "MongoDB", "SQL", "GraphQL", "REST APIs", "Selenium", "Cypress", "Playwright", "Jest", "Postman",
               "Power BI", "Tableau", "Snowflake", "dbt", "Spark", "Airflow", "PyTorch", "TensorFlow", "LLMs", "Pandas",
               "Salesforce", "Shopify", "WordPress", "HubSpot", "OpenAI", "APIs and webhooks", "Webflow", "Figma"}
# Role-typical skills are only borrowed when the job title belongs to that field
# (stops "on-page SEO" for an "Investment Banking AI Research Consultant" found by the SEO search)
CAT_TITLE_FIT = {
    "CRM Automation": r"crm|hubspot|high ?level|\bghl\b|automation|funnel|salesforce|zoho|keap|pipeline",
    "SEO": r"\bseo\b|\bsearch\b",
    "Performance Marketing": r"\bads\b|ppc|paid|media buy|performance|\bsem\b|acquisition|growth market",
    "Customer Service": r"customer|support|service|help ?desk|success|client care|client experience|care",
    "Bookkeeping": r"bookkeep|account|finance|payable|receivable|payroll|billing|controller",
    "Lead Generation": r"lead|\bsdr\b|\bbdr\b|sales development|business development|appointment|prospect|outreach",
    "Social Media": r"social|community|content|instagram|tiktok|influencer",
    "Content Writing": r"writ|content|copy|blog|editor",
    "Email Marketing": r"email|klaviyo|retention|lifecycle|newsletter",
    "Design & Video": r"design|graphic|video|motion|creative|editor|animat",
    "Website Support": r"web|wordpress|shopify|site|webflow|landing",
    "Virtual Assistant": r"assistant|admin|secretary|coordinator|operations|office|personal",
}


def title_fits(cat, title):
    rx = CAT_TITLE_FIT.get(cat)
    return True if rx is None else bool(re.search(rx, str(title or ""), re.I))


def skill_list(lead):
    """Skills for messages: the role's own field first (tools first), role-typical skills fill any gap,
    vague words last. The Leads tab keeps the full list as found.
    Tech roles: only the tech tools the post names (none found: the message names no skills)."""
    raw = [x.strip() for x in str(lead.get("skills") or "").split(" · ") if x.strip()]
    if is_tech_role(lead.get("title")):
        tech = [x for x in raw if x in TECH_SKILLS]
        return [x for x in tech if any(ch.isupper() for ch in x)] + [x for x in tech if not any(ch.isupper() for ch in x)]
    cat = lead.get("category")
    fits = title_fits(cat, lead.get("title"))
    field = re.compile(SKILL_FIELD[cat], re.I) if cat in SKILL_FIELD else None
    generic = lambda x: x.lower() in GENERIC_SKILLS
    tools_first = lambda xs: [x for x in xs if any(ch.isupper() for ch in x)] + \
        [x for x in xs if not any(ch.isupper() for ch in x)]
    own = tools_first([x for x in raw if not generic(x) and (field is None or field.search(x))])
    if field is not None and len(own) < 2 and fits:              # top up with role-typical skills, after the post's own
        own += [d for d in DEFAULT_SKILLS.get(cat, []) if d.lower() not in {x.lower() for x in own}]
    if not own:
        own = tools_first([x for x in raw if not generic(x)]) or (list(DEFAULT_SKILLS.get(cat, [])) if fits else []) or \
            [x for x in raw if generic(x)]
    return own


def join_skills(skills):
    if not skills:
        return ""
    return skills[0] if len(skills) == 1 else ", ".join(skills[:-1]) + " and " + skills[-1]


def skill_text(lead):
    return join_skills(skill_list(lead)[:3])


def onsite_dm(lead, first):
    """DM after accept for on-site / hybrid posts at tiny companies."""
    first = fix_case(first)
    role, company = msg_role(lead), clean_company(lead["company"])
    sk = join_skills(skill_list(lead)[:3])
    who = f" We work with remote professionals experienced in {sk}." if sk else ""
    return ((f"Thanks for connecting, {first}!" if first else "Thanks for connecting!") +
            f" Saw your {role} opening at {company}. I know it's listed as {str(lead.get('work_type')).lower()}, "
            f"but would you be open to a remote hire for it? There's no upfront fee: you only pay once your hire "
            f"starts.{who}")


def linkedin_messages(lead, first):
    """DM after accept, Follow-up 1, Follow-up 2 (one universal sequence for every role)."""
    first = fix_case(first)
    role, company = msg_role(lead), clean_company(lead["company"])
    skills = skill_list(lead)
    sk3 = join_skills(skills[:3])
    who = (f"We work with remote professionals experienced in {sk3}, and there's no upfront fee: you only pay once "
           f"your hire starts." if sk3 else "We work with remote professionals who do this kind of work every day, and "
           "there's no upfront fee: you only pay once your hire starts.")
    dm = (f"Thanks for connecting, {first}!" if first else "Thanks for connecting!") + \
        (f" Saw your {role} opening at {company}. {who} Would it help to see a couple of profiles that match "
         f"your post?")
    if len(skills) >= 2:
        hard = f"finding someone strong in both {skills[0]} and {skills[1]} is not easy"
    elif skills:
        hard = f"finding someone really strong in {skills[0]} is not easy"
    else:
        hard = f"finding the right {role} is not easy"
    fu1 = (f"{'Hi ' + first if first else 'Hi'}, {hard}, which is why I reached out. At Vogent Labs, we place dedicated remote "
           f"professionals at a much lower cost than a local hire, and if the person isn't the right fit, we replace "
           f"them free. Happy to share a couple of profiles that match your {role} post if useful.")
    fu2 = (f"{'Hey ' + first if first else 'Hi'}, checking back on the {role} opening. If you're still hiring, I can "
           f"send a couple of relevant profiles today, with nothing to pay until your hire starts. Or if it's easier to "
           f"talk it through, you can pick a time here: {CALENDLY_URL}. If you've already filled it, no worries at all!")
    return [dm, fu1, fu2]


def named_note(note, first):
    first = fix_case(first)
    if first and note.startswith("Hi,"):
        candidate = f"Hi {first}," + note[3:]
        if len(candidate) <= 300:                          # LinkedIn Premium limit
            return candidate
    return note


def founder_search_url(company, company_url=""):
    """Opens the company's own LinkedIn People page; a search only if we have no company page."""
    if slug(company_url):
        return "https://www.linkedin.com/company/" + slug(company_url) + "/people/"
    return ("https://www.linkedin.com/search/results/companies/?keywords=" + quote(company))


# ---------- 4. Email: find a real address on the company's own website (free) ----------
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
BAD_LOCAL = ["noreply", "no-reply", "donotreply", "privacy", "legal", "abuse", "webmaster", "postmaster",
             "delete", "remove", "request", "help", "dataprotection", "dpo", "optout", "opt-out",
             "clerk", "records", "regulatory", "accessibility", "submit",
             "unsubscribe", "billing", "invoice", "accounts", "example", "test", "user", "email", "name",
             "yourname", "press", "media", "dmca", "security", "compliance", "gdpr",
             "enroll", "admission", "orders", "booking", "reservation", "donate", "donation", "membership",
             "members", "events", "bug", "training", "learning", "course", "academy",
             "shareholder", "investor", "affiliate", "partners", "alumni", "claims", "collab", "influencer", "creator"]
# Office-location inboxes (dubai@, london@ ...) belong to another office, not the hiring team (from 30 Nov)
PLACE_LOCAL_RE = re.compile(r"^(?:dubai|uae|london|uk|nyc|newyork|ny|la|sf|toronto|vancouver|sydney|melbourne|brisbane|perth|"
                            r"auckland|singapore|sg|paris|berlin|amsterdam|madrid|lisbon|dublin|manila|india|apac|emea|europe|"
                            r"us|usa|canada|australia|asia|mena|ksa|riyadh|doha|karachi|lahore|mumbai|delhi|bangalore)$", re.I)
BAD_LOCAL_EXACT = {"care", "customercare", "customer.care", "customer-care", "ads", "advertising"}   # exact only, so careers@ still works
BAD_DOMAIN = [".edu", "example.com", "domain.com", "sentry", "wixpress", "godaddy", "squarespace", "wordpress",
              "email.com", "yourdomain", "company.com", "mysite", "schema.org", "w3.org"]
HIRING_LOCAL = ["careers", "career", "jobs", "job", "hr", "hiring", "recruit", "talent", "people", "work",
                "applications", "apply"]
GENERAL_LOCAL = ["hello", "hi", "info", "contact", "team", "office", "admin", "sales", "inquiries",
                 "enquiries", "connect", "mail", "general"]
SKIP_LOCAL_WORDS = ["sales", "ventas", "vendor", "intl", "practice", "partner", "support", "service",
                    "billing", "order", "shop", "store", "press", "media", "marketing", "accounts", "invoice"]
LAST_RESORT_LOCAL = ["support", "help", "care", "service", "customerservice", "orders", "shop", "store"]
DEPARTMENT_WORDS = ["marketing", "art", "design", "creative", "studio", "partners", "partnerships",
                    "business", "newbusiness", "growth", "ops", "operations", "finance", "booking",
                    "bookings", "reservations", "events", "membership", "members", "social", "digital",
                    "web", "dev", "tech", "it", "ask", "enquiry", "inquiry", "questions", "feedback",
                    "contactus", "appointments", "reception", "frontdesk", "staff", "media", "pr",
                    "brand", "content", "projects", "studio", "agency", "accounts", "billing"]
PAGES = ["", "contact", "contact-us", "about", "about-us", "team", "our-team", "careers", "jobs"]
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126 Safari/537.36"}


def root_domain(url):
    host = re.sub(r"^https?://", "", str(url or "")).split("/")[0].lower()
    host = host.split(":")[0]
    return host[4:] if host.startswith("www.") else host


def find_email(website):
    """Returns (email, kind) where kind is personal / hiring / general, or ("", "")."""
    domain = root_domain(website)
    if not domain:
        return "", ""
    base = "https://" + domain
    found = set()
    for page in PAGES:
        try:
            r = requests.get(f"{base}/{page}", headers=UA, timeout=10, allow_redirects=True)
            if r.status_code != 200:
                continue
            html = r.text.replace("[at]", "@").replace("(at)", "@").replace("&#64;", "@")
            for e in EMAIL_RE.findall(html):
                found.add(e.strip(".").lower())
        except Exception:
            continue
        finally:
            time.sleep(0.5)
        if len(found) >= 5:
            break
    good = []
    for e in found:
        local, _, dom = e.partition("@")
        if any(b in local for b in BAD_LOCAL) or local in BAD_LOCAL_EXACT or any(b in dom for b in BAD_DOMAIN) \
                or re.search(r"staffing|recruit|talent", dom) or PLACE_LOCAL_RE.match(local):
            continue
        if re.search(r"\.(png|jpe?g|gif|svg|webp|css|js)$", e) or len(local) > 40:
            continue
        if not (dom.endswith(domain) or domain.endswith(dom)):
            continue                                            # only the company's own domain
        head = re.split(r"[._-]", local)[0]
        if head in ("pr", "press", "media", "news", "foia"):
            continue
        if local in HIRING_LOCAL or any(local.startswith(h) for h in HIRING_LOCAL):
            kind, rank = "hiring", 1
        elif local in GENERAL_LOCAL and local not in ("sales", "admin"):
            kind, rank = "general", 2
        elif any(w in local for w in SKIP_LOCAL_WORDS) or head in DEPARTMENT_WORDS or head in GENERAL_LOCAL:
            continue                                            # sales@, ventas@, vendors@, support@, team.px@ ...
        elif re.fullmatch(r"[a-z]{3,15}(\.[a-z]{2,20})?", local):
            kind, rank = "personal", 0
        else:
            continue
        good.append((rank, e, kind))
    if not good:
        return "", ""
    _, email, kind = sorted(good)[0]
    return email, kind


BLOCKED_DOMAINS = set()                  # bounced or opted-out domains, never emailed again
FREE_MAIL_RE = re.compile(r"gmail|googlemail|yahoo|outlook|hotmail|live\.|msn\.|icloud|aol\.|proton|gmx|zoho\.com|yandex", re.I)
JOB_SITE_DOMAIN_RE = re.compile(r"indeed|linkedin|ziprecruiter|glassdoor|greenhouse|lever\.co|workable|bamboohr|jazzhr|"
                                r"breezy|recruitee|ashby|smartrecruiters|icims|myworkday|upwork|fiverr|simplyhired|"
                                r"recruit|staffing|talent|hiring|jobs?\b", re.I)


def desc_email(desc, company, website=""):
    """An email address written in the job post ('send your CV to jobs@acme.com'). Kept only when it is on the
    company's own domain (its website, or a domain that contains the company name). Free mail, job sites,
    recruiters, no-reply and sales / support inboxes are never used. Returns (email, kind) or ('', '')."""
    site = root_domain(website)
    words = [w for w in re.findall(r"[a-z0-9]+", str(company or "").lower())
             if len(w) >= 4 and w not in ("group", "labs", "media", "agency", "company", "solutions", "services",
                                          "marketing", "digital", "global", "consulting", "studio", "partners")]
    for e in EMAIL_RE.findall(str(desc or "")):
        e = e.strip(".").lower()
        local, _, dom = e.partition("@")
        if FREE_MAIL_RE.search(dom) or JOB_SITE_DOMAIN_RE.search(dom) or any(b in dom for b in BAD_DOMAIN):
            continue
        if any(b in local for b in BAD_LOCAL) or local in BAD_LOCAL_EXACT or len(local) > 40 or PLACE_LOCAL_RE.match(local):
            continue
        head = re.split(r"[._-]", local)[0]
        if any(w in local for w in SKIP_LOCAL_WORDS) and not any(local.startswith(h) for h in HIRING_LOCAL):
            continue                                   # sales@, support@, billing@ ...
        if head in ("pr", "press", "media", "news"):
            continue
        own = (site and (dom.endswith(site) or site.endswith(dom))) or any(w in dom.replace("-", "") for w in words)
        if not own:
            continue
        if dom.split(".")[0] in BLOCKED_DOMAINS or dom in BLOCKED_DOMAINS:
            continue
        kind = "hiring" if (local in HIRING_LOCAL or any(local.startswith(h) for h in HIRING_LOCAL)) else \
            "general" if local in GENERAL_LOCAL else "personal" if re.fullmatch(r"[a-z]{3,15}(\.[a-z]{2,20})?", local) else "general"
        return e, kind
    return "", ""


def email_cap(today):
    return EMAIL_DAILY


def _old_email_cap(today):
    try:
        start = dt.date.fromisoformat(EMAIL_START_DATE)
    except ValueError:
        return 0
    days = (today.date() - start).days
    if days < 0:
        return 0
    return 10 if days < 7 else (20 if days < 14 else 30)


def greeting(email, kind, company, first=""):
    first = fix_case(first)
    if first:
        return f"Hi {first},"
    local = email.split("@")[0]
    if kind == "personal" and re.fullmatch(r"[a-z]{3,15}\.[a-z]{2,20}", local):
        name = local.split(".")[0]                       # only clear first.last addresses, e.g. sarah.lee@
        if name not in DEPARTMENT_WORDS:
            return f"Hi {name.capitalize()},"
    return f"Hi {company} team," if len(company) <= 28 else "Hi there,"


def build_email(lead, email, kind, first=""):
    """One universal sequence for every role: email 1 + 3 follow-ups (sent as replies in the same thread)."""
    company = clean_company(lead["company"])
    role = msg_role(lead)
    skills = skill_text(lead)
    hi = greeting(email, kind, company, first)

    # Version A (the current emails). The old subject test ended on 12 Nov: A keeps "{Role} opening at {Company}".
    variant = "A3"
    subject = f"{role} opening at {company}" if len(role) <= 40 and len(company) <= 40 \
        else f"Your open role at {company}"

    ly = like_yours(lead)                         # from 27 Nov: " for a real estate team like yours" when clear
    target = ly[1:] if ly else "for what you're looking for"
    fit = (f"We have candidates with experience in {skills} who could be a good fit {target}, at a much lower cost "
           f"than a local hire.") if skills else \
        f"We have candidates who could be a good fit {target}, at a much lower cost than a local hire."
    body1 = (f"{hi}\n\nI noticed {company} is hiring for {article(role)} and thought I'd reach out.\n\n"
             f"I run Vogent Labs, where we help businesses hire dedicated remote professionals. {fit}\n\n"
             f"We handle the staffing and payroll on our end, so you can focus on getting the right person "
             f"into your team.\n\nWould you be open to reviewing a couple of profiles?\n\n"
             f"Best,\n{SIGNATURE}")
    with_sk = f" with experience in {skills}" if skills else ""
    # Follow-up 1: the offer (risk-free terms, same as the agency emails)
    fu1 = (f"{hi}\n\nFollowing up on the {role} position. Happy to send over a couple of profiles{with_sk}, "
           f"free to review with no commitment.\n\n"
           f"How it works: there's no upfront fee, you only pay once your hire is onboarded, and if they're not "
           f"the right fit we replace them at no cost.\n\nWant me to send two profiles over?\n\nBest,\n{SIGNATURE}")
    # Follow-up 2: the pain of hiring locally, plus the booking link
    fu2 = (f"{hi}\n\nNot sure if you've filled the {role} role yet. Hiring locally usually means weeks of screening "
           f"and a full local salary. With Vogent Labs you get a dedicated remote professional working your hours, "
           f"we handle staffing and payroll, and you only start paying once they've joined your team.\n\n"
           f"If it's easier to talk it through, you can pick a time here: {CALENDLY_URL}. Or just reply and I'll send "
           f"a couple of profiles.\n\nBest,\n{SIGNATURE}")
    # Follow-up 3: close, with the risk-free reminder
    fu3 = (f"{hi}\n\nI'll leave it here for now. If the {role} position is still open, I'm happy to share a couple "
           f"of candidates, with no upfront fee and nothing to pay until your hire starts. And if you've already "
           f"hired, perhaps we can connect for future openings.\n\nAll the best with the search!\n\n{SIGNATURE}")
    subject = subject[:1].upper() + subject[1:]
    return subject, body1, [fu1, fu2, fu3], variant



# ---------- Industry line (from 27 Nov) ----------
# "...who could be a good fit for a real estate team like yours". Only when the industry is clear from the company's
# LinkedIn industry, its name, or the post saying what the company is. Otherwise the message stays as before.
INDUSTRIES = [
    ("a real estate team", r"real estate|realty|realtor|brokerage|property management|properties\b|homes\b|mortgage broker"),
    ("a med spa", r"med ?spa|medical spa|aesthetic|botox|injectables|laser clinic"),
    ("a dental practice", r"\bdental\b|dentist|orthodont"),
    ("a clinic", r"chiropract|physical therapy|physiotherapy|wellness clinic|\bclinic\b"),
    ("a coaching business", r"\bcoach(?:es|ing)?\b|consultanc|course creator|online course"),
    ("a marketing agency", r"marketing agency|digital agency|advertising agency|ad agency|marketing services|"
                           r"advertising services|branding agency|creative agency|seo agency|ppc agency"),
    ("an e-commerce brand", r"e-?commerce|online store|shopify store|\bdtc\b|direct[- ]to[- ]consumer|retail brand"),
    ("a home services business", r"home services|roofing|\bhvac\b|plumbing|solar|landscaping|pest control|remodel|"
                                 r"renovation|construction|contractor|cleaning services|painting|flooring"),
    ("a law firm", r"law firm|legal services|attorney|law practice|\blawyers?\b"),
    ("an insurance agency", r"insurance agency|insurance brokerage|\binsurance\b"),
    ("a mortgage team", r"mortgage|lending|loan officer"),
    ("a software company", r"\bsaas\b|software development|computer software|software company"),
]
INDUSTRY_RX = [(phrase, re.compile(rx, re.I)) for phrase, rx in INDUSTRIES]
# The post must say what the company IS ("We are a real estate team", "our med spa"), not just mention the word
IS_A_RX = re.compile(r"\b(?:we(?:'re| are)|(?:\w+ )?is|our|my|a (?:fast[- ]growing|growing|leading|boutique|family[- ]owned)|"
                     r"join (?:our|a))\s+(?:an? |the )?(?:[\w&'-]+ ){0,2}?$", re.I)


def industry_of(lead):
    """'a real estate team', 'a med spa' ... or '' when the industry is not clear."""
    ind, company = str(lead.get("industry") or ""), str(lead.get("company") or "")
    for phrase, rx in INDUSTRY_RX:
        if rx.search(ind):
            return phrase                               # LinkedIn's own industry label
    for phrase, rx in INDUSTRY_RX:
        if phrase != "a marketing agency" and rx.search(company):
            return phrase                               # "Brightway Realty", "Glow Med Spa"
        if phrase == "a marketing agency" and re.search(r"\b(?:agency|marketing|media|digital)\b", company, re.I) and \
                re.search(r"\bagency\b|marketing agency|digital agency", str(lead.get("desc") or ""), re.I):
            return phrase
    desc = str(lead.get("desc") or "")[:2500]
    for phrase, rx in INDUSTRY_RX:
        hits = list(rx.finditer(desc))
        if any(IS_A_RX.search(desc[max(0, m.start() - 60):m.start()]) and
                                 not re.search(r"client|customer|partner|serv(?:e|ing)|help(?:ing)?|work(?:ing)? with",
                                               desc[max(0, m.start() - 60):m.start()], re.I) for m in hits):
            return phrase
    return ""


def like_yours(lead):
    """' for a real estate team like yours' or ''."""
    phrase = industry_of(lead)
    return f" for {phrase} like yours" if phrase else ""


# ---------- Version B (new templates, from 12 Nov 2026) ----------
# LinkedIn, SimplyHired and Upwork rows: Version B for every lead whose post names 2 skills (else Version A).
# Emails: A / B alternate (Email Log Variant "A3" / "B3"); a lead keeps its version for the whole sequence.
HOURS = {"USA": "US hours", "Canada": "Canadian hours", "UK": "UK hours", "Singapore": "Singapore hours",
         "Malaysia": "Malaysian hours", "Australia": "Australian hours", "New Zealand": "New Zealand hours",
         "Ireland": "Irish hours", "Netherlands": "European hours", "Germany": "European hours",
         "Sweden": "European hours", "Denmark": "European hours"}


def saving(region):
    """Malaysia: local salaries are already lower, so no percentage is promised there."""
    return "far less than a local hire" if region == "Malaysia" else "40 to 60% less than a local hire"


def b_skills(lead):
    """The first 2 skills the job post itself names (tools first), or None (then Version A is used)."""
    raw = lead.get("skills")
    items = [str(x).strip() for x in raw] if isinstance(raw, list) else \
        [x.strip() for x in str(raw or "").split(" · ")]
    items = [x for x in items if x and x.lower() not in GENERIC_SKILLS]
    if lead.get("title") and is_tech_role(lead.get("title")):
        items = [x for x in items if x in TECH_SKILLS]   # tech roles: only the tech tools the post names
    items = [x for x in items if any(ch.isupper() for ch in x)] + [x for x in items if not any(ch.isupper() for ch in x)]
    out = []
    for x in items:
        if x.lower() not in {y.lower() for y in out}:
            out.append(x)
    return out[:2] if len(out) >= 2 else None


def b_candidate(lead, skills, with_skills=True):
    """'a candidate with 3+ years of experience in X and Y' / 'a candidate experienced in X and Y'."""
    years = lead.get("years") or extract_years(lead.get("desc") or "")
    if not with_skills:
        return f"a candidate with {years} of experience" if years else "a candidate"
    if years:
        return f"a candidate with {years} of experience in {skills[0]} and {skills[1]}"
    return f"a candidate experienced in {skills[0]} and {skills[1]}"


def b_linkedin(lead, first, role=None, skills=None):
    """Version B LinkedIn sequence: connection note, DM after accept, follow-up 1, follow-up 2 (None if no 2 skills)."""
    skills = skills or b_skills(lead)
    if not skills:
        return None
    first = fix_case(first)
    role = role or msg_role(lead)
    company = clean_company(lead["company"])
    hours = HOURS.get(lead.get("region")) or ("your hours" if lead.get("region") not in ("", None) else "US hours")
    hi = f"Hi {first}," if first else "Hi,"
    note = f"{hi} saw {company} is hiring {article(role)}. I have {b_candidate(lead, skills)} who could be a fit" \
           f"{like_yours(lead)}. Would be good to connect!"
    if len(note) > 300:                                   # too long with the industry line: without it
        note = f"{hi} saw {company} is hiring {article(role)}. I have {b_candidate(lead, skills)} who could be a fit. " \
               f"Would be good to connect!"
    if len(note) > 300:                                   # LinkedIn Premium limit: drop the skills part
        note = f"{hi} saw {company} is hiring {article(role)}. I have {b_candidate(lead, skills, False)} who could " \
               f"be a fit. Would be good to connect!"
    dm = (f"Thanks for connecting, {first}!" if first else "Thanks for connecting!") + \
        f" About your {role} opening: I have {b_candidate(lead, skills)}, available to start right away and working " \
        f"{hours}. Hiring remote through Vogent Labs typically costs {saving(lead.get('region'))}, with no " \
        f"upfront fee. Want me to send the profile?"
    fu1 = f"{hi} quick note on the {role} role. We recently placed a remote specialist with a US agency, and a " \
          f"month in they're very happy with the hire. Happy to send over the profile I mentioned, no commitment."
    fu2 = (f"Hey {first}," if first else "Hi,") + \
        f" last check on the {role} opening. How it works: you interview freely, pay nothing until your hire " \
        f"starts, and if they're not the right fit we replace them at no cost. If it's easier to talk it through: " \
        f"{CALENDLY_URL}. If you've already filled it, no worries at all!"
    return [note, dm, fu1, fu2]


def li_sequence(lead, first):
    """Message 1-4 for a LinkedIn / SimplyHired row: Version B, or Version A when the post names fewer than 2 skills."""
    b = b_linkedin(lead, first)
    if b:
        return b
    note, li = named_note(lead.get("note", ""), first), linkedin_messages(lead, first)
    return [note] + li


def b_email(lead, email, kind, first=""):
    """Version B email 1 + follow-ups 1 and 2 (follow-up 3 stays Version A).
    When the post names fewer than 2 skills, the role's typical skills fill in, so every email lead is in the test."""
    skills = b_skills(lead) or b_skills({"skills": skill_list(lead)})
    if not skills:
        return None
    company = clean_company(lead["company"])
    role = msg_role(lead)
    hi = greeting(email, kind, company, first)
    hours = HOURS.get(lead.get("region")) or ("your hours" if lead.get("region") not in ("", None) else "US hours")
    subject = f"{role} candidate for {company}" if len(role) <= 40 and len(company) <= 40 else \
        f"Candidate for your open role at {company}"
    ly = like_yours(lead)
    start = f"who could support {ly[5:]}, starting right away" if ly else "who can start right away"
    body1 = (f"{hi}\n\nSaw {company} is hiring {article(role)}. I have {b_candidate(lead, skills)} {start}, "
             f"working {hours}, typically {saving(lead.get('region'))}.\n\n"
             f"Want me to send the profile over?\n\nBest,\n{SIGNATURE}")
    fu1 = (f"{hi}\n\nFollowing up on the {role} position. We recently placed a remote specialist with a US agency, "
           f"and a month in they're very happy with the hire.\n\nThe candidate I mentioned is still available. "
           f"Want me to send the profile?\n\nBest,\n{SIGNATURE}")
    fu2 = (f"{hi}\n\nIn case it helps, here's how it works: you interview the candidate freely, pay nothing until "
           f"they start, and we handle staffing and payroll. If they're not the right fit, we replace them at no "
           f"cost.\n\nIf it's easier to talk it through, you can pick a time here: {CALENDLY_URL}. Or just reply and "
           f"I'll send the profile.\n\nBest,\n{SIGNATURE}")
    subject = subject[:1].upper() + subject[1:]
    return subject, body1, [fu1, fu2]


# ---------- Main ----------
def main():
    today = dt.datetime.now(PKT)
    if WEEKDAYS_ONLY and today.weekday() >= 5:
        print("Weekend: no outreach queue today.")
        return


    all_leads = load_candidates()
    per_co = {}
    for l in all_leads:
        per_co.setdefault(norm(l.get("company")), set()).add(l.get("title"))
    GROWING.update(k for k, v in per_co.items() if len(v) >= 2)
    leads = [l for l in all_leads if eligible(l)]
    for l in all_leads:
        if not eligible(l):
            note_skip(l, skip_reason(l))
    try:
        BLOCKED_DOMAINS.update(json.loads(post({"action": "blocked_domains"})).get("domains", []))
    except Exception:
        pass
    best_per_company = {}
    for l in sorted(leads, key=lambda x: (0 if is_simplyhired(x) else 1, rank_key(x))):
        best_per_company.setdefault(co_key(l["company"]), l)     # one row per company (SimplyHired job first)
    ranked = sorted(best_per_company.values(), key=rank_key)
    print(f"Eligible direct-hire companies today: {len(ranked)}")
    if not ranked:
        post({"action": "outreach_add", "rows": [], "eligible": 0})
        return

    # Skip companies already queued on an earlier day
    # (checks the new company key and the older one, so nobody contacted before slips through)
    # From 27 Nov: a company contacted 45+ days ago that posts a different job can be contacted again
    check = sorted({k for l in ranked[:250] for k in (co_key(l["company"]), norm(l["company"]), job_key(l["url"]))})
    reply = post({"action": "outreach_check", "companies": check, "recontact_days": RECONTACT_DAYS})
    try:
        new_keys = set(json.loads(reply).get("new", []))
    except Exception:
        print("Could not check earlier outreach, continuing:", reply[:200])
        new_keys = set(check)
    is_new = lambda l: co_key(l["company"]) in new_keys and norm(l["company"]) in new_keys and job_key(l["url"]) in new_keys
    fresh_ranked = [l for l in ranked if is_new(l)]
    contacted_before = len(ranked) - len(fresh_ranked)          # for the daily summary
    for l in ranked:
        if not is_new(l):
            note_skip(l, "Already contacted before")
    # ----- Upwork first: it gets the Apify budget before LinkedIn founders -----
    up = upwork_leads(today, 0)
    hidden_up = upwork_hidden_leads()
    if hidden_up:                                    # 11 Dec: shown on the Leads tab before the summary email goes out
        print("Upwork GHL jobs shown on the Leads tab (not queued):", len(hidden_up),
              post({"category": "Upwork GHL (not queued)", "leads": hidden_up})[:120])
    upwork_spent = 0.01 + 0.003 * UPWORK_STATS["checked"] if UPWORK_ENABLED and APIFY_TOKEN else 0

    # A company found on Upwork and on SimplyHired or LinkedIn gets one row only (the Upwork row, at the top)
    up_keys = {co_key(u["company"]) for u in (up or [])}
    fresh_ranked = [l for l in fresh_ranked if co_key(l["company"]) not in up_keys]

    # SimplyHired GoHighLevel leads: all of them, contacted on LinkedIn (no emails for now)
    sh_leads = [l for l in fresh_ranked if is_simplyhired(l)]
    fresh_ranked = [l for l in fresh_ranked if not is_simplyhired(l)]
    sh_rows = []
    for l in sh_leads:
        p = free_founder(l["company"], l.get("people"))
        first = p["first"] if p else ""
        msgs = li_sequence(l, first)                  # Version B (Version A if fewer than 2 skills)
        note, li = msgs[0], msgs[1:]
        sh_rows.append({
            "key": co_key(l["company"]), "date": today.strftime("%Y-%m-%d"), "rank": 0,
            "region": l["region"], "company": l["company"], "company_url": l.get("company_url", ""),
            "size": l.get("size", "Unknown"), "job_url": l["url"], "title": l["title"],
            "work_type": l.get("work_type", ""), "category": l.get("category", ""), "source": "SimplyHired",
            "dm_name": p["name"] if p else "Find founder ↗",
            "dm_url": p["url"] if p else founder_search_url(l["company"], l.get("company_url", "")),
            "dm_title": p["title"] if p else "",
            "channel": "LinkedIn", "email": "", "note": note, "followup": li[0], "messages": [note] + li,
            "email_status": "", "recontact_days": RECONTACT_DAYS, "job_key": job_key(l["url"])})
    print(f"SimplyHired GoHighLevel rows: {len(sh_rows)}")
    sh_new = {co_key(l["company"]) for l in sh_leads}
    for l in all_leads:                              # SimplyHired jobs that did not make the Outreach tab, and why
        if is_simplyhired(l) and co_key(l["company"]) not in sh_new:
            if not eligible(l):
                reason = skip_reason(l) or "not remote or missing details"
            elif co_key(l["company"]) in up_keys:
                reason = "same company as an Upwork row"
            else:
                reason = "already contacted before"
            print(f"  SimplyHired not queued | {l['company']} | {l['title']} | {reason}")

    # ----- Best leads first (no daily limit) -----
    # Each company, best first: confirmed size + good email found -> Email (until the sender's daily limit),
    # otherwise -> LinkedIn. The channel never decides who gets in: the ranking does.
    cap = email_cap(today) if EMAIL_ENABLED else 0
    rows, linkedin_n, emailed, found_n, looked = [], 0, 0, 0, 0
    email_turn = 0                                   # Version A / B balance: B count minus A count (negative = B behind)
    unknown_n = 0
    # Emails: find addresses first, priority regions first, then everyone else in ranking order.
    # Unknown-size companies can get an email too (only clearly remote leads reach this list).
    pre_email = {}
    if cap:
        order = sorted(range(len(fresh_ranked)),          # Reddit leads first (they need a contact), then regions
                       key=lambda k: (0 if is_reddit(fresh_ranked[k]) else 1,
                                      0 if fresh_ranked[k].get("region") in EMAIL_REGION_FIRST else 1, k))
        for k in order:
            if len(pre_email) >= cap or looked >= EMAIL_LOOKUP_MAX:
                break
            cand = fresh_ranked[k]
            if onsite_ask(cand) or not (cand.get("website") or EMAIL_RE.search(str(cand.get("desc") or ""))):
                continue
            e, kd = "", ""
            if cand.get("website"):
                looked += 1
                e, kd = find_email(cand.get("website", ""))
            if not e:                                      # from 27 Nov: an address written in the job post itself
                e, kd = desc_email(cand.get("desc"), cand.get("company"), cand.get("website"))
            if e and e.split("@")[-1].lower() not in BLOCKED_DOMAINS:
                pre_email[k] = (e, kd)
    for i, l in enumerate(fresh_ranked):
        if DAILY_TOTAL and len(rows) >= DAILY_TOTAL:
            for rest in fresh_ranked[i:]:
                note_skip(rest, f"Over today's {DAILY_TOTAL} (kept for reference)")
            break
        if l.get("size_min") is None:
            if unknown_n >= UNKNOWN_SIZE_MAX:
                note_skip(l, "Unknown-size limit (20 a day) reached")
                continue
            unknown_n += 1
        email, kind = pre_email.get(i, ("", "")) if emailed < cap else ("", "")
        if is_reddit(l) and not email and not slug(l.get("company_url")):
            note_skip(l, "Reddit: no email or LinkedIn page found")
            unknown_n -= 1 if l.get("size_min") is None else 0
            continue                                     # Reddit: only added when a contact is found
        p = free_founder(l["company"], l.get("people"))
        found_n += 1 if p else 0
        base = {
            "key": co_key(l["company"]),
            "date": today.strftime("%Y-%m-%d"),
            "rank": len(rows) + 1,
            "region": l["region"],
            "company": l["company"],
            "company_url": l.get("company_url", ""),
            "size": l.get("size", "Unknown"),
            "job_url": l["url"],
            "title": l["title"],
            "work_type": l.get("work_type", ""),
            "category": l.get("category", ""),
            "source": l.get("source", "LinkedIn") + (f" · {l['work_type']}" if onsite_ask(l) else ""),
            "dm_name": p["name"] if p else "Find founder ↗",
            "dm_url": p["url"] if p else founder_search_url(l["company"], l.get("company_url", "")),
            "dm_title": p["title"] if p else "",
            "recontact_days": RECONTACT_DAYS,           # a new job 45+ days later may be pitched again
            "job_key": job_key(l["url"]),               # the same job is never pitched twice
        }
        if email:
            first = p["first"] if (p and kind != "personal") else ""
            subject, body1, fups, variant = build_email(l, email, kind, first)
            if email_turn < 0:                            # B is behind: this lead gets Version B if it can
                b = b_email(l, email, kind, first)
                if b:
                    subject, body1, fups, variant = b[0], b[1], b[2] + [fups[2]], "B3"   # follow-up 3 stays A
            email_turn += 1 if variant == "B3" else -1    # B count minus A count, kept close to even
            emailed += 1
            rows.append({**base, "channel": "Email", "email": email,
                         "note": body1,           # email 1
                         "followup": fups[0],     # follow-up 1
                         "followups": fups,       # all 3 follow-ups, sent automatically if there is no reply
                         "messages": [body1] + fups,   # Message 1-4 columns
                         "variant": variant,      # A/B hook test
                         "email_status": "Queued", "subject": subject})
        else:
            first = p["first"] if p else ""
            linkedin_n += 1
            msgs = li_sequence(l, first)              # Version B (Version A if the post names fewer than 2 skills)
            if onsite_ask(l):
                msgs[1] = onsite_dm(l, first)     # the post says on-site: ask if a remote hire works
            rows.append({**base, "channel": "LinkedIn", "email": "", "note": msgs[0], "followup": msgs[1],
                         "messages": msgs, "email_status": "", "_lead": l})

    # ----- Apify founder lookup for LinkedIn rows, with whatever budget Upwork left today -----
    left = APIFY_DAILY_BUDGET_USD - upwork_spent
    missing = [r for r in rows if r["channel"] == "LinkedIn" and r["dm_name"] == "Find founder ↗"
               and slug(r.get("company_url"))]
    if FOUNDER_LOOKUP and missing and left >= 0.06:
        hits = match_people([r["_lead"] for r in missing],
                            apify_people(sorted({r["company_url"] for r in missing}), budget=left))
        for r in missing:
            p = hits.get(r["company"])
            if not p:
                continue
            msgs = li_sequence(r["_lead"], p["first"])
            r.update({"dm_name": p["name"], "dm_url": p["url"], "dm_title": p["title"],
                      "note": msgs[0], "followup": msgs[1], "messages": msgs})
        print(f"Apify founders: {len(hits)} found with ${left:.2f} left after Upwork")
    # ----- Her account (colleague's LinkedIn via HeyReach): remote tech leads only, never breaks your run -----
    try:
        import her_account
        her_account.run(rows, today, post, free_founder, skill_list)
    except Exception as e:
        print("Her account step skipped:", e)
    for r in rows:
        r.pop("_lead", None)
    found = {r["company"]: 1 for r in rows if r["dm_name"] != "Find founder ↗"}
    print(f"LinkedIn rows: {linkedin_n} | emails queued: {emailed} (limit {cap}) | decision makers found: {len(found)}")

    # ----- Upwork GHL leads with a named client (searched at the start) -----
    up_rows = []
    if up:
        reply = post({"action": "outreach_check",
                      "companies": [norm(u["company"]) for u in up] + [upwork_job_key(u["url"]) for u in up],
                      "recontact_days": UPWORK_RECONTACT_DAYS})
        try:
            new_up = set(json.loads(reply).get("new", []))
        except Exception:
            new_up = {norm(u["company"]) for u in up} | {upwork_job_key(u["url"]) for u in up}
        queued_keys = {r["key"] for r in rows + sh_rows}
        fresh_up = [u for u in up if norm(u["company"]) in new_up and upwork_job_key(u["url"]) in new_up
                    and norm(u["company"]) not in queued_keys]
        UPWORK_STATS["new"] = len(fresh_up)
        for u in fresh_up:
            p = free_founder(u["company"])
            first = p["first"] if p else ""
            up_msgs = upwork_messages(u, first) if CRM_UPWORK_TITLE.search(u["title"]) \
                else upwork_role_messages(u, first)
            up_b = upwork_b(u, first)                    # Version B when the post names 2 skills
            if up_b:
                up_msgs = up_b
            up_rows.append({
                "key": norm(u["company"]),
                "date": today.strftime("%Y-%m-%d"),
                "rank": len(rows) + 1,
                "channel": "Upwork",
                "region": u["region"],
                "company": u["company"],
                "company_url": u.get("website") or linkedin_company_url(u["company"]),
                "size": u["size"],
                "job_url": u["url"],
                "title": u["title"],
                "work_type": "Remote",
                "dm_name": p["name"] if p else "Find founder ↗",
                "dm_url": p["url"] if p else founder_search_url(u["company"]),
                "dm_title": p["title"] if p else "",
                "email": "",
                "note": up_msgs[0],                     # LinkedIn connection note (Message 1)
                "followup": up_msgs[1],                 # DM after accept (Message 2)
                "messages": up_msgs,                    # note, DM, follow-up 1, follow-up 2 (same as LinkedIn)
                "email_status": "",
                "recontact_days": UPWORK_RECONTACT_DAYS,
                "job_key": upwork_job_key(u["url"]),     # the same Upwork job is never pitched twice
            })

    # SimplyHired GoHighLevel leads first, then Upwork, then LinkedIn and the rest
    rows = up_rows + sh_rows + rows                      # Upwork (GHL), SimplyHired (GHL), then LinkedIn
    for i, r in enumerate(rows):
        r["rank"] = i + 1
    lead_notes = [{"url": x["url"], "reason": x["reason"]} for x in SKIPPED if x.get("url")]   # Notes column (30 Nov)
    print("Sheet response:", post({"action": "outreach_add", "rows": rows, "skipped": SKIPPED, "lead_notes": lead_notes,
                                   "eligible": len(ranked), "found": len(found), "contacted": contacted_before,
                                   "emails": emailed,
                                   "upwork": f'{UPWORK_STATS["checked"]} checked · {UPWORK_STATS.get("no_name", 0)} no name · '
                                             f'{UPWORK_STATS.get("not_verified", 0)} unverified · '
                                             f'{len(UPWORK_HIDDEN)} shown on Leads tab · '
                                             f'{UPWORK_STATS.get("commission", 0)} commission · '
                                             f'{UPWORK_STATS.get("big", 0)} too big · '
                                             f'{UPWORK_STATS.get("not_ghl", 0)} not GHL · '
                                             f'{UPWORK_STATS.get("wrong_role", 0)} wrong role · '
                                             f'{UPWORK_STATS["named"] - UPWORK_STATS["new"]} already contacted · '
                                             f'{UPWORK_STATS["new"]} new'})[:300])


if __name__ == "__main__":
    main()
