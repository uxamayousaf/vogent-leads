"""
VOGENT LEAD FINDER (JobSpy version)
Searches LinkedIn Jobs across 5 region groups, once every morning.
Reads the FULL description and keeps only:
  - complete jobs (title, company, date and link all present)
  - real matches for your roles
  - English-language jobs that do not require another language
  - direct employers (no agencies) with 200 staff or fewer (unknown size kept)
Marks GHL jobs and Real Estate / Marketing companies as Priority,
tags Remote / Hybrid / On-site, and sends everything to your Google Sheet.

Each category + region group runs on its own GitHub machine in parallel.
You only ever edit the SETTINGS section.
"""
import datetime as dt
import json
import random
import unicodedata
import os
import re
import time

import pandas as pd
import requests
from jobspy import scrape_jobs
from langdetect import DetectorFactory, detect

DetectorFactory.seed = 0

# ============================ SETTINGS ============================
# One run per day: 48h window catches anything missed yesterday. Mondays look back 72h so jobs
# posted on Friday (US business hours, after Friday's run) still reach Monday's outreach.
PKT = dt.timezone(dt.timedelta(hours=5))
HOURS_OLD = 72 if dt.datetime.now(PKT).weekday() == 0 else 48
MAX_EMPLOYEES = 50      # founder-led small companies only (unknown size is kept, ranked last)
REGION_MAX_EMPLOYEES = {"Sweden": 200}
# LinkedIn lists Europe-wide remote jobs under "European Union" / "EMEA", not a country: searched once (in the Sweden job)
EU_LOCATIONS = [("European Union", "EU"), ("EMEA", "EU")]


def eu_label(hq):
    """Region label for a job found in the EU / EMEA search, from the company's head office ('' = not a target country)."""
    for reg in ("Sweden", "Netherlands", "Germany", "Denmark"):
        if REGION_HQ_RE[reg].search(hq):
            return reg
    if UK_HQ_RE.search(hq):
        return "UK"
    if REGION_HQ_RE["Ireland"].search(hq):
        return "Ireland"
    if US_HQ_RE.search(hq):
        return "USA"
    if CANADA_HQ_RE.search(hq):
        return "Canada"
    return ""   # Sweden only (from 23 Nov): up to 200 staff, ranked after 1-50

# rank = order in your sheet. scale = fewer results per search for smaller markets.
# Each location: (LinkedIn search location, short name shown in sheet)
REGIONS = {
    "USA": {"enabled": True, "rank": 1, "scale": 1.0, "locations": [("United States", "USA")]},   # normal depth (deeper got us rate-limited)
    "Canada": {"enabled": True, "rank": 2, "scale": 1.0, "locations": [("Canada", "Canada")]},
    "UK": {"enabled": True, "rank": 3, "scale": 1.0, "locations": [("United Kingdom", "UK")]},
    # Asia Pacific and Europe (from 17 Nov 2026): tech searches + worldwide hiring only, fewer results per search
    "Singapore": {"enabled": True, "rank": 4, "scale": 1.0, "locations": [("Singapore", "Singapore")]},
    "Malaysia": {"enabled": True, "rank": 5, "scale": 0.5, "locations": [("Malaysia", "Malaysia")]},
    "Australia": {"enabled": True, "rank": 6, "scale": 1.0, "locations": [("Australia", "Australia")]},
    "New Zealand": {"enabled": True, "rank": 7, "scale": 1.0, "locations": [("New Zealand", "New Zealand")]},
    "Ireland": {"enabled": True, "rank": 8, "scale": 1.0, "locations": [("Ireland", "Ireland")]},
    "Netherlands": {"enabled": True, "rank": 9, "scale": 0.5, "locations": [("Netherlands", "Netherlands")]},
    "Germany": {"enabled": True, "rank": 10, "scale": 0.5, "locations": [("Germany", "Germany")]},
    "Sweden": {"enabled": True, "rank": 11, "scale": 1.0, "locations": [("Sweden", "Sweden")]},
    "Denmark": {"enabled": True, "rank": 12, "scale": 0.5, "locations": [("Denmark", "Denmark")]},
}
CORE_REGIONS = ["USA", "Canada", "UK"]                  # every search runs here
NEW_REGIONS = ["Singapore", "Malaysia", "Australia", "New Zealand", "Ireland", "Netherlands", "Germany", "Sweden",
               "Denmark"]                               # tech searches + worldwide hiring only
ALL_REGIONS = CORE_REGIONS + NEW_REGIONS
# English-speaking markets: every role group runs here (from 22 Nov; Malaysia and Europe keep tech + worldwide only)
ENGLISH_REGIONS = CORE_REGIONS + ["Australia", "New Zealand", "Ireland", "Singapore"]
SITES = ["linkedin"]
GHL_SEARCH_TERMS = {"GoHighLevel", "Go High Level", "GHL", "HighLevel"}   # these also search Indeed (27 Nov)
# From 27 Nov: titles GHL posts often use (the post names GoHighLevel only in its text)
GHL_STYLE_TITLES = ["CRM Success Manager", "CRM Account Manager", "CRM Implementation Specialist", "CRM Support Specialist",
                    "Marketing Automation Manager", "Funnel Specialist"]
GHL_HOURS_OLD = 168      # GHL searches look back 7 days, so a post missed one day is caught later (already-seen and
                         # already-contacted companies are still skipped)
HIGHLEVEL_OWN_RE = re.compile(r"^\s*(?:go\s?)?high\s?level(?:,? inc\.?)?\s*$|^\s*lead\s?connector\b", re.I)
INDEED_COUNTRY = {"United States": "USA", "Canada": "Canada", "United Kingdom": "UK", "Australia": "Australia",
                  "New Zealand": "New Zealand", "Ireland": "Ireland", "Singapore": "Singapore"}          # LinkedIn only (Indeed, ZipRecruiter and Google Jobs switched off)
# From 27 Nov: the GoHighLevel searches also read these job sites, with the same strict checks as Indeed
GHL_JOB_SITES = ["indeed"]           # 3 Dec: Google Jobs, Glassdoor and ZipRecruiter switched off (0 jobs for a week)
STRICT_SITES = set(GHL_JOB_SITES)                    # the location alone never makes a job remote; must name GHL
ZIP_COUNTRIES = {"United States", "Canada"}
# From 3 Dec: Indeed also runs for these role groups (remote searches only), with the same strict remote check
INDEED_CATEGORIES = {"CRM Automation", "AI Automation", "AI & Automation", "Tech Web & Mobile", "Tech QA & DevOps",
                     "Tech AI & Data", "No-Code & CRM Tech"}
INDEED_MORE_LOCATIONS = {"United States", "United Kingdom", "Canada", "Australia"}          # ZipRecruiter only lists US and Canadian jobs
SOURCE_LABELS = {"linkedin": "LinkedIn", "indeed": "Indeed", "zip_recruiter": "ZipRecruiter", "google": "Google Jobs",
                 "glassdoor": "Glassdoor", "reddit": "Reddit",
                 "remotive": "Remotive", "remoteok": "Remote OK", "wwr": "We Work Remotely", "himalayas": "Himalayas",
                 "jobicy": "Jobicy", "simplyhired": "SimplyHired", "bebee": "beBee"}

GHL_TERMS = ["go high level", "highlevel", "high level crm", "ghl", "lead connector"]
REAL_ESTATE_WORDS = ["real estate", "realty", "realtor", "properties", "homes", "property management"]
MARKETING_WORDS = ["marketing", "advertising", "media", "agency"]

CATEGORIES = {
    "CRM Automation": {   # GHL jobs are tagged and shown first
        "enabled": True, "deep_results": 100, "normal_results": 40,
        "deep_searches": ["GoHighLevel", "Go High Level", "GHL", "HighLevel"],
        "searches": [
            "HubSpot Specialist", "HubSpot Administrator", "CRM Automation Specialist",
            "CRM Administrator", "CRM Manager", "CRM Specialist",
            "Marketing Automation Specialist", "Funnel Builder", "HubSpot Admin",
        ] + GHL_STYLE_TITLES,                                     # added 27 Nov
        "must_mention": GHL_TERMS + ["hubspot", "zoho crm", "keap", "activecampaign", "pipedrive"],
    },
    "AI Automation": {
        "enabled": True, "deep_results": 80, "normal_results": 40,
        "deep_searches": ["AI Automation Specialist", "n8n", "Make.com"],
        "searches": [
            "Automation Specialist", "Zapier Expert", "AI Agent Developer",
            "Workflow Automation Specialist", "AI Integration Specialist",
            "No-Code Automation", "AI Automation Consultant", "Make.com Specialist", "Zapier Specialist",
        ],
        "must_mention": [
            "n8n", "make.com", "integromat", "zapier", "ai agent", "ai agents",
            "workflow automation", "openai api", "chatgpt api", "voiceflow", "relevance ai",
        ],
    },
    "RevOps": {
        "enabled": False, "deep_results": 80, "normal_results": 40,
        "deep_searches": ["Revenue Operations", "RevOps"],
        "searches": [
            "RevOps Manager", "RevOps Specialist", "Revenue Operations Analyst",
            "Sales Operations Specialist", "Marketing Operations Specialist", "GTM Operations",
        ],
        "must_mention": [
            "revenue operations", "revops", "sales operations", "sales ops",
            "marketing operations", "gtm operations",
        ],
    },
    "Remote Boards": {
        # Remote-first job boards (Remotive, Remote OK, We Work Remotely, Himalayas, Jobicy): free, remote by definition.
        # Back on from 26 Nov for GHL / CRM, tech and automation roles open worldwide; US companies only.
        "enabled": True, "deep_results": 0, "normal_results": 0, "regions": ["USA"],
        "deep_searches": [], "searches": [], "must_mention": [],
    },
    "Reddit GHL": {
        # Added 27 Nov: Reddit posts from businesses that need GoHighLevel help. Free, no account. Kept only when the
        # post names a company or website and a contact is found (LinkedIn page, website or email). Max 10 a day.
        "enabled": False, "deep_results": 0, "normal_results": 0, "regions": ["USA"],    # 3 Dec: off, Reddit blocks GitHub
        "deep_searches": [], "searches": [], "must_mention": [],
    },
    "General Remote": {
        # Any remote role not covered by the other searches (only the hard no's apply)
        "enabled": True, "deep_results": 0, "normal_results": 40, "regions": ENGLISH_REGIONS,
        "deep_searches": [],
        "searches": ["Recruiter", "Recruiting Coordinator", "HR Coordinator", "Project Coordinator",
                     "Operations Coordinator", "Operations Assistant", "Marketing Coordinator", "Marketing Assistant",
                     "Marketing Specialist", "E-commerce Specialist", "Technical Support", "Medical Billing Specialist",
                     "Insurance Verification Specialist"],
        "must_mention": [],
    },
    "SimplyHired GHL": {
        # Same as the manual search: "gohighlevel", Remote, last 7 days, sorted by relevance, every page.
        # Any role, any company size, any country. Only the hard no's apply. Contacted on LinkedIn by hand.
        "enabled": True, "deep_results": 0, "normal_results": 0, "regions": ["USA"],
        "deep_searches": [], "searches": [], "must_mention": [],
    },
    "Tech Web & Mobile": {
        # Remote tech roles (high value): web and mobile. Senior / Lead / Staff / Principal allowed at 1-50 staff.
        "enabled": True, "deep_results": 0, "normal_results": 60, "core_results": 80, "regions": ALL_REGIONS, "remote_only": True, "eu_search": True,
        "deep_searches": [],
        "searches": ["Full Stack Developer", "Full Stack Engineer", "Front End Developer", "Frontend Engineer",
                     "Back End Developer", "Backend Engineer", "Software Engineer", "Software Developer",
                     "React Developer", "Next.js Developer", "Angular Developer", "Vue Developer",
                     "Node.js Developer", "PHP Laravel Developer", "Ruby on Rails Developer",
                     "Mobile Developer", "iOS Developer", "Android Developer", "Flutter Developer",
                     "React Native Developer", "Shopify Developer", "WordPress Developer"],
        "must_mention": [],
    },
    "Tech QA & DevOps": {
        # Remote tech roles: testing, DevOps, cloud and platform developers. Same rules as above.
        "enabled": True, "deep_results": 0, "normal_results": 60, "core_results": 80, "regions": ALL_REGIONS, "remote_only": True, "eu_search": True,
        "deep_searches": [],
        "searches": ["QA Engineer", "QA Automation Engineer", "SDET", "Test Automation Engineer", "Manual QA Tester",
                     "Software Tester", "DevOps Engineer", "Cloud Engineer", "AWS Engineer",
                     "Site Reliability Engineer", "Salesforce Developer", "Golang Developer"],
        "must_mention": [],
    },
    "Tech AI & Data": {
        # Remote tech roles: AI, data and backend languages. Same rules as above.
        "enabled": True, "deep_results": 0, "normal_results": 60, "core_results": 80, "regions": ALL_REGIONS, "remote_only": True, "eu_search": True,
        "deep_searches": [],
        "searches": ["Forward Deployed Engineer", "AI Engineer", "Machine Learning Engineer", "LLM Engineer",
                     "Data Scientist", "Data Engineer", "Data Analyst", "BI Developer", "Power BI Developer",
                     "Python Developer", "Python Engineer", "Django Developer", ".NET Developer", "Java Developer",
                     "Solutions Engineer", "GTM Engineer", "Automation Engineer"],
        "must_mention": [],
    },
    "E-commerce Support": {
        # Added 19 Nov: Shopify / Amazon store work, mostly remote at small companies
        "enabled": True, "deep_results": 0, "normal_results": 40, "regions": ENGLISH_REGIONS, "remote_only": True,
        "deep_searches": [],
        "searches": ["E-commerce Assistant", "E-commerce Coordinator", "Ecommerce Operations Specialist",
                     "Shopify Store Assistant", "Amazon Marketplace Specialist", "Amazon Listing Specialist",
                     "Amazon Seller Central Specialist", "Product Listing Specialist"],
        "must_mention": [],
    },
    "Video & Content": {
        # Added 19 Nov: video and content roles, mostly remote
        "enabled": True, "deep_results": 0, "normal_results": 40, "regions": ENGLISH_REGIONS, "remote_only": True,
        "deep_searches": [],
        "searches": ["YouTube Video Editor", "Short Form Video Editor", "Reels Editor", "Thumbnail Designer",
                     "Podcast Editor", "UGC Editor"],
        "must_mention": [],
    },
    "No-Code & CRM Tech": {
        # Added 19 Nov: no-code builders and CRM platform roles (fit the GHL / CRM and Automation tiers)
        "enabled": True, "deep_results": 0, "normal_results": 40, "regions": ENGLISH_REGIONS, "remote_only": True,
        "deep_searches": [],
        "searches": ["Webflow Developer", "Framer Developer", "Bubble Developer", "No-Code Developer",
                     "HubSpot Developer", "Salesforce Administrator", "Salesforce Admin"],
        "must_mention": [],
    },
    "AI & Automation": {
        # Added 22 Nov: AI and automation builders (high demand, easy to outsource)
        "enabled": True, "deep_results": 0, "normal_results": 40, "regions": ALL_REGIONS, "remote_only": True, "eu_search": True,
        "deep_searches": [],
        "searches": ["AI Automation Engineer", "Workflow Automation Engineer", "n8n Developer", "Zapier Developer",
                     "Make.com Developer", "AI Agent Developer", "Integration Engineer", "RPA Developer",
                     "Power Automate Developer", "Chatbot Developer", "Voice AI Developer", "AI Developer"],
        "must_mention": [],
    },
    "Remote Roles": {
        # Added 22 Nov: everyday roles searched with the word "Remote" (brings back more truly remote posts)
        "enabled": True, "deep_results": 0, "normal_results": 40, "core_results": 60, "regions": ENGLISH_REGIONS,
        "remote_only": True,
        "deep_searches": [],
        "searches": ["Remote Executive Assistant", "Remote Administrative Assistant", "Remote Operations Coordinator",
                     "Remote Project Coordinator", "Remote Marketing Coordinator", "Remote Recruiter",
                     "Remote Talent Sourcer", "Remote Customer Success", "Remote Customer Support",
                     "Remote Data Analyst", "Remote Bookkeeper", "Remote Accountant", "Remote Graphic Designer",
                     "Remote Web Designer", "Remote UI UX Designer", "Remote Video Editor", "Remote Content Writer",
                     "Remote Copywriter", "Remote SEO Specialist", "Remote Social Media Coordinator",
                     # added 23 Nov
                     "Remote Appointment Setter", "Remote Sales Development Representative",
                     "Remote Lead Generation Specialist", "Remote Email Marketing Specialist", "Remote Paid Ads Specialist",
                     "Remote WordPress Developer", "Remote Shopify Developer", "Remote Customer Service Representative",
                     "Remote Transaction Coordinator", "Remote Scheduling Coordinator"],
        "must_mention": [],
    },
    "Design, Product & Delivery": {
        # Added 22 Nov: design, product and delivery roles small teams outsource
        "enabled": True, "deep_results": 0, "normal_results": 40, "regions": ENGLISH_REGIONS, "remote_only": True,
        "deep_searches": [],
        "searches": ["UI UX Designer", "Product Designer", "Web Designer", "Scrum Master", "Product Owner",
                     "Technical Writer", "QA Analyst", "Implementation Specialist", "Customer Success Specialist",
                     "Talent Sourcer", "Data Entry Specialist"],
        "must_mention": [],
    },
    "Small Business Marketing": {
        # Added 22 Nov: everyday marketing every small business needs (hard to find cheap locally)
        "enabled": True, "deep_results": 0, "normal_results": 40, "core_results": 60, "regions": ENGLISH_REGIONS,
        "remote_only": True,
        "deep_searches": [],
        "searches": ["Digital Marketing Assistant", "Digital Marketing Coordinator", "Marketing Generalist",
                     "Google Business Profile", "Facebook Ads Specialist", "Content Creator", "CRM Coordinator",
                     "Marketing Operations Coordinator", "Social Media Assistant"],
        "must_mention": [],
    },
    "Sweden Tech": {
        # Added 23 Nov: deep IT scan for Sweden only (tech shortage). Same strict remote rule; up to 200 staff.
        "enabled": True, "deep_results": 0, "normal_results": 60, "regions": ["Sweden"], "remote_only": True,
        "deep_searches": [],
        "searches": ["Systems Developer", "Software Developer", "Java Developer", "C# Developer", ".NET Developer",
                     "Python Developer", "Go Developer", "Kotlin Developer", "TypeScript Developer", "React Developer",
                     "Angular Developer", "Vue Developer", "Node.js Developer", "iOS Developer", "Android Developer",
                     "Flutter Developer", "Cloud Engineer", "Azure Engineer", "AWS Engineer", "Platform Engineer",
                     "DevOps Engineer", "Site Reliability Engineer", "Kubernetes Engineer", "Data Engineer",
                     "Analytics Engineer", "MLOps Engineer", "Machine Learning Engineer", "AI Engineer", "LLM Engineer",
                     "Test Automation Engineer", "QA Engineer", "Cybersecurity Engineer", "Embedded Software Engineer",
                     "UX Designer", "UI Designer", "Product Designer"],
        "must_mention": [],
    },
    "Worldwide Hiring": {
        # Posts that say the company hires outside the US. Also searched in LinkedIn's "Worldwide" location;
        # those results are kept only when the company's head office is in the US.
        "enabled": True, "deep_results": 0, "normal_results": 40, "core_results": 60, "regions": ALL_REGIONS, "eu_search": True,
        "deep_searches": [],
        "searches": ["anywhere in the world", "remote global", "remote international", "independent contractor",
                     "remote LATAM", "remote Philippines", "offshore", "any time zone", "work from anywhere",
                     "remote worldwide", "remote contractor",
                     # added 19 Nov: more "we hire abroad" wording
                     "remote Latin America", "remote Eastern Europe", "remote India", "offshore team",
                     "remote contractor anywhere", "async remote", "employer of record", "distributed team"],
        "must_mention": [],
        "extra_locations": [("Worldwide", "USA")],        # remote filter only, US head office required
    },
    "SEO": {
        # US / UK clients only, so it is searched in those two region groups
        "enabled": True, "deep_results": 80, "normal_results": 40,
        "regions": ENGLISH_REGIONS,
        "deep_searches": ["SEO Specialist", "SEO Manager"],
        "searches": [
            "SEO Analyst", "SEO Strategist", "Technical SEO", "Local SEO", "SEO Executive",
            "Search Engine Optimization", "Link Building Specialist", "SEO Content Specialist",
        ],
        "must_mention": [
            "seo", "search engine optimization", "on-page", "off-page", "link building",
            "keyword research", "technical seo", "local seo", "google search console",
            "semrush", "ahrefs", "moz",
        ],
    },
    "Bookkeeping": {
        "enabled": True, "deep_results": 80, "normal_results": 30,
        "deep_searches": ["Bookkeeper", "Remote Bookkeeper"],
        "searches": [
            "Bookkeeping Specialist", "Accounting Assistant",
            "Accounts Payable Specialist", "Accounts Receivable Specialist",
        ],
        "must_mention": [
            "bookkeeper", "bookkeeping", "quickbooks", "xero", "reconciliation",
            "reconciliations", "accounts payable", "accounts receivable",
        ],
    },
    "Performance Marketing": {
        "enabled": True, "deep_results": 80, "normal_results": 40,
        "deep_searches": ["Performance Marketer", "Performance Marketing Specialist", "Media Buyer", "Paid Media Specialist"],
        "searches": [
            "Paid Ads Manager", "PPC Specialist", "Paid Search Specialist", "SEM Specialist",
            "Google Ads Specialist", "Meta Ads Specialist", "Facebook Ads Specialist",
            "Paid Social Specialist", "TikTok Ads", "Amazon PPC Specialist",
            "Growth Marketing Manager", "Digital Advertising Specialist",
            "Digital Marketing Specialist", "Agency Account Coordinator", "Amazon Ads Specialist",
            "Amazon Advertising Specialist",
        ],
        "must_mention": [
            "meta ads", "facebook ads", "instagram ads", "google ads", "adwords", "ppc",
            "paid social", "paid media", "paid search", "sem", "media buying",
            "facebook advertising", "tiktok ads", "linkedin ads", "youtube ads",
            "amazon ppc", "performance marketing", "paid acquisition", "roas",
        ],
    },
    "Virtual Assistant": {
        "enabled": True, "deep_results": 100, "normal_results": 30,
        "deep_searches": ["Virtual Assistant", "Executive Assistant"],
        "searches": [
            "Remote Assistant", "Administrative Assistant", "Admin Assistant",
            "Personal Assistant", "Operations Assistant", "Executive Support",
            "Data Entry Specialist", "Appointment Setter", "Scheduling Coordinator",
            "Real Estate Assistant", "Real Estate Virtual Assistant",
            "Transaction Coordinator", "Inside Sales Agent", "Leasing Assistant",
            "Listing Coordinator",
        ],
        "must_mention": [
            "virtual assistant", "executive assistant", "administrative assistant",
            "admin assistant", "personal assistant", "remote assistant",
            "operations assistant", "executive support", "data entry",
            "appointment setter", "appointment setting", "calendar management",
            "inbox management", "transaction coordinator", "inside sales agent",
            "leasing assistant", "leasing coordinator", "listing coordinator",
        ],
    },
    "Lead Generation": {
        "enabled": True, "deep_results": 80, "normal_results": 40,
        "deep_searches": ["Sales Development Representative", "Appointment Setter", "Lead Generation Specialist"],
        "searches": ["SDR", "Business Development Representative", "BDR", "Cold Caller", "Lead Generation Assistant",
                     "Outbound Caller", "Prospecting Specialist"],
        "must_mention": ["appointment setting", "appointment setter", "lead generation", "cold calling",
                         "cold call", "outbound calls", "prospecting", "booking appointments", "set appointments",
                         "sales development", "outbound", "pipeline", "book meetings", "booking meetings"],
    },
    "Social Media": {
        "enabled": True, "deep_results": 80, "normal_results": 40,
        "deep_searches": ["Social Media Coordinator", "Social Media Specialist"],
        "searches": ["Social Media Assistant", "Social Media Content Creator", "Community Coordinator"],
        "must_mention": ["social media", "instagram", "tiktok", "facebook", "content calendar", "community management"],
    },
    "Content Writing": {
        "enabled": True, "deep_results": 80, "normal_results": 40,
        "deep_searches": ["Content Writer", "Copywriter"],
        "searches": ["Blog Writer", "SEO Writer", "Content Specialist", "Ghostwriter"],
        "must_mention": ["content writing", "copywriting", "blog", "articles", "copy", "writing", "editorial"],
    },
    "Email Marketing": {
        "enabled": True, "deep_results": 60, "normal_results": 30,
        "deep_searches": ["Email Marketing Specialist"],
        "searches": ["Email Marketing Coordinator", "Email Marketing Assistant", "Klaviyo Specialist",
                     "Klaviyo Email Marketing", "Shopify Email Marketing"],
        "must_mention": ["email marketing", "klaviyo", "mailchimp", "email campaigns", "newsletter", "email automation"],
    },
    "Design & Video": {
        "enabled": True, "deep_results": 80, "normal_results": 40,
        "deep_searches": ["Content and Graphic Designer", "Graphic Designer", "Video Editor"],
        "searches": ["Content Creator Graphic Designer", "Junior Graphic Designer", "Canva Designer",
                     "Motion Graphics Designer", "Content Designer"],
        "must_mention": ["graphic design", "canva", "photoshop", "illustrator", "adobe", "video editing",
                         "premiere", "after effects", "capcut", "final cut", "figma"],
    },
    "Website Support": {
        "enabled": True, "deep_results": 60, "normal_results": 30,
        "deep_searches": ["WordPress Developer", "Shopify Specialist", "Web Developer"],
        "searches": ["Webflow Developer", "Website Coordinator", "Website Assistant", "Shopify Developer",
                     "Front End Developer", "App Developer"],
        "must_mention": ["wordpress", "shopify", "webflow", "elementor", "squarespace", "wix", "website updates",
                         "web develop", "front end", "front-end", "react", "javascript", "app develop"],
    },
    "Customer Service": {
        "enabled": True, "deep_results": 80, "normal_results": 30,
        "deep_searches": ["Customer Service Representative", "Customer Support Specialist"],
        "searches": [
            "Customer Support Representative", "Customer Care Representative",
            "Customer Experience Specialist", "Customer Success Associate",
            "Client Support Specialist", "Technical Support Representative",
            "Chat Support", "Email Support", "Call Center Representative",
            "Member Services Representative", "Remote Customer Service",
        ],
        "must_mention": [
            "customer service", "customer support", "customer care", "customer experience",
            "customer success", "client support", "client services", "technical support",
            "tech support", "help desk", "live chat", "chat support", "email support",
            "call center", "call centre", "inbound calls", "zendesk", "freshdesk", "intercom",
        ],
    },
}

# ---------- Recruiter / agency filter (add names anytime, lowercase) ----------
AGENCY_BLOCKLIST = [
    # job boards and gig marketplaces (not employers)
    "isarta", "goodwork", "teema", "tech ladies", "powertofly", "opentrain", "outlier", "invisible technologies",
    "handshake ai", "scale ai", "turing", "mercor", "outlier ai", "alignerr", "dataannotation", "data annotation tech",
    "braintrust", "toptal", "crossover", "remotasks", "micro1",
    "robert half", "insight global", "randstad", "adecco", "teksystems", "kforce",
    "aerotek", "kelly services", "manpower", "express employment", "beacon hill",
    "belay", "boldly", "wing assistant", "prialto", "time etc", "virtual staff finder",
    "hire overseas", "remote staff", "outsource", "upwork", "fiverr",
    "teleperformance", "concentrix", "alorica", "ttec", "sitel", "foundever",
    "hays", "reed", "michael page", "page group", "talution", "presales collective", "people force", "proxify",
    "crowdplat", "appen", "lionbridge",                     # 7 Dec: crowdsourced gig platforms
]
EOR_NAMES = {"gp", "globalizationpartners", "deel", "oysterhr", "oyster", "papayaglobal", "velocityglobal", "multiplier",
             "remotecom", "atlashxm", "safeguardglobal", "globalization"}
AGENCY_NAME_WORDS = [
    "staffing", "recruit", "talent", "placement", "workforce", "personnel",
    "headhunt", "executive search", "4rec", "recruitment",
]
AGENCY_PHRASES = [
    "on behalf of a client", "our partner is a", "our partner is an",
    "onsite/offshore", "onsite / offshore", "c2c", "corp to corp", "corp-to-corp", "our talent partner",
    "recruitment revolution",
    "for a client of ours", "client of ours",
]
# From 27 Nov: "our client" / "my client" only count when someone is being placed with that client
# ("our client is seeking", "on behalf of our client", "for our client,"). A company talking about
# "our clients" or "our client base" (GHL agencies, SaaS) is a direct employer, not a recruiter.
CLIENT_PLACEMENT_RE = re.compile(
    r"\b(?:on behalf of|for) (?:our|my|a) client\b(?!s|'s? (?:base|accounts?)|\s+(?:base|accounts?|portfolio|success|list|"
    r"roster|relationships?|services?|experience|work|needs|support|onboarding|communication|satisfaction))|"
    r"\b(?:our|my) client(?:'s\b|\s*,|\s+(?:is|has|seeks|requires|wants|needs an?|located|based|in the|a leading|"
    r"an? [\w-]+ (?:company|firm|agency|startup|business|brand|organization))\b|\s+\()", re.I)

# Extra agency signals, used to keep the OUTREACH list strictly to direct employers
STRICT_AGENCY_PHRASES = [
    "staffing agency", "staffing firm", "staffing company", "staffing partner", "recruitment agency",
    "recruiting agency", "recruiting firm", "recruitment firm", "talent agency", "placement agency",
    "talent acquisition partner", "client is seeking", "client is looking",
    "contract-to-hire", "contract to hire", "outsourcing company", "bpo",
    "we connect talent", "we place candidates", "hiring on behalf", "virtual assistant agency",
    "remote staffing", "offshore staffing", "we are a staffing", "we are a recruiting",
]
STRICT_INDUSTRY_WORDS = ["staffing", "recruit", "human resources services", "outsourcing", "employment"]

# ---------- Language filter ----------
OTHER_LANGUAGES = [
    "Dutch", "Flemish", "German", "French", "Spanish", "Italian", "Portuguese", "Polish",
    "Swedish", "Danish", "Norwegian", "Finnish", "Czech", "Hungarian", "Romanian", "Greek",
    "Arabic", "Turkish", "Hebrew", "Russian", "Ukrainian", "Mandarin", "Cantonese",
    "Japanese", "Korean", "Malay", "Tagalog",
]
REQUIRE_WORDS = ["fluent", "fluency", "native", "proficient", "proficiency", "required",
                 "must", "mandatory", "essential", "bilingual", "speaking", "speaker"]
PLUS_WORDS = ["plus", "preferred", "nice to have", "bonus", "advantage", "asset",
              "desirable", "beneficial", "helpful", "ideally"]

# ---------- Key skills (shown in the sheet and used in each custom note) ----------
# (name shown, words to look for in the job description)
SKILLS = [
    ("GHL", ["gohighlevel", "go high level", "highlevel", "ghl"]),
    ("appointment setting", ["appointment setting", "booking appointments", "set appointments"]),
    ("cold calling", ["cold calling", "cold call", "outbound calls"]), ("Instagram", ["instagram"]),
    ("TikTok", ["tiktok"]), ("content calendars", ["content calendar"]), ("copywriting", ["copywriting"]),
    ("blog posts", ["blog"]), ("Klaviyo", ["klaviyo"]), ("Mailchimp", ["mailchimp"]), ("Canva", ["canva"]),
    ("Photoshop", ["photoshop"]), ("Illustrator", ["illustrator"]), ("Premiere Pro", ["premiere"]),
    ("After Effects", ["after effects"]), ("CapCut", ["capcut"]), ("Figma", ["figma"]),
    ("Webflow", ["webflow"]), ("Elementor", ["elementor"]),
    ("HubSpot", ["hubspot"]), ("Salesforce", ["salesforce"]), ("Zoho", ["zoho"]),
    ("Keap", ["keap", "infusionsoft"]), ("ActiveCampaign", ["activecampaign"]),
    ("Pipedrive", ["pipedrive"]), ("Zapier", ["zapier"]), ("Make", ["make.com", "integromat"]),
    ("n8n", ["n8n"]), ("Airtable", ["airtable"]), ("AI agents", ["ai agent", "ai agents"]),
    ("chatbots", ["chatbot", "chatbots", "voiceflow"]), ("voice AI", ["voice agent", "voice ai", "vapi", "retell"]),
    ("OpenAI", ["openai", "chatgpt", "gpt-4", "gpt api"]), ("APIs and webhooks", ["webhook", "webhooks", "api integration", "api integrations"]),
    ("funnels", ["funnel", "funnels"]), ("landing pages", ["landing page", "landing pages"]),
    ("SMS campaigns", ["sms"]), ("email campaigns", ["email campaign", "email campaigns", "email marketing", "drip"]),
    ("workflows", ["workflow", "workflows", "automations"]), ("pipelines", ["pipeline management", "pipelines"]),
    ("lead routing", ["lead routing"]), ("forecasting", ["forecasting", "forecast"]), ("attribution", ["attribution"]),
    ("dashboards", ["dashboards", "reporting dashboards"]),
    ("Meta Ads", ["meta ads", "facebook ads", "instagram ads", "facebook advertising"]),
    ("Google Ads", ["google ads", "adwords", "google search ads"]), ("TikTok Ads", ["tiktok ads"]),
    ("LinkedIn Ads", ["linkedin ads"]), ("PPC", ["ppc", "paid search"]), ("ROAS", ["roas"]),
    ("creative testing", ["creative testing", "a/b testing", "ab testing"]), ("GA4", ["ga4", "google analytics"]),
    ("retargeting", ["retargeting", "remarketing"]), ("Shopify", ["shopify"]),
    ("SEMrush", ["semrush"]), ("Ahrefs", ["ahrefs"]), ("Search Console", ["google search console", "search console"]),
    ("keyword research", ["keyword research"]), ("link building", ["link building", "backlinks"]),
    ("technical SEO", ["technical seo", "site audits", "site audit"]), ("on-page SEO", ["on-page", "on page seo"]),
    ("local SEO", ["local seo", "google business profile", "gmb"]), ("WordPress", ["wordpress"]),
    ("QuickBooks", ["quickbooks", "qbo"]), ("Xero", ["xero"]), ("month-end close", ["month-end", "month end close"]),
    ("reconciliations", ["reconciliation", "reconciliations", "reconcile"]), ("payroll", ["payroll", "gusto"]),
    ("payables", ["accounts payable"]), ("receivables", ["accounts receivable"]), ("invoicing", ["invoicing", "invoices"]),
    ("sales tax", ["sales tax"]), ("financial reports", ["financial statements", "financial reporting", "p&l"]),
    ("calendar management", ["calendar management", "calendar"]), ("inbox management", ["inbox management", "inbox", "email management"]),
    ("scheduling", ["scheduling", "appointment setting", "appointments"]), ("data entry", ["data entry"]),
    ("travel booking", ["travel arrangements", "travel booking"]), ("transaction coordination", ["transaction coordination", "transaction coordinator"]),
    ("CRM updates", ["crm updates", "updating the crm", "crm data"]), ("research", ["research"]),
    ("social media", ["social media"]), ("Google Workspace", ["google workspace", "g suite"]),
    ("phone support", ["phone support", "inbound calls", "answering calls", "phone calls"]),
    ("live chat", ["live chat", "chat support"]), ("email support", ["email support"]),
    ("Zendesk", ["zendesk"]), ("Freshdesk", ["freshdesk"]), ("Intercom", ["intercom"]), ("Gorgias", ["gorgias"]),
    ("ticketing", ["ticketing", "tickets"]), ("returns and refunds", ["returns", "refunds"]),
    ("order support", ["order status", "order issues", "orders"]),
    # Tech tools (re: = exact-case pattern, so "react quickly" or "the Go team" are not skills)
    ("Python", ["python"]), ("TypeScript", ["typescript"]), ("JavaScript", ["javascript"]),
    ("React Native", ["react native"]), ("React", ["reactjs", "react.js", "re:(?<![.!?] )(?<=[ ,(/])React\\b(?! Native)"]),
    ("Next.js", ["next.js", "nextjs"]), ("Node.js", ["node.js", "nodejs"]), ("Angular", ["re:\\bAngular(?:JS)?\\b"]),
    ("Vue.js", ["vue.js", "vuejs", "re:\\bVue\\b"]), ("Django", ["django"]), ("Flask", ["re:\\bFlask\\b"]),
    ("FastAPI", ["fastapi"]), ("Laravel", ["laravel"]), ("PHP", ["re:\\bPHP\\b"]),
    ("Ruby on Rails", ["ruby on rails", "re:\\bRails\\b"]), ("Golang", ["golang", "re:\\bGo\\b(?= ?[,/)]| and| or)"]),
    ("Java", ["re:\\bJava\\b(?!Script| Script)"]), (".NET", ["dotnet", "asp.net", "re:\\.NET\\b"]),
    ("C#", ["re:\\bC#"]), ("Kotlin", ["kotlin"]), ("Swift", ["re:\\bSwift(?:UI)?\\b"]), ("Flutter", ["flutter"]),
    ("AWS", ["re:\\bAWS\\b", "amazon web services"]), ("Azure", ["re:\\bAzure\\b"]),
    ("GCP", ["re:\\bGCP\\b", "google cloud"]), ("Docker", ["docker"]), ("Kubernetes", ["kubernetes", "k8s"]),
    ("Terraform", ["terraform"]), ("CI/CD", ["ci/cd", "re:\\bCI\\b ?pipelines?"]), ("PostgreSQL", ["postgresql", "postgres"]),
    ("MySQL", ["mysql"]), ("MongoDB", ["mongodb"]), ("SQL", ["re:\\bSQL\\b"]), ("GraphQL", ["graphql"]),
    ("REST APIs", ["rest api", "rest apis", "restful"]), ("Selenium", ["selenium"]), ("Cypress", ["re:\\bCypress\\b"]),
    ("Playwright", ["playwright"]), ("Jest", ["re:\\bJest\\b"]), ("Postman", ["re:\\bPostman\\b"]),
    ("Power BI", ["power bi"]), ("Tableau", ["tableau"]), ("Snowflake", ["re:\\bSnowflake\\b"]),
    ("dbt", ["re:\\bdbt\\b"]), ("Spark", ["re:\\b(?:Apache )?Spark\\b"]), ("Airflow", ["airflow"]),
    ("PyTorch", ["pytorch"]), ("TensorFlow", ["tensorflow"]), ("LLMs", ["llm", "llms", "large language model"]),
    ("Pandas", ["re:\\bpandas\\b"]),
]
SKILL_REGEXES = None  # built on first use

# ---------- Location-locked filter ----------
# Jobs that REQUIRE the person to live in a specific country / place are skipped,
# even if the job is remote ("must be located in the US", "Remote (US only)", "UK residents only").
_PLACES = (r"(?:US|U\.S\.?|USA|U\.S\.A\.?|United States|UK|U\.K\.?|United Kingdom|EU|Europe|Canada|Germany|"
           r"Australia|New Zealand|UAE|Singapore|Ireland|Netherlands|France|Spain|Switzerland|"
           r"Saudi Arabia|Qatar|Malaysia|Hong Kong|South Africa|North America|Sweden|Denmark|APAC|Asia Pacific|EST|PST|CST)")
LOCATION_LOCK_PATTERNS = [
    re.compile(r"\bsingaporeans?\s+(?:and|or|/)\s+(?:singapore\s+)?(?:prs?|permanent residents?)\b", re.I),
    re.compile(r"\b(?:strictly\s+)?(?:americans?|canadians?|british|uk|singaporeans?|malaysians?|australians?|"
               r"irish|dutch|german|swedish|danish)\s+(?:candidates?|applicants?|citizens?|residents?)"
               r"\s+only\b", re.I),
    re.compile(r"\b[Mm]ust\s+(?:be\s+)?(?:currently\s+)?(?:located|based|residing|reside|live|living)\s+(?:in|within)\s+(?:the\s+)?[A-Z]"),
    re.compile(r"\b" + _PLACES + r"[\s-]*(?:based\s+)?(?:residents?|citizens?|candidates?|applicants?|persons?)\s+only\b", re.I),
    re.compile(r"\b(?:only|exclusively)\s+(?:open\s+to|accepting|considering|hiring)\s+(?:candidates|applicants|people|those|individuals)"
               r"\s+(?:who\s+(?:are|live)\s+)?(?:located|based|residing|living|in|from)\b", re.I),
    re.compile(r"\(\s*" + _PLACES + r"[\s-]*(?:based\s+)?only\s*\)", re.I),
    re.compile(r"\b" + _PLACES + r"[\s-]*based\s+only\b", re.I),
    re.compile(r"\b(?:remote|work from home|wfh)\W{1,3}" + _PLACES + r"[\s-]*only\b", re.I),
    re.compile(r"\b[Mm]ust\s+(?:be\s+)?(?:a\s+)?(?:US|U\.S\.|UK|Canadian|American|German|Australian)\s+(?:citizen|resident)"),
    re.compile(r"\bcandidates?\s+(?:must|need to|should)\s+(?:be\s+)?(?:located|based|residing)\s+in\b", re.I),
    # from 30 Nov: "Currently reside in the United States", "Must currently reside and be authorized to work in the US"
    re.compile(r"\bcurrently (?:reside|live|living|residing|located|based) in (?:the )?" + _PLACES, re.I),
    re.compile(r"\bmust (?:currently )?(?:reside|live) and be (?:legally )?authori[sz]ed to work in\b", re.I),
]

# Only CLEAR office requirements count (not "on-site training" or "in-person retreat")
STRONG_ONSITE = ["on-site role", "onsite role", "on-site position", "onsite position", "fully on-site",
                 "fully onsite", "100% on-site", "100% onsite", "in-office role", "in office role",
                 "in-office position", "must work on-site", "must work onsite", "must be in the office",
                 "must work from our office", "work from our office", "report to our office", "on-site in ",
                 "onsite in ", "days a week in the office", "days a week in office", "days per week in office",
                 "days in the office", "this is an in-person", "in-person role", "in-person position",
                 "must be able to commute", "must reside within", "not a remote", "no remote"]
STRONG_ONSITE_RE = re.compile(r"\b(?:on[- ]?site|in[- ]office|in[- ]person)\b[^.]{0,60}\b(?:role|position|job|opportunity)\b"
                              r"|\b(?:role|position|job) is (?:fully |100% )?(?:on[- ]?site|in[- ]office|in[- ]person)\b", re.I)
STRONG_HYBRID = ["hybrid role", "hybrid position", "hybrid schedule", "hybrid work", "this is a hybrid"]
STRONG_REMOTE = ["fully remote", "100% remote", "remote position", "remote role", "work from anywhere",
                 "remote-first", "this is a remote", "remote opportunity", "work remotely", "remote job",
                 "fully-remote", "remote-only", "completely remote", "remote work from home"]
# Strongest offshore signal: the employer is open to people outside the US
WORLDWIDE_RE = re.compile(r"work from anywhere|anywhere in the world|worldwide|world-wide|international "
                          r"(?:candidates|applicants|contractors|talent)|"
                          r"any time ?zone|all time ?zones|"
                          r"\basync(?:hronous)?\b|offshore|overseas", re.I)
# Hard local requirements: the job cannot be done from Pakistan
HARD_LOCAL_RE = re.compile(r"american accent|native (?:us|u\.s\.|american) english|us english accent|"
                           r"\bw-?2 (?:only|employee|employment|position|role)\b|"
                           r"must be (?:a )?(?:u\.?s\.?|united states|us) citizen|"
                           r"(?:u\.?s\.?|us) citizenship (?:is )?required|security\s+clearance|\bactive cac\b|"
                           r"must (?:live|reside|be located|be based) (?:in|within|near)|local (?:candidates|applicants) only|"
                           r"must hold an? (?:active |valid )?(?:insurance|real estate|nursing|cpa|state) licen[sc]e|"
                           r"relocat\w*[^.]{0,50}\b(?:expected|required|mandatory|necessary)|(?:expected|required|must|need) to relocate|"
                           r"\b(?:willing|able)(?: and (?:willing|able))? to relocate\b|\b(?:[1-9]|1[0-2])[- ]week contract\b|"
                           r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)[- ]weeks?(?:,? freelance)? contract\b|"
                           r"\bcontract\s*:\s*(?:[1-9]|1[0-2]|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)[- ]weeks?\b|"
                           r"location:\s*[^.\n]{0,40}\(\s*required\s*\)|"
                           r"\bremote (?:with)?in (?:the state of )?(?:california|texas|florida|new york|ontario|quebec|alberta|"
                           r"british columbia|washington|illinois|georgia|colorado|arizona|ohio|pennsylvania|virginia|"
                           r"north carolina|new jersey|massachusetts|michigan|oregon|utah|nevada|tennessee)\b|"
                           r"\bvalid (?:work )?visa to work in\b|\bremote\s*[-–—,]\s*(?:texas|california|florida|new york|ohio|georgia|illinois|pennsylvania|arizona|colorado|washington|virginia|north carolina|new jersey|massachusetts|michigan|tennessee|utah|oregon|nevada|ontario|alberta|british columbia|quebec)\b|\bbased in new zealand,? with a valid\b|\(\s*w-?2\b|\bw-?2 contract\b|"
                           r"\bresidents only\b|\(\s*in [a-z .]{2,30} only\s*\)|\b(?:remote|open to candidates)[^.]{0,25}\bin "
                           r"(?:canada|the us|the u\.s\.|the uk|texas|california|florida|australia) only\b", re.I)
# Remote, but only for people in one city ("remote/work-from-home in Fort Worth, Texas", "Remote in Charlotte, NC")
CITY_LOCK_RE = re.compile(r"\b(?:[Rr]emote|REMOTE|[Ww]ork[- ]from[- ]home|WFH)\b[^.\n]{0,25}\bin [A-Z][a-z]+(?: [A-Z][a-z]+){0,2},"
                          r"\s*(?:[A-Z]{2}\b|[A-Z][a-z]+)")
# Only candidates in certain states, or only citizens / permanent residents
STATE_LOCK_RE = re.compile(r"\b(?:open to|only|accepting|considering) (?:candidates|applicants|people)\s+(?:who are |currently )?"
                           r"(?:based|located|residing|living) in (?:the )?(?:states? of )?(?:alabama|alaska|arizona|arkansas|"
                           r"california|colorado|connecticut|delaware|florida|georgia|hawaii|idaho|illinois|indiana|iowa|kansas|"
                           r"kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana|"
                           r"nebraska|nevada|new hampshire|new jersey|new mexico|new york|north carolina|north dakota|ohio|"
                           r"oklahoma|oregon|pennsylvania|rhode island|south carolina|south dakota|tennessee|texas|utah|vermont|"
                           r"virginia|washington|west virginia|wisconsin|wyoming|ontario|quebec|british columbia|alberta|"
                           r"new south wales|victoria|queensland|the tri-state|the bay area|greater \w+)\b|"
                           r"\bonly candidates (?:based|located|residing) in\b|\bwho hold (?:australian|canadian|new zealand|british|"
                           r"uk|us|american|irish|singapore(?:an)?) citizenship\b|"
                           r"\b(?:citizens?|citizenship) or permanent residen\w*\b[^.]{0,30}\b(?:only|required|must)\b", re.I)
# Commission-only, MLM, "partner / co-founder" and paid-task posts are not real hires
NOT_A_HIRE_TITLE_RE = re.compile(r"commission|\bprovision\b|training provided|co-?founder|\bequity\b|\bpartner\b(?! (?:success|marketing|manager|"
                                 r"relations|account))|paid (?:data )?task|data task|representative needed|\bcloser\b|"
                                 r"high[- ]ticket|financial (?:professional|advisor|representative)|insurance (?:agent|producer)|"
                                 r"no licen[sc]e|licen[sc]e to start|(?:business|income|career) opportunity|\b(?:agency|business) owner\b|professional development[^|]{0,40}consultant|"
                                 r"client engagement consultant|^apply now\b|scholarships?",
                                 re.I)
NOT_A_HIRE_DESC_RE = re.compile(r"commission[- ]only|commission[- ]based|100% commission|straight commission|"
                                r"equity[- ]only|unpaid|no base (?:pay|salary)|uncapped commission|independent business opportunity|"
                                r"self[- ]employed[^.\n]{0,40}(?:opportunity|commission|business owner)|provisionsbasis|100 ?% provision|"
                                r"reine[rn]? provision|uncapped (?:earning|income)|(?:life|health|life & health|insurance) (?:& health )?"
                                r"insurance licen[sc]e|around your studies|one[- ]call close|elite closer|protection plans|"
                                r"uncapped (?:bonus|bonuses|expandability)|proven online business|online business solutions|"
                                r"business development opportunity|\bindependent role\b|personal and professional development sector|"
                                r"relationship[- ]based business|\bwhile studying\b|looking for [^.\n]{0,40}\bstudents\b|"
                                r"\bstudents only\b|\bcontributors pitch\b|under (?:their|your) own byline|build a real portfolio", re.I)
# From 30 Nov: recruiters and staffing firms that don't say "agency"
RECRUITER_DESC_RE = re.compile(
    r"\bwe(?:'re| are) recruiting (?:an?|for)\b[^.\n]{0,90}?\bfor (?:an?|one of)\b|\b(?:this )?role is recruited by\b|"
    r"\brecruited by\b|\bnearshore (?:it |tech |engineering |software |development )?(?:teams?|talent|staffing|developers)\b|"
    r"\bstaff augmentation\b|\bfreelance contractor with\b|"
    r"\b(?:ea|executive assistant|assistant|va|bookkeeper|developer)s? to support (?:the |an? )?[\w -]{0,40}\bat an? "
    r"[\w -]{0,30}(?:fund|firm|company|client|startup|business|agency)\b|\bfractional (?:eas?|executive assistants?)\b", re.I)
IT_INDUSTRY_RE = re.compile(r"it services|it consulting|information technology & services|information technology and services", re.I)
# IT services firms that resell staff to their clients
IT_STAFFING_NAME_RE = re.compile(r"\b(?:it solutions|infotech|info tech|technologies|tech solutions|softech|softsol|"
                                 r"technology solutions|"
                                 r"consulting|consultancy|staffing)\b", re.I)
# Small-business clue for companies whose size is unknown
TINY_CLUE_RE = re.compile(r"small (?:business|team|company|firm|family)|family[- ]owned|owner[- ]operated|"
                          r"solo(?:preneur)?|boutique|our founder|the founder|work directly with (?:the )?(?:founder|owner|ceo)|"
                          r"report(?:ing)? (?:directly )?to (?:the )?(?:founder|owner|ceo)", re.I)
HARD_LOCAL_TITLE_RE = re.compile(r"american accent|\bw-?2\b|\benterprise\b|\bregistered\b|physician|neurolog|"
                                 r"\bnurse\b|\brn\b|dietitian|therapist|attorney|lawyer|pharmacist|dentist|"
                                 r"psycholog|counselor|clinician|\bmd\b|\bcpa\b|ai (?:training|trainer|finance review|"
                                 r"review)|\brlhf\b|annotat|\b(?:us|u\.s\.|usa|uk|canada)[- ]based\b|\blicensed\b|\bhotel\b|"
                                 r"guest (?:experience|service|services)|front desk|concierge|"
                                 r"(?:radio|patho|cardio|dermato|onco|anesthesio|uro|gastroentero|ophthalmo|hemato|"
                                 r"nephro|pulmono)logist|teleradiolog|psychiatr|surgeon|veterinar|optometr|chiropract|"
                                 r"paramedic|hygienist|midwi|sonograph|pharmacy tech|\bdoctor\b|\bdvm\b|\bdds\b|"
                                 r"\blpn\b|\bcna\b|\bcrna\b|\bemt\b|"
                                 r"\b(?:house |home |commercial |residential )?clean(?:er|ers|ing specialist|ing technician|"
                                 r"ing crew)\b|janitor|housekeep|\bramp (?:agent|operations)|\bmining\b|\bminers?\b|"
                                 r"\bteachers?\b|\beducators?\b|special education|\b[a-z]{2} certified\b|"
                                 r"\binstallers?\b|\binstallation (?:tech|crew)|general labou?r|\blabou?rers?\b|"
                                 r"personal trainers?|fitness (?:coach|instructor)|clearance required|security clearance|secret clearance|"
                                 r"top secret|\bts/sci\b|security cleared|\bclearance\b|\btutors?\b|\btutoring\b|research contributor|desktop support|"
                                 r"\bai research(?! (?:engineer|scientist))|research consultant|\bai\b[^|]{0,40}\b(?:evaluator|rater)\b|"
                                 r"interpreter|translator|\bbilingual\b|\bplc\b|\bscada\b|industrial controls|controls (?:engineer|technician)|"
                                 r"drone (?:operator|pilot)|insurance broker|unit trust|capacity building officer|"
                                 r"electrical (?:and|&) instrumentation|\be&i\b|ultrasonic|non[- ]destructive|\bndt\b|financial planner|travel (?:consultant|agent|advisor)|"
                                 r"cruise (?:consultant|specialist|expert)|\btraders?\b|real estate agent|\brealtors?\b|estate agent|"
                                 r"letting agent|legal executive|\bsolicitors?\b|\bbarristers?\b|conveyancer|\bcac\b|\bactors?\b|\bactress(?:es)?\b|\bfield service\b|\bplumbers?\b|\belectricians?\b|\bhvac tech|\bcarpenters?\b|\bwelders?\b|"
                                 r"\bmechanics?\b|\broofers?\b|\breporters?\b|\bjournalists?\b|\bcorrespondents?\b", re.I)
# AI gig marketplaces (named in the post) and "contributor" gigs: not real hires
AI_GIG_DESC_RE = re.compile(r"\b(?:mercor|outlier ?ai|outlier\.ai|alignerr|micro1|dataannotation|data annotation tech|remotasks|"
                            r"invisible technologies|handshake ai)\b|"
                            r"\beligible contributors\b|\bcontributors? must\b|\bapproved country\b|"
                            r"\b(?:as an?|our) (?:ai )?(?:expert )?contributors?\b", re.I)
# Car dealerships: on-site BDC and service desks, they rarely hire remote staff
DEALER_TITLE_RE = re.compile(r"\bbdc\b", re.I)
DEALER_NAME_RE = re.compile(r"\b(?:subaru|toyota|honda|nissan|hyundai|mazda|chevrolet|chevy|volkswagen|lexus|acura|"
                            r"infiniti|jeep|chrysler|dodge|buick|cadillac|gmc|mitsubishi|porsche|audi|bmw|"
                            r"mercedes[- ]benz|cdjr)\b|\bauto (?:group|mall|plaza)\b|\bmotors\b", re.I)

# Scam-style or junk posts (home-based travel booking, "No Experience Needed", event recruiting ads)
JUNK_COMPANIES = {"dreamscape", "premierdestinationgroup", "torentify",
                 # From 9 Dec: placeholder company names, not real employers
                 "retired", "selfemployed", "freelance", "freelancer", "confidential", "stealth", "stealthstartup",
                 "unemployed", "student", "na", "none", "private", "independent"}
JUNK_TITLE_RE = re.compile(r"no experience (?:needed|required|necessary)|vacation booking|help us grow our|join our (?:talent )?(?:network|community|pool)|"
                           r"talent (?:network|pool|community)\b|management trainee|travel associate|let[\u2019']?s (?:connect|meet) at|meet us at|"
                           r"visit (?:us|our booth) at|career fair|job fair|hiring event|travel bookings?\b|"
                           r"data entry[^|]*(?:work from home|\bwfh\b)|build (?:a|your) schedule|schedule that works|"
                           r"^(?:work from home|wfh) and\b|^apply now\b|scholarships|grants closing|"
                           r"^online entry[- ]level\b|\b(?:football|soccer|sports?|cricket|rugby|basketball) (?:writers?|bloggers?)\b|"
                           r"\b(?:illustration|illustrators?|artists?|talent|literary) agents?\b", re.I)
TITLE_TAG_RE = re.compile(r"^(?:100%\s*|fully\s+)?(?:remote|online|virtual|work from home|wfh)(?:\s*\(.*\))?$|"
                          r"^entry[- ]level$|^(?:part|full)[- ]time$|^hiring (?:now|immediately)$|^immediate start$|"
                          r"^flexible (?:hours|schedule)$|^weekly pay$|^no experience.*$", re.I)


def junk_post(title, company):
    """True for scam-style posts: known junk companies, 'No Experience Needed', titles packed with tags.
    Also car dealerships (on-site BDC / service desks)."""
    if DEALER_TITLE_RE.search(title) or DEALER_NAME_RE.search(str(company or "")):
        return True
    if re.search(r"\bcic\b|\binternships?\b", str(company or ""), re.I):
        return True                                    # community interest companies, internship placement firms
    co = re.sub(r"(?:llc|inc)$", "", re.sub(r"[^a-z0-9]", "", str(company or "").lower()))
    if co in JUNK_COMPANIES:
        return True
    if JUNK_TITLE_RE.search(title):
        return True
    parts = [x.strip() for x in title.split("|")]
    return len(parts) >= 3 and sum(1 for x in parts if TITLE_TAG_RE.match(x)) >= 2


# Companies based outside the US: foreign LinkedIn page (ng.linkedin.com, dk.linkedin.com...) or foreign head office
FOREIGN_PAGE_RE = re.compile(r"^https?://([a-z]{2})\.linkedin\.com/", re.I)
FOREIGN_HQ_RE = re.compile(r"\b(?:england|scotland|wales|united kingdom|london|canada|ontario|quebec|british columbia|"
                           r"alberta|toronto|vancouver|india|pakistan|nigeria|lagos|philippines|australia|germany|"
                           r"france|netherlands|spain|italy|ireland|denmark|copenhagen|sweden|norway|finland|poland|"
                           r"portugal|switzerland|austria|belgium|israel|united arab emirates|dubai|singapore|"
                           r"south africa|kenya|egypt|brazil|mexico|argentina|colombia|chile|peru|japan|china|"
                           r"hong kong|korea|vietnam|indonesia|malaysia|new zealand|turkey|romania|ukraine|czech|"
                           r"greece|hungary|bangladesh|sri lanka|saudi arabia|qatar|estonia|lithuania|latvia|"
                           r"bulgaria|serbia|croatia|cyprus|malta|luxembourg|"
                           r"beijing|shanghai|shenzhen|guangzhou|hangzhou|xi'?an|shaanxi|guangdong|zhejiang|jiangsu|"
                           r"chengdu|wuhan|tianjin|nanjing|bangalore|bengaluru|mumbai|new delhi|hyderabad|pune|"
                           r"chennai|kolkata|noida|gurgaon|gurugram|ahmedabad|karnataka|maharashtra|telangana|"
                           r"tamil nadu|manila|cebu|makati|quezon|davao|taguig|pasig|lahore|karachi|islamabad|"
                           r"rawalpindi|faisalabad)\b", re.I)
# A Chinese city in the company name ("Xi'an KINGWELL OILFIELD") is a foreign company too
FOREIGN_NAME_RE = re.compile(r"\b(?:xi'?an|shaanxi|shenzhen|guangzhou|shanghai|beijing|hangzhou|zhejiang|guangdong)\b|"
                             r"\bprivate limited\b|\bpvt\.?\s*ltd\b|\(pvt\)", re.I)   # Pvt Ltd: South Asian company


CANADA_HQ_RE = re.compile(r"\b(?:canada|ontario|quebec|british columbia|alberta|manitoba|saskatchewan|nova scotia|"
                          r"new brunswick|newfoundland|prince edward island|toronto|vancouver|montreal|calgary|"
                          r"ottawa|edmonton|winnipeg|mississauga|halifax|victoria|waterloo|kitchener|hamilton)\b", re.I)
UK_HQ_RE = re.compile(r"\b(?:united kingdom|england|scotland|wales|northern ireland|london|manchester|birmingham|"
                      r"leeds|glasgow|edinburgh|bristol|liverpool|sheffield|newcastle|nottingham|leicester|"
                      r"cardiff|belfast|cambridge|oxford|brighton|reading|southampton|milton keynes)\b", re.I)
REGION_PAGE = {"Canada": "ca", "UK": "uk", "Singapore": "sg", "Malaysia": "my", "Australia": "au", "New Zealand": "nz",
               "Ireland": "ie", "Netherlands": "nl", "Germany": "de", "Sweden": "se", "Denmark": "dk"}
# Head office in the searched country (new regions)
REGION_HQ_RE = {
    "Singapore": re.compile(r"\bsingapore\b", re.I),
    "Malaysia": re.compile(r"\b(?:malaysia|kuala lumpur|selangor|penang|johor|petaling jaya|cyberjaya|putrajaya|"
                           r"shah alam|subang jaya)\b", re.I),
    "Australia": re.compile(r"\b(?:australia|sydney|melbourne|brisbane|perth|adelaide|canberra|hobart|darwin|"
                            r"gold coast|new south wales|queensland|tasmania|victoria)\b", re.I),
    "New Zealand": re.compile(r"\b(?:new zealand|auckland|wellington|christchurch|hamilton|dunedin|tauranga)\b", re.I),
    "Ireland": re.compile(r"(?<!northern )\b(?:ireland|dublin|cork|galway|limerick|waterford)\b", re.I),
    "Netherlands": re.compile(r"\b(?:netherlands|holland|amsterdam|rotterdam|utrecht|the hague|eindhoven|groningen|"
                              r"haarlem|leiden|delft)\b", re.I),
    "Germany": re.compile(r"\b(?:germany|deutschland|berlin|munich|m\u00fcnchen|hamburg|frankfurt|cologne|k\u00f6ln|"
                          r"stuttgart|d\u00fcsseldorf|dusseldorf|leipzig|dresden|bavaria|bayern)\b", re.I),
    "Sweden": re.compile(r"\b(?:sweden|stockholm|gothenburg|g\u00f6teborg|malm\u00f6|malmo|uppsala)\b", re.I),
    "Denmark": re.compile(r"\b(?:denmark|copenhagen|k\u00f8benhavn|aarhus|odense|aalborg)\b", re.I),
}
# Worldwide-hiring posts may come from a company anywhere, except lower-cost markets (competitors, not buyers)
LOW_COST_HQ_RE = re.compile(r"\b(?:india|pakistan|bangladesh|sri lanka|philippines|nigeria|vietnam|indonesia|egypt|"
                            r"kenya|bangalore|bengaluru|mumbai|new delhi|delhi|hyderabad|pune|chennai|kolkata|noida|"
                            r"gurgaon|gurugram|ahmedabad|manila|cebu|makati|lahore|karachi|islamabad|lagos|dhaka)\b", re.I)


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


def foreign_company(company_url, company="", region="USA", worldwide=False):
    """True when the company is based outside the region being searched.
    USA: US companies. Canada: Canadian or US companies. UK: UK companies.
    New regions (Singapore ... Denmark): companies in that country, or, when the post hires worldwide,
    a company anywhere except lower-cost markets."""
    if FOREIGN_NAME_RE.search(str(company or "")):
        return True
    url = str(company_url or "").split("?")[0].rstrip("/")
    if region in REGION_HQ_RE:
        hq = COMPANY_HQ.get(url, "")
        m = FOREIGN_PAGE_RE.match(url)
        page = m.group(1).lower() if m else ""
        if worldwide:
            return bool(LOW_COST_HQ_RE.search(hq)) or page in ("in", "pk", "bd", "ph", "ng", "lk", "vn", "id", "eg")
        if page and page != REGION_PAGE[region]:
            return True
        return bool(hq) and not REGION_HQ_RE[region].search(hq)
    m = FOREIGN_PAGE_RE.match(url)
    if m and m.group(1).lower() != REGION_PAGE.get(region, ""):
        return True
    hq = COMPANY_HQ.get(url, "")
    if not hq:
        return False
    if region == "Canada":
        return not (CANADA_HQ_RE.search(hq) or US_HQ_RE.search(hq)) and bool(FOREIGN_HQ_RE.search(hq))
    if region == "UK":
        return not UK_HQ_RE.search(hq)
    return bool(FOREIGN_HQ_RE.search(hq) and not US_HQ_RE.search(hq))


# Strong "we hire outside the US" signal (lets a plain "Manager" title through at 1-10 staff companies)
MANAGER_SIGNAL_RE = re.compile(r"work from anywhere|anywhere in the world|worldwide|world-wide|international "
                               r"(?:candidates|applicants|contractors|talent)|any time ?zone|all time ?zones|"
                               r"offshore|overseas|\blatam\b|latin america|philippines", re.I)

# Searches where any outsourceable role counts (only the hard no's apply)
OPEN_CATEGORIES = {"General Remote", "Worldwide Hiring", "Tech Web & Mobile", "Tech QA & DevOps", "Tech AI & Data",
                   "E-commerce Support", "Video & Content", "No-Code & CRM Tech", "AI & Automation", "Remote Roles",
                   "Design, Product & Delivery", "Small Business Marketing", "Sweden Tech", "Remote Boards",
                   "Other Remote", "More Remote Roles"}        # old names kept so older runs still read the same

# Tech roles: "Senior" / "Sr" / "Lead" / "Staff" / "Principal" allowed at 1-50 staff (Director, Head, VP stay blocked)
TECH_TITLE_RE = re.compile(r"developer|engineer|programmer|full[- ]?stack|front[- ]?end|back[- ]?end|devops|"
                           r"\bqa\b|\bsdet\b|data (?:analyst|engineer|scientist)", re.I)


def on_li_site(row):
    return str(row.get("site") or "linkedin").lower() in ("linkedin", "", "nan")


def tech_senior(title):
    return bool(TECH_TITLE_RE.search(title) and is_senior(title)
                and not is_senior(re.sub(r"\b(?:senior|sr\.?|lead|staff|principal)\b", " ", title, flags=re.I)))


HUBSPOT_RE = re.compile(r"hub\s?spot", re.I)

ONSITE_PHRASES = [
    "on-site", "onsite", "on site", "in office", "in-office", "in person",
    "in-person", "must be able to commute", "must reside within",
]
# ==================================================================

WEBAPP_URL = os.environ["SHEET_WEBAPP_URL"]
TOKEN = os.environ["SHEET_TOKEN"]
ONLY_CATEGORY = os.environ.get("CATEGORY", "").strip()
ONLY_REGION = os.environ.get("REGION", "").strip()
WORK_ORDER = {"Remote": 0, "Remote (LinkedIn filter)": 1, "Not confirmed": 2, "Not stated": 3, "Hybrid": 4,
              "On-site": 5}
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126 Safari/537.36"}
SIZE_CACHE = {}


def build_regex(keyword):
    parts = [re.escape(p) for p in re.split(r"[\s-]+", keyword.strip()) if p]
    return re.compile(r"\b" + r"[\s-]*".join(parts) + r"\b", re.IGNORECASE)


GHL_REGEXES = [build_regex(k) for k in GHL_TERMS]
LANG_RE = re.compile(r"\b(" + "|".join(OTHER_LANGUAGES) + r")\b")  # case-sensitive on purpose


def text(value):
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value)


ROLE_NOUN = re.compile(r"\b(?:specialist|manager|coordinator|assistant|rep|representative|associate|executive|"
                       r"writer|designer|editor|bookkeeper|accountant|clerk|agent|strategist|analyst|developer|"
                       r"admin|administrator|officer|expert|consultant|marketer|producer|creator|technician|"
                       r"generalist|setter|caller|virtual assistant)s?\b", re.I)


def is_emoji_char(ch):
    """Emojis and picture symbols only; letters and normal punctuation like @ & . stay."""
    o = ord(ch)
    return unicodedata.category(ch) in ("So", "Cs") or 0xFE00 <= o <= 0xFE0F or o == 0x200D or 0x1F000 <= o <= 0x1FAFF


def clean_company(name):
    """Company name for messages: drops emojis and decorative symbols ("Citizen Agency 🐻" -> "Citizen Agency")."""
    out = "".join(ch for ch in str(name or "") if not is_emoji_char(ch))
    out = re.sub(r"\s{2,}", " ", out).strip()
    short = re.sub(r"(?:,?\s+(?:inc|llc|l\.l\.c|ltd|corp|corporation|pllc|llp|lp)\.?)+$", "", out, flags=re.I).strip()
    return short or out or str(name or "").strip()


def short_role(title):
    clean = re.sub(r"^[^\w]+", "", title)                       # drop leading emojis/symbols
    clean = re.sub(r"^(?:remote|hybrid|on-?site)\s*[|:\-–—]\s*", "", clean, flags=re.I)  # "Remote | ..."
    clean = re.split(r"\s+@\s+|\s+at\s+[A-Z]", clean)[0]          # "... @ Company" / "... at Company"
    # "Paid Search / Paid Social Specialist": keep both halves when only the second half names the role
    halves = re.split(r"\s+/\s+", clean)
    if len(halves) > 1 and not ROLE_NOUN.search(halves[0]) and ROLE_NOUN.search(halves[1]):
        clean = "/".join(halves[:2])
    role = re.split(r"\s+[-|–—/]\s+|\s*\||\(|\[|,|:", clean)[0].strip()
    # "Remote Bookkeeper" -> "Bookkeeper" (work type is already its own column; reads better in messages)
    bare = re.sub(r"^(?:(?:remote|hybrid|part[- ]time|full[- ]time|freelance|contract|temporary|temp)\s+)+", "",
                  role, flags=re.I).strip()
    return tidy_role(full_role(bare or role or clean, clean), clean)


KEEP_UPPER = {"SEO", "SDR", "BDR", "CRM", "GHL", "AI", "UI", "UX", "PPC", "HR", "IT", "QA", "CMS", "SMS", "B2B",
              "B2C", "SaaS", "CEO", "COO", "CFO", "CTO", "CPA", "API", "AR", "AP", "US", "USA", "LLC", "GTM", "PR"}


def tidy_role(role, clean):
    """'TechnologyOne/TechOne' (no role word) -> 'Property & Rating Specialist'; 'REELS/CLIPS/EDITOR' -> 'Reels/Clips/Editor'."""
    role = str(role or "").strip().rstrip(".").strip("()[] ")
    if role and not (ROLE_NOUN.search(role) or ROLE_END_RE.search(role)):
        # "SEO (Search Engine Optimization) Specialist" -> "SEO Specialist"
        no_brackets = re.sub(r"\s+", " ", re.sub(r"\s*\([^)]*\)", " ", clean)).strip()
        first = re.split(r"\s+[-|\u2013\u2014]\s+|\s*\||\[|,|:", no_brackets)[0].strip().rstrip(".")
        if ROLE_NOUN.search(first) and len(first) <= 45:
            role = first
    if role and not (ROLE_NOUN.search(role) or ROLE_END_RE.search(role)):
        for part in re.split(r"\s+[-|\u2013\u2014]\s+|\s*\||\(|\[|,|:", clean):
            part = part.strip().rstrip(".").strip("()[] ")
            if re.match(r"(?:and|or|&)\s", part, re.I):          # "Web, UX, and Digital Experience Designer"
                whole = re.split(r"\s+[-|\u2013\u2014]\s+|\s*\||\(|\[|:", clean)[0].strip()
                part = re.sub(r",\s*(and|or|&)\s", r" \1 ", whole) if len(whole) <= 45 else \
                    re.sub(r"^(?:and|or|&)\s+", "", part, flags=re.I)
            if ROLE_NOUN.search(part) and len(part) <= 45:
                role = re.sub(r"\b(" + ROLE_NOUN.pattern[5:-5] + r")s\b", r"\1", part, flags=re.I) \
                    if re.search(r"s\b$", part) else part
                break
    role = re.sub(r"\s{2,}", " ", role)
    letters = [c for c in role if c.isalpha()]
    if len(letters) > 4 and all(c.isupper() for c in letters):
        role = re.sub(r"[A-Za-z]+", lambda m: m.group(0) if m.group(0) in KEEP_UPPER else m.group(0).capitalize(), role)
    return role


BARE_ROLE_RE = re.compile(r"^(?:(?:senior|sr\.?|junior|jr\.?)\s+)?(?:manager|specialist|coordinator|assistant|associate|"
                          r"director|executive|consultant|analyst|administrator|officer|representative|designer|"
                          r"developer|engineer|writer|editor|strategist|lead)$", re.I)


def full_role(role, clean):
    """A bare word like 'Manager' gets the rest of the title back: 'Manager, Paid Media' -> 'Paid Media Manager'."""
    if not BARE_ROLE_RE.match(role) or not clean.lower().startswith(role.lower()):
        return role
    rest = re.sub(r"^[\s,:|\-\u2013\u2014]+", "", clean[len(role):])
    rest = re.split(r"\s+[-|\u2013\u2014/]\s+|\s*[|(\[,:]", rest)[0].strip()
    return f"{rest} {role}" if rest and len(rest) <= 40 else role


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


def trim_role(role, limit=45):
    """Shortens a very long role and keeps the role word at the end."""
    return keep_role_end(role, limit)


def evidence(desc, regexes):
    for r in regexes:
        m = r.search(desc)
        if m:
            snippet = desc[max(0, m.start() - 80): m.start() + 120]
            return "..." + re.sub(r"\s+", " ", snippet) + "..."
    return "(matched in title)"


VA_TITLE_RE = re.compile(r"assistant|\bva\b|\bea\b|secretar|admin", re.I)
# Virtual-assistant companies and their wording: they hire VAs to place with their own clients
VA_AGENCY_NAME_RE = re.compile(r"virtual|assistan|\bva\b|\bvas\b|outsourc|offshore|remote (?:staff|team|talent)|"
                               r"delegat|belay|boldly|prialto|time etc|wing\b|myoutdesk|athena|zirtual|cyberbacker|"
                               r"uassist|equivity|persona|pearl talent|somewhere|hire ?smart|magic|support ninja|"
                               r"\bbpo\b|solutions?$|services?$", re.I)
VA_AGENCY_DESC_RE = re.compile(r"our clients|multiple clients|matched with (?:a |an )?(?:client|executive|business)|"
                               r"placed with|support (?:a |our )?(?:busy )?(?:clients?|executives) (?:across|in)|"
                               r"client portfolio|join our (?:team|network|community) of (?:virtual )?assistants|"
                               r"we (?:match|connect|pair)|talent (?:pool|network|community)|our network of|"
                               r"assigned to (?:a |one of our )?clients?", re.I)


def is_agency(company, industry, desc, title=""):
    c, ind, d = company.lower(), industry.lower(), desc.lower()
    if VA_TITLE_RE.search(title) and (VA_AGENCY_NAME_RE.search(company) or VA_AGENCY_DESC_RE.search(desc)):
        return True                              # VA / EA roles: direct hires only
    if IT_STAFFING_NAME_RE.search(company) and re.search(r"\bsap\b|\bs/?4 ?hana\b", title, re.I):
        return True                                    # From 9 Dec: SAP roles at consultancies are IT staffing
    if IT_STAFFING_NAME_RE.search(company) and re.search(r"consultant|developer|engineer|architect", title, re.I):
        return True                              # IT services firm placing someone at its client
    if RECRUITER_DESC_RE.search(desc):
        return True                              # "we're recruiting X for a startup", nearshore teams, EA agencies (30 Nov)
    if IT_INDUSTRY_RE.search(industry) and (re.search(r"programmer analyst|\brecruiter\b|recruiting", title, re.I) or
                                            re.search(r"\bassignment\b|\bfor (?:a|our) customer\b", desc, re.I)):
        return True                              # IT consultancy: client assignments, programmer analysts, IT recruiters
    if re.search(r"\bhire(?:d)?\b|hired|recruit|talent|staffing|\bjobs?\b|careers?\b", re.sub(r"(?<=[a-z])(?=[A-Z])", " ", company), re.I) \
            or re.search(r"staffing|recruit", WEBSITE_OF.get(company, ""), re.I):
        return True                              # hiring / recruiting platforms ("HiredBuddy", "TalentHub")
    if "staffing" in ind or "recruit" in ind or "human resources services" in ind:
        return True
    if re.search(r"recruit(?:ing|ment) network|executive search firm|staffing firm|placement firm|npaworldwide|"
                 r"people solutions|workforce solutions|talent solutions|\bto (?:a|the) state of \w+(?: \w+)? contract\b|recruiting(?:,| and| &)?[^.]{0,40}\bfirm\b|"
                 r"(?:a|leading|premier) (?:contract )?recruiter\b|contract recruiter which", c + " " + d):
        return True
    if any(re.search(r"\b" + re.escape(b) + r"\b", c) for b in AGENCY_BLOCKLIST):
        return True
    if re.sub(r"[^a-z0-9]", "", re.sub(r"[,.]?\s+(?:inc|llc|ltd|corp|co)\.?$", "", c)) in EOR_NAMES:
        return True                              # employer-of-record platforms: big, and competitors (7 Dec)
    if re.search(r"^hire|\bhire", c):                 # "Hirevantis", "HireQuest": recruiters
        return True
    if re.search(r"\bpeople(?: group| ltd| limited| pty(?: ltd)?| inc| llc| co)?\.?$", c):
        return True                              # "provenio people": recruitment firms
    if any(w in c for w in AGENCY_NAME_WORDS):
        return True
    return any(p in d for p in AGENCY_PHRASES) or bool(CLIENT_PLACEMENT_RE.search(desc))


FOREIGN_WORDS_RE = re.compile(r"\b(?:je|jouw|wij|onze|het|een|voor|met|bij|naar|niet|ook|und|wir|sie|ihre|unser|mit|"
                              r"f\u00fcr|nicht|eine|oder|auch|och|att|vi|med|f\u00f6r|som|inte|det|ett|til|og|ikke|vores|jeres)\b",
                              re.I)


def is_english(desc):
    if len(desc) < 80:
        return True  # too short to judge, keep it
    words = re.findall(r"[^\W\d_]+", desc[:3000])
    if len(words) >= 40 and len(FOREIGN_WORDS_RE.findall(desc[:3000])) / len(words) > 0.06:
        return False                     # mostly Dutch, German, Swedish or Danish (an English title can fool langdetect)
    try:
        return detect(desc[:3000]) == "en"
    except Exception:
        return True


def needs_other_language(desc):
    for sentence in re.split(r"(?<=[.!?\n])\s+", desc):
        langs = [m for m in LANG_RE.finditer(sentence.strip())
                 if not (m.group(1) == "Polish" and m.start() == 0)]  # "Polish your..." is a verb
        if not langs:
            continue
        low = sentence.lower()
        if any(w in low for w in REQUIRE_WORDS) and not any(w in low for w in PLUS_WORDS):
            return True
    return False


def strict_agency(company, industry, desc):
    d, ind = desc.lower(), industry.lower()
    return (is_agency(company, industry, desc) or any(w in ind for w in STRICT_INDUSTRY_WORDS)
            or any(p in d for p in STRICT_AGENCY_PHRASES) or bool(CLIENT_PLACEMENT_RE.search(desc)))


# Senior roles are skipped everywhere (small companies rarely outsource them)
SENIOR_RE = re.compile(r"\b(senior|sr|lead|head|director|vp|vice president|chief|principal|staff|manager)\b", re.I)


def is_senior(title):
    return bool(SENIOR_RE.search(title))


# Jobs that can't be done remotely, and roles we don't staff
NOT_REMOTE_TITLE_RE = re.compile(r"\b(retail|in[- ]store|store|cashier|receptionist|front desk|barista|"
                                 r"warehouse|driver|server|host|hostess)\b|in[- ]office|office[- ]based|\s[-\u2013]\s*office\b|[(,]\s*office\b|\boffice\s*\)", re.I)
OFF_TARGET_TITLE_RE = re.compile(r"\b(account executive|engineer|strategist|"
                                 r"sales representative|sales rep|account manager|business development manager|"
                                 r"founding|controller)\b", re.I)
# The CRM category only counts real CRM jobs (not sales roles that just mention HubSpot)
CRM_TITLE_RE = re.compile(r"crm|hubspot|highlevel|high level|\bghl\b|automation|funnel|email marketing|"
                          r"marketing operations|marketing ops", re.I)
GHL_RE = re.compile(r"go\s?high\s?level|\bhighlevel\b|\bghl\b|lead\s?connector", re.I)
# No budget behind these: interns, volunteers, students
NO_BUDGET_TITLE_RE = re.compile(r"\b(intern|interns|internship|volunteer|apprentice|apprenticeship|student|co-?op|"
                                r"fellowship)\b", re.I)
# Gig listings dressed up as jobs ("Expert Opportunity ... $70/hr", "Publish Book in 2 weeks")
GIG_TITLE_RE = re.compile(r"expert opportunity|\$\s?\d+(?:\.\d+)?\s?(?:/|per\s)\s?(?:hr|hour)\b|"
                          r"publish (?:a |your )?book|\bbook author\b", re.I)
# "Can we staff this?" The title must look like the work its category covers.
# General marketing and communications roles count for every marketing category.
MARKETING_GENERAL = (r"\bmarketing\b|\bmarketer\b|\bcontent\b|digital (?:marketing|media)|growth market|demand gen|"
                     r"brand(?:ing)? (?:specialist|coordinator|assistant|associate|executive)|"
                     r"media (?:coordinator|specialist|assistant|associate|executive)|publishing coordinator|"
                     r"communications?\s*(?:&|and)?\s*(?:marketing\s+)?"
                     r"(?:coordinator|specialist|assistant|associate|executive|officer)")
ROLE_FIT = {
    "SEO": r"seo|\bgeo\b|\baeo\b|search|link ?build|backlink|organic|keyword|" + MARKETING_GENERAL,
    "Performance Marketing": r"paid|ppc|\bsem\b|ads\b|media buy|media plan|performance|advertising|ad ops|acquisition|influencer|"
                             + MARKETING_GENERAL,
    "Customer Service": r"customer|client (?:support|service|success|care|experience)|support|help ?desk|"
                        r"care (?:associate|agent|coordinator|representative)|call cent|contact cent|chat|"
                        r"member services|patient (?:coordinator|services|care)|guest|reservation|concierge|"
                        r"service (?:representative|rep|associate|agent|coordinator)",
    "Bookkeeping": r"bookkeep|account|fiscal|financ|revenue|receivabl|payabl|payroll|billing|treasur|\btax\b|"
                   r"quickbooks|xero|reconcil|invoic|ledger|\bap\b|\bar\b",
    "Virtual Assistant": r"assistant|virtual|admin|secretar|data entry|clerk|office (?:coordinator|manager)|"
                         r"operations (?:coordinator|associate)|scheduler|dispatch|admin(?:istrative)? coordinator",
    "Lead Generation": r"lead gen|appointment|setter|cold call|outbound|prospect|lead research|list build|"
                       r"sales development|\bsdr\b|\bbdr\b|business development rep|"
                       r"data research|\bbdc\b|telemarket|telesales|scheduler|sales (?:assistant|coordinator|support)|" + MARKETING_GENERAL,
    "Social Media": r"social|community (?:manager|coordinator|specialist)|community (?:&|and) engagement|content creator|"
                    r"tiktok|instagram|\bugc\b|influencer|creative|e[- ]?commerce|" + MARKETING_GENERAL,
    "Content Writing": r"writ|copy|blog|editor|proofread|" + MARKETING_GENERAL,
    "Email Marketing": r"email|klaviyo|newsletter|lifecycle|retention|marketing automation|\bcrm\b|e[- ]?commerce|" + MARKETING_GENERAL,
    "Design & Video": r"design|video|graphic|motion|animat|editor|illustrat|creative|\bui\b|\bux\b|3d|thumbnail|"
                      r"photograph|visual|multimedia|producer|courseware|e-?learning|content creator",
    "Website Support": r"web|wordpress|shopify|webflow|\bsite\b|\bcms\b|landing page|wix|squarespace|front.?end|"
                       r"html|e[- ]?commerce",
}
ROLE_FIT_RE = {k: re.compile(v, re.I) for k, v in ROLE_FIT.items()}
# Extra outsourceable work not covered above (automation, CRM, developers)
ANY_FIT_RE = re.compile(r"automation|\bcrm\b|hubspot|highlevel|\bghl\b|zapier|n8n|developer|\bai\b|"
                        r"chatbot|operations (?:assistant|coordinator|specialist)|project coordinator|recruit(?:ing|ment) coordinator", re.I)
# Never our kind of hire, whatever the category
NOT_STAFFABLE_RE = re.compile(r"\b(analyst|reporter|journalist|technician)\b", re.I)


def best_category(title, category):
    """Category label from the job title (the search that found it can be a different one)."""
    if re.search(r"\baccount managers?\b", title, re.I):
        return "CRM Automation"            # only GoHighLevel posts reach here: client accounts in GHL
    if category in ("CRM Automation", "AI Automation"):
        return category
    if category == "Reddit GHL":
        return "CRM Automation"                           # every Reddit lead names GoHighLevel
    if category == "Remote Boards":
        return "CRM Automation" if CRM_BOARD_RE.search(title) else title_category(title)   # GHL / CRM, tech or automation
    if category in OPEN_CATEGORIES:
        for cat, rx in ROLE_FIT_RE.items():
            if rx.search(title):
                return cat
        return "Other"
    if ROLE_FIT_RE.get(category) and ROLE_FIT_RE[category].search(title):
        return category
    for cat, rx in ROLE_FIT_RE.items():
        if rx.search(title):
            return cat
    if re.search(r"automation|zapier|n8n|\bai\b|chatbot", title, re.I):
        return "AI Automation"
    if re.search(r"\bcrm\b|hubspot|highlevel|\bghl\b", title, re.I):
        return "CRM Automation"
    if re.search(r"developer|programmer", title, re.I):
        return "Website Support"
    return "CRM Automation" if category == "Remote Boards" else category


OTHER_BLOCK_RE = re.compile(r"\b(account executives?|sales representatives?|sales reps?|sales associates?|"
                            r"account manager|controller|sales agents?|membership sales|business develope?ment executive|"
                            r"sales (?:&|and) [a-z]+ (?:representatives?|reps?)|acquisitions? (?:representatives?|reps?|specialists?)|"
                            r"immigration (?:officer|consultant|adviser|advisor)|visa (?:officer|consultant)|migration agent|"
                            r"founding|business development executive|sales executive|salesperson|salespeople|"
                            r"salesm[ae]n|saleswom[ae]n|"
                            r"sales consultants?|business development managers?|sales directors?|directors? of sales|head of sales|"
                            r"(?:vp|vice president),? (?:of )?sales|sales managers?|chief revenue officer|"
                            r"sales development (?:managers?|executives?|leads?)|new business (?:executives?|managers?|development)|"
                            r"(?:hardware|field|repair|bench|maintenance|lab|service|installation) technician)\b", re.I)


LEADER_TITLE_RE = re.compile(r"\b(?:director|head of|vp|vice[- ]president|chief|cto|cmo|coo|ceo|cfo)\b", re.I)
SUPPORT_TITLE_RE = re.compile(r"assistant|coordinator|secretary|\baide\b|support|\bto (?:the )?(?:ceo|director|vp|chief)|"
                              r"office of", re.I)


def leader_title(title):
    """Director, Head of, VP, Chief: leadership roles we don't fill ("Executive Assistant to the CEO" is fine)."""
    return bool(LEADER_TITLE_RE.search(title) and not SUPPORT_TITLE_RE.search(title))


def hard_no(title, desc="", ghl=False):
    """Roles we never pitch, whatever search found them: in-store, sales reps, interns, gigs, licensed, not a hire.
    ghl=True (the post names GoHighLevel): Account Manager is allowed (client accounts in GHL)."""
    block_title = re.sub(r"\baccount managers?\b", " ", title, flags=re.I) if ghl else title
    return bool(NOT_REMOTE_TITLE_RE.search(title) or OTHER_BLOCK_RE.search(block_title) or NO_BUDGET_TITLE_RE.search(title)
                or GIG_TITLE_RE.search(title) or HARD_LOCAL_TITLE_RE.search(title)
                or NOT_A_HIRE_TITLE_RE.search(title) or NOT_A_HIRE_DESC_RE.search(desc) or leader_title(title))


def title_category(title):
    """Label for a job kept outside its own search: from the title, existing labels only ('Other' if none fits)."""
    if re.search(r"\bcrm\b|hubspot|go\s?high\s?level|highlevel|\bghl\b|\baccount managers?\b", title, re.I):
        return "CRM Automation"
    for cat, rx in ROLE_FIT_RE.items():
        if rx.search(title):
            return cat
    if re.search(r"automation|zapier|n8n|\bai\b|chatbot", title, re.I):
        return "AI Automation"
    return "Other"


def manager_only(title):
    """True when 'Manager' is the only senior word ('Operations Manager', not 'Senior Manager' or 'Director')."""
    return bool(re.search(r"\bmanagers?\b", title, re.I)) and not is_senior(re.sub(r"\bmanagers?\b", " ", title,
                                                                                   flags=re.I))


def wrong_title(title, category, desc=""):
    """True for roles we should not pitch: in-store, off-target, no budget, gig listings, or not this category's work."""
    if category in OPEN_CATEGORIES:
        return hard_no(title, desc)        # any role is fine (IT, HR, data...), only the hard no's apply
    if NOT_REMOTE_TITLE_RE.search(title) or OFF_TARGET_TITLE_RE.search(title):
        return True
    if NO_BUDGET_TITLE_RE.search(title) or GIG_TITLE_RE.search(title):
        return True
    if category == "CRM Automation":
        # A job that names GoHighLevel is a GHL lead whatever its title ("Marketing Assistant (GHL)")
        return not (CRM_TITLE_RE.search(title) or GHL_RE.search(title + " " + desc))
    if NOT_STAFFABLE_RE.search(title) and not re.search(r"customer", title, re.I):
        return True
    if HARD_LOCAL_TITLE_RE.search(title) or NOT_A_HIRE_TITLE_RE.search(title) or NOT_A_HIRE_DESC_RE.search(desc):
        return True
    # Any work that can be done from Pakistan counts, whichever search found it
    return not (any(r.search(title) for r in ROLE_FIT_RE.values()) or ANY_FIT_RE.search(title))


PRIORITY_TITLE_RE = re.compile(r"go\s?high\s?level|highlevel|\bghl\b|\bcrm\b|hubspot|sales development|\bsdr\b|\bbdr\b|"
                               r"business development rep|\bseo\b|search engine|performance market|paid (?:media|search|"
                               r"social|ads)|\bppc\b|media buyer|google ads|meta ads|facebook ads|wordpress|graphic|"
                               r"content creator|content designer|visual designer|executive assistant|virtual assistant|"
                               r"personal assistant", re.I)
FLEX_WORDS_RE = re.compile(r"\b(?:senior|sr\.?|lead|manager|strategist)\b", re.I)


def flexible_title(title, category, desc=""):
    """Priority roles: 'SEO Manager', 'Senior Media Buyer', 'SEO Strategist' are hands-on at small companies.
    True when the title only fails because of those words (checked later: company must have 1-50 staff)."""
    if not (PRIORITY_TITLE_RE.search(title) or category == "CRM Automation") or not FLEX_WORDS_RE.search(title):
        return False
    plain = re.sub(r"\s{2,}", " ", FLEX_WORDS_RE.sub(" ", title)).strip(" ,-|/")
    if not plain:
        return False
    return not is_senior(plain) and not wrong_title(plain, category, desc)


def crm_manager_title(title, category):
    """'CRM Manager' / 'Marketing Automation Manager': hands-on at small companies, allowed up to 50 staff."""
    if category != "CRM Automation" or not CRM_TITLE_RE.search(title):
        return False
    return not is_senior(re.sub(r"\bmanagers?\b", "", title, flags=re.I))


FOREIGN_TITLE_RE = re.compile(r"\u00b7(?:rice|euse|e|ne|in|innen)\b|\(e\)|\b(?:pour|avec|chez|formateur|formatrice|"
                              r"charg[ée]e? de|responsable|en ligne|t[ée]l[ée]travail|mitarbeiter|teletrabajo|para|"
                              r"medewerker|vakantiewerk)\b", re.I)                  # German "(m/w/d)" titles are kept (Skoobe replied)


def title_not_english(title):
    """Catches titles like 'Intégrateur(trice) web' or 'German and English Speaking'."""
    if re.search(r"[\u0400-\u04FF\u0590-\u06FF\u0E00-\u0E7F\u3040-\u30FF\u3400-\u9FFF\uAC00-\uD7AF]", title):
        return True                                    # Chinese, Japanese, Korean, Arabic, Hebrew, Cyrillic, Thai titles
    if needs_other_language(title) or LANG_RE.search(title):
        return True
    if FOREIGN_TITLE_RE.search(title):
        return True                                    # From 9 Dec: "Formateur·rice FLE pour adultes en ligne"
    words = re.findall(r"[^\W\d_]+", title)
    if len(words) >= 3 and re.search(r"[À-ÿ]", title):
        try:
            return detect(title) != "en"
        except Exception:
            return False
    return False


# From 27 Nov, GHL posts only: "must live in / be authorized to work in the US" (or Canada, UK ...) is allowed.
# Citizenship, W-2, clearance, licences, state and city locks still block.
_RES_COUNTRY = (r"(?:the\s+)?(?:US|U\.S\.A?\.?|USA|United States(?: of America)?|America|Canada|UK|U\.K\.|United Kingdom|"
                r"Australia|New Zealand|Ireland|Singapore)\b")
COUNTRY_RESIDENCE_RE = re.compile(
    r"\b(?:must|should|need to|needs to|required to|candidates? must)\s+(?:currently\s+)?(?:be\s+)?(?:reside|residing|live|living|"
    r"located|based)(?:\s+and\s+(?:be\s+)?(?:legally\s+)?(?:authori[sz]ed|eligible)\s+to\s+work)?\s+(?:in|within)\s+" + _RES_COUNTRY +
    r"|\bcurrently\s+(?:reside|live|living|residing|located|based)\s+in\s+" + _RES_COUNTRY +
    r"|\b(?:legally\s+)?(?:authori[sz]ed|eligible)\s+to\s+work\s+in\s+" + _RES_COUNTRY +
    r"|\b(?:US|U\.S\.|USA|Canada|UK|United States|United Kingdom)[\s-]*(?:based\s+)?(?:residents?|candidates?|applicants?|persons?)?"
    r"[\s-]*(?:based\s+)?only\b|\(\s*(?:US|USA|U\.S\.|Canada|UK)\s*(?:only|based)\s*\)", re.I)


def ghl_residence_ok(text_):
    """GHL posts: the text with country-residence requirements taken out (everything else is still checked)."""
    return COUNTRY_RESIDENCE_RE.sub(" ", text_)


def location_locked(title, location, desc):
    blob = title + " | " + location + " | " + desc
    return any(p.search(blob) for p in LOCATION_LOCK_PATTERNS)


REMOTE_WORDS = ["remote", "work from home", "work-from-home", "wfh", "work from anywhere",
                "fully distributed", "distributed team", "telecommute", "telecommuting"]


# Canadian provinces and UK nations: a wide area, not a city ("Ontario, Canada", "England, United Kingdom")
WIDE_AREAS = (r"ontario|quebec|british columbia|alberta|manitoba|saskatchewan|nova scotia|new brunswick|"
              r"newfoundland and labrador|prince edward island|england|scotland|wales|northern ireland|"
              r"new south wales|queensland|victoria|western australia|south australia|tasmania|"
              r"australian capital territory|northern territory")


# "remote" that is not about where the job is done ("remote sensing", "remote control", "not remote")
NOT_JOB_REMOTE_RE = re.compile(r"(?<!fully )(?<!100% )(?<!completely )(?<!entirely )\bremote(?:ly)?[- ](?:sensing|sensed|control\w*|pilot|patient|monitor\w*|access|terminal|"
                               r"units?|desktop|connection|connections|diagnos\w*|technical support|tech support|support|"
                               r"troubleshoot\w*|devices?|operat\w*|locations?|sites?|areas?|communities|villages|"
                               r"(?:working )?environment|teams?|employees|workers|colleagues|staff)\b|"
                               r"\bnot (?:a )?remote\b|\bisn['\u2019]?t a remote\b|\bnon[- ]remote\b|\bno remote\b|\bremote (?:work )?is not\b|"
                               r"\bno option to work remotely\b|\bwork from home is not possible\b", re.I)
# Clear phrases that the JOB ITSELF is remote (from 19 Nov the LinkedIn Remote filter + the bare word "remote" is not enough)
CLEAR_REMOTE_RE = re.compile(
    r"\b(?:fully|100%|completely|entirely|permanently|full[- ]time|100 percent)[- ]remote\b|"
    r"\bremote[- ](?:first|only)\b|\bremote[- ]based\b|"
    r"\b(?:this|the|our) (?:role|position|job|opportunity) is (?:a )?(?:fully |100% |completely )?remote\b|"
    r"\b(?:is|a|an) (?:fully |100% |completely )?remote (?:role|position|job|opportunity|contract|hire)\b|"
    r"\bremote (?:role|position|job|opportunity)\b|"
    r"\b(?:location|work location|workplace|work arrangement|work environment|work type|working arrangements?)\s*[:|-]\s*"
    r"\[?(?:fully |100% )?remote\b|"
    r"\bremote\s*\((?:us|u\.s\.|usa|uk|u\.k\.|canada|eu|europe|emea|apac|global|worldwide|anywhere|north america|"
    r"united states|united kingdom|australia|new zealand|ireland|singapore|malaysia|germany|netherlands|sweden|denmark)|"
    r"\bremote[,/|\u2013-]\s*(?:us|usa|uk|canada|united states|united kingdom|global|worldwide|anywhere|australia|ireland|"
    r"europe|eu)\b|"
    r"\bremote (?:within|from|anywhere|across|in) (?:the )?(?:us|u\.s\.|usa|uk|united states|united kingdom|canada|"
    r"anywhere|europe|eu|australia|new zealand|ireland|any country|the world|north america|emea|apac)\b|"
    r"\bwork(?:ing)? from anywhere\b|\banywhere in the world\b|\bremote,? any (?:country|location|time ?zone)\b|"
    r"\b(?:office|onsite|on-site|hybrid) or (?:fully )?remote(?:ly)?\b|\bor (?:fully )?remote(?:ly)? (?:within|in|from|across)\b|"
    r"\b[a-z]+ or remote\b(?=[^.]{0,10}(?:full|part|$|\.|,))|"
    r"\bremote eligible\b|\bpermanent wfh\b|\b(?:fully |100% )?work[- ]from[- ]home (?:role|position|job|opportunity)\b|"
    r"\bremote/work from home\b|\bremote,? (?:full|part)[- ]time\b|"
    r"\b(?:full|part)[- ]time,? (?:and )?remote\b|\bwork remotely from\b|"
    r"\(\s*remote\s*\)|remote,? u\.s\.|\b(?:located|live|living|based|work) anywhere in\b|"
    r"\bopen to (?:fully )?remote (?:candidates|applicants|workers|hires|talent)\b|\bremote,? async\b|"
    r"\b(?:a|is|this) remote,? (?:\w+,? ){0,2}(?:role|position|job|opportunity)\b|"
    r"\b(?:primarily|largely|mostly|predominantly) remote\b|"
    r"\bp\u00e5 distans\b|\bdistansarbete\b|\bfj\u00e4rrarbete\b|\b100 ?% (?:homeoffice|home office|remote|"
    r"thuiswerken|hjemmearbejde)\b|\bvollst\u00e4ndig remote\b|\bvolledig remote\b|\bfull remote\b", re.I)
# Office wording (always wins over remote wording unless the title or location says Remote)
CLEAR_ONSITE_RE = re.compile(r"\(\s*on[- ]?site\b|\bon[- ]?site\s*(?:[\u2013\u2014|)]|- |, (?!training|visits?|support|"
                             r"meetings?|events?|teams?))|\bfull[- ]time,?\s*on[- ]?site\b|\bnot (?:a )?remote\b|"
                             r"\bbased (?:in|at|out of) our [^.]{0,40}\boffice\b|\bin[- ]office,? (?:monday|mon\b)|"
                             r"\bwork (?:in|from) (?:the|our) office (?:monday|mon\b|every|daily|five|5)|"
                             r"\b(?:five|5) days (?:a|per) week (?:in|at) (?:the|our) office|\bno option to work remotely\b|"
                             r"\bwork from home is not possible\b|\bfull[- ]time in[- ]office\b|\bthis is an? in[- ]person\b", re.I)
CLEAR_HYBRID_RE = re.compile(r"(?<!not )\bhybrid\b|"
                             r"\b(?:\d|one|two|three|four)\s*(?:days?|x)\s*(?:a|per|each|/)?\s*(?:week\s*)?"
                             r"(?:in|at|from|into)\s*(?:the|our)?\s*(?:\w+ )?office|"
                             r"\b(?:\d|one|two|three|four)\s*(?:days?\s*)?(?:a|per)\s*week\s*(?:in|at)\s*(?:the|our)?\s*"
                             r"(?:\w+ )?office|\b\d{2}%\s*(?:in[- ]office|in (?:the )?office|on[- ]?site)|"
                             r"\b(?:\d|one|two|three)\s*(?:work[- ]from[- ]home|wfh|remote)\s*days\b|"
                             r"\bwork[- ]from[- ]home (?:flexibility|days?) \(?\s*(?:\d|one|two|three)|"
                             r"\bin (?:the )?office \d days\b|\bwork in the office (?:\d|one|two|three)|"
                             r"\bmust be able to work in the office\b|\boffice (?:\d|one|two|three|four) days? (?:a|per) week\b|\b(?:\d|one|two|three|four) days? (?:a|per) week (?:together )?in[- ]person\b|"
                             r"\b(?:\d|one|two|three|four) days? (?:a|per) week together\b|\bspend(?:ing)? (?:some |regular )?time in (?:the|our) office\b|"
                             r"\boffice attendance (?:is )?(?:required|expected)\b|"
                             r"\b(?:with|and) occasional in[- ]person (?:tasks|work|duties|errands|days|shifts)\b|\bin[- ]office,? \w+ (?:through|to|-) \w+day", re.I)


# A direct statement that the job is on-site ("This is a full-time, on-site role located in Toronto")
HARD_ONSITE_RE = re.compile(r"\bfield[- ]based\b|\b(?:skilled|experienced|an?) (?:and [\w-]+ )?on-?site (?:[A-Z]?[\w./+-]+ ){0,3}(?:engineer|developer|analyst|tester|"
                            r"specialist|consultant|administrator)\b|\b(?:this is|it is|is) an? (?:(?:full|part)[- ]time,? |permanent,? |contract,? )*(?:on[- ]?site|"
                            r"in[- ]office|in[- ]person|office[- ]based) (?:role|position|job|opportunity)\b|"
                            r"\b(?:this|the) (?:(?:full|part)[- ]time,? |permanent,? )*(?:on[- ]?site|in[- ]office|in[- ]person)"
                            r"\b[^.]{0,50}\b(?:role|position|job)\b|\b(?:isn['\u2019]?t|is not) a remote\b|"
                            r"\bnot (?:a )?remote\b|\bno option to work remotely\b|\bwork from home is not possible\b", re.I)
# A US city in the title ("Full-time reporter in Fort Worth, TX"): on-site (case-sensitive on purpose)
TITLE_IN_CITY_RE = re.compile(r"\bin [A-Z][a-z]+(?: [A-Z][a-z]+){0,2},\s*[A-Z]{2}\b")


def decide_work(row, title, desc, page_tag="", remote_hit=False):
    """Work type (strict, from 19 Nov). Office or hybrid wording always wins (never pitched), unless the title or
    the job location itself says Remote.
    Remote only when: the title or job location says Remote, or the post uses a CLEAR phrase that the job is remote
    ("fully remote", "this is a remote role", "Location: Remote", "Remote (US)" ...).
    The LinkedIn Remote filter or the bare word "remote" ("remote sensing", "remote team") -> 'Not confirmed' (never pitched).
    A city location ("Austin, TX, USA", "Dublin, County Dublin, Ireland") without a clear remote phrase -> On-site."""
    if page_tag in ("On-site", "Hybrid"):
        return page_tag
    if text(row.get("site")) == "reddit":
        return reddit_work(title, desc)
    loc = text(row.get("location"))
    loc_remote = "remote" in loc.lower() or str(row.get("is_remote")).lower() == "true" \
        and text(row.get("site")) != "linkedin"
    indeed = text(row.get("site")) in STRICT_SITES      # Indeed, Google Jobs, Glassdoor, ZipRecruiter
    if indeed:
        if re.search(r"hybrid", loc, re.I):
            return "Hybrid"                    # Indeed "Hybrid remote in Austin, TX"
        if re.search(r"(?i:remote) in [A-Z]", loc):
            return "Not confirmed"             # Indeed "Remote in Dallas, TX": tied to one city, never pitched
        indeed_remote = bool(re.fullmatch(r"\s*(?:fully )?(?:remote|anywhere)(?:,? (?:us|usa|united states))?\s*", loc, re.I))
        loc_remote = False                     # the location alone never makes an Indeed job remote
    head_remote = loc_remote or "remote" in title.lower() or page_tag == "Remote"
    if len(desc.strip()) < 30 and re.search(r"appointment setter|cold caller|closer|setter\b|telemarket|sales (?:rep|agent)",
                                            title, re.I):
        return "Not confirmed"                 # no job text to check pay / commission: never pitched blind
    d = (title + " " + desc).lower()
    d_job = NOT_JOB_REMOTE_RE.sub(" ", d)                  # drop "remote sensing", "not remote" ...
    rem = bool(CLEAR_REMOTE_RE.search(d_job)) or (indeed and indeed_remote)   # Indeed "Remote": office / hybrid wording still wins
    on = any(p in d for p in STRONG_ONSITE) or bool(STRONG_ONSITE_RE.search(d)) or bool(CLEAR_ONSITE_RE.search(d))
    hy = any(p in d for p in STRONG_HYBRID) or bool(CLEAR_HYBRID_RE.search(d))
    if re.search(r"\bon[- ]?site\b|\bin[- ]office\b|\bin[- ]person\b", title, re.I) and "remote" not in title.lower():
        return "On-site"                       # "Graphic Designer - (On Site)", "Engineer - Onsite - Shiloh IL"
    if re.search(r"\b(?:\d|one|two|three|four)\s*(?:days?|x)\s*(?:a week |per week |pw |/ ?week )?(?:on[- ]?site|in[- ]office|"
                 r"in (?:the )?office)", title, re.I):
        return "Hybrid"                        # "Dublin/Remote (2 days onsite pw)": the title itself says hybrid
    if HARD_ONSITE_RE.search(d) and not head_remote:
        return "On-site"                       # "This is a full-time, on-site role" beats any other remote wording
    if hy and not head_remote:
        return "Hybrid"                        # hybrid wording wins, even if the post also says "work remotely"
    if on and not head_remote and not rem:
        return "On-site"
    # LinkedIn lists remote jobs with a country or wide area ("United States"); on-site / hybrid jobs with a city
    first_part = loc.split(",")[0].strip().lower()
    state_wide = bool(re.fullmatch(r"(?:" + US_STATES + r"|" + WIDE_AREAS + r")", first_part))   # "California, United States"
    city = bool(CITY_LOC_RE.search(loc)) and "remote" not in loc.lower() and not state_wide
    if head_remote:
        return "Remote"
    if TITLE_CITY_RE.search(title) or TITLE_IN_CITY_RE.search(title):
        return "On-site"                       # "Copywriter - NYC", "Data Analyst (Omaha, NE)", "Reporter in Fort Worth, TX"
    if rem:
        return "Remote"                        # a clear phrase ("fully remote") beats the office's city
    if city:
        return "On-site"                       # a city location without a clear remote phrase: treat as office job
    says_remote = any(w in d_job for w in REMOTE_WORDS)
    if says_remote or remote_hit:
        return "Not confirmed"                 # weak signals only (LinkedIn filter, the word "remote"): never pitched
    return "Not stated"


# A place in the title ("Customer Service Representative - St. Louis, MO"): not trusted as remote
TITLE_PLACE_RE = re.compile(r"[-|(\u2013\u2014]\s*[A-Z][A-Za-z.' ]+,\s*[A-Z]{2}\b")

# "Fremont, CA", "Austin, Texas, United States", "San Francisco Bay Area": a city or metro, not country-wide
CITY_LOC_RE = re.compile(r"^[^,]+,\s*(?:[A-Z]{2}|[A-Z][a-z]+(?: [A-Z][a-z]+){0,2})(?:,\s*(?:United States|USA|US|Canada|"
                         r"United Kingdom|UK|Australia|New Zealand|Ireland|Netherlands|Germany|Sweden|Denmark|Singapore|"
                         r"Malaysia))?$|"
                         r"(?:metropolitan|metro|bay) area|greater .+ area|^[^,]+ area,", re.I)   # "McLean, VA, USA" too (JobSpy format)


TITLE_CITY_RE = re.compile(r"\([^)]*,\s*[A-Z]{2}\)|\b(?:nyc|new york city|los angeles|chicago|san francisco|boston|"
                           r"seattle|atlanta|dallas|houston|miami|denver|austin|omaha|philadelphia|phoenix|"
                           r"san diego|nashville|charlotte|portland|minneapolis|detroit)\b", re.I)


PAGE_TAG_CACHE = {}
PAGE_STATS = {"tries": 0, "found": 0, "status": {}}
PAGE_GIVE_UP_AFTER = 15          # if the first 15 pages show no tag, LinkedIn is hiding it: stop trying today


DESC_STATS = {"missing": 0, "refetched": 0, "tried": 0, "busy_row": 0}
DESC_REFETCH_MAX = 15                # most re-fetches per search job (2 Dec: was 60, it slowed the run)


def li_description(job_id):
    """The job text from LinkedIn's public job card, when JobSpy returned none (LinkedIn was busy). '' if still missing."""
    # One quick try, no waiting (2 Dec). LinkedIn busy 3 times in a row: stop trying for this search job.
    if not job_id or not str(job_id).isdigit() or DESC_STATS["tried"] >= DESC_REFETCH_MAX or DESC_STATS["busy_row"] >= 3:
        return ""
    DESC_STATS["tried"] += 1
    try:
        r = requests.get(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}", headers=UA, timeout=15)
        if r.status_code == 429:
            DESC_STATS["busy_row"] += 1
            return ""
        DESC_STATS["busy_row"] = 0
        if r.status_code == 200:
            m = re.search(r'show-more-less-html__markup[^>]*>(.*?)</div>', r.text, re.S)
            body = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(1))).strip() if m else ""
            body = body.replace("&amp;", "&").replace("&#39;", "'").replace("&quot;", '"')
            if body:
                DESC_STATS["refetched"] += 1
            return body
    except Exception:
        pass
    return ""


def page_workplace(job_id):
    """Reads the workplace type LinkedIn shows on the job's own public page: 'Remote', 'Hybrid', 'On-site' or ''."""
    if not job_id:
        return ""
    if job_id in PAGE_TAG_CACHE:
        return PAGE_TAG_CACHE[job_id]
    if PAGE_STATS["tries"] >= PAGE_GIVE_UP_AFTER and PAGE_STATS["found"] == 0:
        return ""
    PAGE_STATS["tries"] += 1
    tag = ""
    # 1) the job's own card (only this job, no "similar jobs" list that could mislead)
    try:
        r = requests.get(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}", headers=UA, timeout=20)
        PAGE_STATS["status"][r.status_code] = PAGE_STATS["status"].get(r.status_code, 0) + 1
        if r.status_code == 200:
            h = r.text
            m = re.search(r'(?i)(?:workplace_?types?|formattedWorkplaceType|workplaceType)\W{1,40}?'
                          r'(remote|hybrid|on-?site)', h)
            if m:
                tag = m.group(1)
            else:                                          # location line on the card: "London, England (On-site)"
                for line in re.findall(r'(?i)topcard__flavor[^>]*>\s*([^<]{0,200})', h):
                    m = re.search(r'(?i)\((remote|hybrid|on-?site)\)', line)
                    if m:
                        tag = m.group(1)
                        break
    except Exception:
        pass
    time.sleep(1.2)
    # 2) the full public page: Google-style job data marks remote jobs as TELECOMMUTE
    if not tag:
        try:
            r = requests.get(f"https://www.linkedin.com/jobs/view/{job_id}/", headers=UA, timeout=20)
            if r.status_code == 200:
                for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', r.text, re.S):
                    if '"JobPosting"' in block and re.search(r'"jobLocationType"\s*:\s*"TELECOMMUTE"', block):
                        tag = "remote"
                        break
        except Exception:
            pass
        time.sleep(1.2)
    tag = {"remote": "Remote", "hybrid": "Hybrid"}.get(tag.lower(), "On-site" if tag else "")
    if tag:
        PAGE_STATS["found"] += 1
    PAGE_TAG_CACHE[job_id] = tag
    return tag


def work_type(row, title, desc):
    head = (text(row.get("location")) + " " + title).lower()
    d = desc.lower()
    if str(row.get("is_remote")).lower() == "true" or any(w in head for w in REMOTE_WORDS):
        return "Remote"
    if "hybrid" in head or "hybrid" in d:
        return "Hybrid"
    if any(p in d for p in ONSITE_PHRASES):
        return "On-site"
    if any(w in d for w in REMOTE_WORDS):
        return "Remote (mentioned)"
    return "Not stated"


def key_skills(title, desc, limit=3):
    """Finds up to 3 tools / tasks named in the job, in the order the post mentions them.
    Skips anything already in the job title so the note does not repeat itself."""
    global SKILL_REGEXES
    if SKILL_REGEXES is None:
        SKILL_REGEXES = [(name, [re.compile(w[3:]) if w.startswith("re:") else build_regex(w) for w in words])
                         for name, words in SKILLS]
    source = desc or title
    hits = []
    for name, regs in SKILL_REGEXES:
        if any(r.search(title) for r in regs):
            continue
        pos = min((m.start() for r in regs for m in [r.search(source)] if m), default=None)
        if pos is not None:
            hits.append((pos, name))
    return [n for _, n in sorted(hits)][:limit]


def join_words(items):
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


NOTE_LIMIT = 300   # LinkedIn Premium allows 300 characters in a connection note


def connection_note(company, role, category, skills, work):
    """Universal connection request for every role (same wording for all categories).
    Starts with "Hi," so outreach.py can add the person's first name once it is known."""
    # The real job title; only "Virtual Assistant" / "VA" titles become "assistant" (never VA in outreach copy)
    if re.search(r"virtual assistant|\bva\b", role, re.I):
        role = "assistant"
    role = trim_role(role)
    first_word = role.split(" ")[0] if role else ""
    if first_word.isupper() and len(first_word) > 1:          # acronyms: "an SEO", "a CRM"
        a_role = ("an " if first_word[0] in "AEFHILMNORSX" else "a ") + role
    else:
        a_role = ("an " if role[:1].lower() in "aeiou" else "a ") + role
    company = clean_company(company)
    tail = (" Curious, have you found the right person out of the applicants yet, or still going through them?"
            " Thought it'd be good to connect!")
    note = f"Hi, noticed {company} is hiring for {a_role}.{tail}"
    if len(note) + 25 > NOTE_LIMIT:                            # room for a first name added later
        note = f"Hi, noticed you're hiring for {a_role}.{tail}"   # very long company names
    return note if len(note) <= NOTE_LIMIT else note[:NOTE_LIMIT - 3].rsplit(" ", 1)[0] + "..."


def priority(title, desc, company, industry):
    """Returns (label, rank). Rank 0 = GHL, 1 = other priority, 2 = none."""
    tags = []
    if any(r.search(title + " " + desc) for r in GHL_REGEXES):
        tags.append("GHL")
    elif HUBSPOT_RE.search(title + " " + desc):
        tags.append("HubSpot")
    ind, c = industry.lower(), company.lower()
    if any(w in ind or w in c for w in REAL_ESTATE_WORDS):
        tags.append("Real Estate")
    elif any(w in ind or w in c for w in MARKETING_WORDS):
        tags.append("Marketing")
    if not tags:
        return "", 2
    return "⭐ " + " · ".join(tags), (0 if "GHL" in tags or "HubSpot" in tags else 1)


def parse_size(raw):
    nums = [int(n.replace(",", "").replace(".", "")) for n in re.findall(r"[\d,.]+", raw) if n.replace(",", "").replace(".", "")]
    if not nums:
        return "Unknown", None
    label = re.sub(r"\s*(?:employees?|anst\u00e4llda|Besch\u00e4ftigte|Mitarbeiter|medewerkers|werknemers|ansatte)", "", raw.strip(),
                   flags=re.I)
    return label, nums[0]


PEOPLE_CACHE = {}
STAFF_COUNT = {}
WEBSITE_OF = {}                  # company -> website (for the staffing check)
COMPANY_HQ = {}                  # company page "Headquarters" text                 # people on LinkedIn for the company (splits 11-50 into 11-20 and 21-50)


def company_people(html):
    """People shown on the public company page: [(name, profile url, title)].
    Each person card on LinkedIn's public page is a list item with a profile link, a name and a title."""
    people = []
    for card in re.split(r"<li\b", html):
        url = re.search(r'href="(https://[a-z]{2,3}\.linkedin\.com/in/[^"?]+)', card)
        name = re.search(r'base-main-card__title[^>]*>\s*([^<]+?)\s*<', card) or \
            re.search(r'<h3[^>]*>\s*([^<]{3,60}?)\s*</h3>', card)
        title = re.search(r'base-main-card__subtitle[^>]*>\s*([^<]+?)\s*<', card) or \
            re.search(r'<h4[^>]*>\s*([^<]{2,120}?)\s*</h4>', card)
        if url and name:
            people.append((re.sub(r"\s+", " ", name.group(1)).strip(), url.group(1),
                           re.sub(r"\s+", " ", title.group(1)).strip() if title else ""))
    return people[:15]


def company_size(company_url, row):
    """Returns (size label, smallest headcount or None, industry, website) from the company page."""
    url = company_url.split("?")[0].rstrip("/")
    if "linkedin.com/company/" not in url:
        js = text(row.get("company_num_employees"))
        label, mn = parse_size(js) if js else ("Unknown", None)
        return label, mn, "", ""
    if url in SIZE_CACHE:
        return SIZE_CACHE[url]
    result = ("Unknown", None, "", "")
    try:
        # Country pages (se.linkedin.com, de.linkedin.com...) show local labels: ask for the English page first
        fetch_url = re.sub(r"^https?://[a-z]{2}\.linkedin\.com", "https://www.linkedin.com", url)
        r = requests.get(fetch_url + "/", headers={**UA, "Accept-Language": "en-US,en;q=0.9"}, timeout=20,
                         allow_redirects=True)
        if r.status_code == 200 and "authwall" not in r.url:
            plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.text)).replace("\u2013", "-")
            m = re.search(r"(?:Company size|F\u00f6retagsstorlek|Unternehmensgr\u00f6\u00dfe|Bedrijfsgrootte|"
                          r"Virksomhedsst\u00f8rrelse)\s*:?\s*([\d.,]+\s*(?:-\s*[\d.,]+)?\+?)\s*(?:employees|anst\u00e4llda|"
                          r"Besch\u00e4ftigte|Mitarbeiter|medewerkers|werknemers|ansatte)", plain, re.I)
            ind = re.search(r"(?:Industry|Bransch|Branche|Sector)\s+(.{3,60}?)\s+(?:Company size|Headquarters|Type|Founded|"
                            r"F\u00f6retagsstorlek|Unternehmensgr|Bedrijfsgrootte|Virksomhedsst)", plain)
            label, mn = parse_size(m.group(1)) if m else ("Unknown", None)
            result = (label, mn, ind.group(1).strip() if ind else "", company_website(r.text))
            PEOPLE_CACHE[url] = company_people(r.text)
            hq = re.search(r"(?:Headquarters|Huvudkontor|Hauptsitz|Hoofdkantoor|Hovedkontor)\s+(.{3,80}?)\s+(?:Type|Founded|"
                           r"Specialties|Company size|Locations|Typ|Grundat|Gegr\u00fcndet|Opgericht|Grundlagt|Specialiteter|"
                           r"Spezialgebiete|Specialismen|Platser|Standorte|Locaties|Lokationer)", plain)
            COMPANY_HQ[url] = hq.group(1).strip() if hq else ""
            cnt = re.search(r"(?:See all|View all)\s+([\d,]+)\s+employees", plain, re.I) or \
                re.search(r"([\d,]+)\s+employees on LinkedIn", plain, re.I)
            if cnt:
                STAFF_COUNT[url] = int(cnt.group(1).replace(",", ""))
    except Exception:
        pass
    SIZE_CACHE[url] = result
    time.sleep(2)
    return result


US_BENEFIT_WORDS = ["401(k)", "401k", "dental", "vision insurance", "health insurance",
                    "medical insurance", "medical, dental", "paid time off", "pto", "hsa", "fsa"]
WT_LABELS = {"1": "On-site", "3": "Hybrid", "2": "Remote"}    # LinkedIn's workplace badge filters


def us_benefits(desc):
    d = desc.lower()
    return sum(1 for w in US_BENEFIT_WORDS if w in d) >= 2       # two or more = full US benefits package


def badge_map(term, location, pages=3):
    """Reads LinkedIn's own On-site / Hybrid / Remote badges from the public search pages.
    Returns {job_id: badge}. On-site and Hybrid always win over Remote."""
    badges = {}
    for wt in ("2", "3", "1"):
        for page in range(pages):
            try:
                r = requests.get(
                    "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search",
                    params={"keywords": term, "location": location, "f_TPR": f"r{HOURS_OLD * 3600}",
                            "f_WT": wt, "start": page * 10},
                    headers=UA, timeout=20)
                if r.status_code != 200:
                    break
                ids = re.findall(r"jobPosting:(\d+)", r.text)
                if not ids:
                    break
                for job_id in ids:
                    badges.setdefault(job_id, set()).add(WT_LABELS[wt])
            except Exception:
                break
            finally:
                time.sleep(1.5)
    return badges


def job_id_of(row):
    m = re.search(r"/jobs/view/(\d+)", text(row.get("job_url")))
    if m:
        return m.group(1)
    if text(row.get("site")) == "linkedin":
        m = re.search(r"(\d{6,})", text(row.get("id")))
        return m.group(1) if m else ""
    return text(row.get("site")) + ":" + (text(row.get("id")) or text(row.get("job_url")))


def company_website(html):
    """Finds the company's own website link on its public LinkedIn page."""
    from urllib.parse import parse_qs, unquote, urlparse
    for tag in re.findall(r"<a[^>]+>", html):
        if "about_website" not in tag and "website" not in tag.lower():
            continue
        href = re.search(r'href="([^"]+)"', tag)
        if not href:
            continue
        link = href.group(1).replace("&amp;", "&")
        if "linkedin.com/redir" in link:
            link = unquote(parse_qs(urlparse(link).query).get("url", [""])[0])
        if link.startswith("http") and "linkedin.com" not in link:
            return link
    return ""


def search(term, n, location, remote=False, cat_name=""):
    """GHL / CRM: LinkedIn, Indeed, ZipRecruiter, Google Jobs, beBee and SimplyHired. Every other role: LinkedIn only.
    Each site on its own, so one failing site never stops the others."""
    frames = []
    ghl_term = cat_name == "CRM Automation" and (term in GHL_SEARCH_TERMS or term in GHL_STYLE_TITLES)
    sites = ["linkedin"]
    if cat_name == "CRM Automation" and term in GHL_SEARCH_TERMS and location in INDEED_COUNTRY:
        # from 27 Nov: Indeed, Google Jobs, Glassdoor and ZipRecruiter too, for the GoHighLevel searches only
        sites = ["linkedin"] + [s for s in GHL_JOB_SITES if s != "zip_recruiter" or location in ZIP_COUNTRIES]
    elif cat_name in INDEED_CATEGORIES and remote and location in INDEED_MORE_LOCATIONS:
        sites = ["linkedin", "indeed"]                 # from 3 Dec: Indeed for more roles
    for site in sites:
        try:
            kw = dict(site_name=[site], search_term=term, location=location, results_wanted=n,
                      hours_old=GHL_HOURS_OLD if ghl_term else HOURS_OLD, is_remote=remote)
            if site == "linkedin":
                kw["linkedin_fetch_description"] = True
            if site in ("indeed", "glassdoor", "zip_recruiter"):
                kw["country_indeed"] = INDEED_COUNTRY[location]
            if site in ("glassdoor", "zip_recruiter", "google"):
                kw["fetch_description"] = True
            if site == "google":
                kw["google_search_term"] = f"{term} {'remote ' if remote else ''}jobs in {location} " + \
                    ("in the last week" if ghl_term else "since yesterday")
            df = scrape_jobs(**kw)
            if site == "linkedin" and (df is None or len(df) == 0):
                time.sleep(random.uniform(60, 90))      # LinkedIn often answers 0 when it is busy: wait, try once more
                df = scrape_jobs(**kw)
            if df is not None and len(df):
                df = df.copy()
                df["site"] = site
                df["ghl_term"] = term in GHL_SEARCH_TERMS       # Indeed rows from a GHL search must name GHL
                if site == "google" and "date_posted" in df.columns:   # Google Jobs searched "since yesterday"
                    today = dt.datetime.now(PKT).strftime("%Y-%m-%d")
                    df["date_posted"] = df["date_posted"].apply(lambda v: today if not text(v).strip() else v)
                frames.append(df)
            print(f"  {site} | {term}{' | remote filter' if remote else ''}: {0 if df is None else len(df)} jobs")
            count_site(site, 0 if df is None else len(df))
        except Exception as e:
            print(f"  {site} | {term}: failed ({e})")
            count_site(site, failed=True)
        finally:
            time.sleep(random.uniform(8, 15) if site == "linkedin" else 3)   # look like normal traffic to LinkedIn
    # beBee and the direct SimplyHired page reader are switched off (SimplyHired now comes through Apify)
    if not frames:
        return None
    import pandas as pd
    return pd.concat(frames, ignore_index=True)


def ghl_extra_sites(term):
    """beBee and SimplyHired have no free feed: read their public search pages (job data embedded in the page).
    Best effort: if a site blocks us, the run continues and the log shows 0."""
    import pandas as pd
    from urllib.parse import quote
    rows = []
    pages = [("bebee", f"https://us.bebee.com/jobs?term={quote(term)}&location=United%20States"),
             ("simplyhired", f"https://www.simplyhired.com/search?q={quote(term)}&l=remote")]
    for site, url in pages:
        n = 0
        try:
            r = requests.get(url, headers=UA, timeout=30)
            html = r.text if r.status_code == 200 else ""
            jobs = []
            for block in re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', html, re.S):
                try:
                    data = json.loads(block)
                except Exception:
                    continue
                items = data if isinstance(data, list) else data.get("itemListElement", [data])
                for it in items:
                    it = it.get("item", it) if isinstance(it, dict) else {}
                    if it.get("@type") == "JobPosting":
                        jobs.append(it)
            m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
            if m:
                try:
                    props = json.loads(m.group(1)).get("props", {}).get("pageProps", {})
                    for j in props.get("jobs", []) or []:
                        jobs.append({"title": j.get("title"), "hiringOrganization": {"name": j.get("company")},
                                     "description": j.get("snippet", ""), "url": "https://www.simplyhired.com/job/" +
                                     str(j.get("jobKey", "")), "jobLocation": j.get("location", ""),
                                     "datePosted": j.get("dateOnIndeed", "")})
                except Exception:
                    pass
            for j in jobs:
                org = j.get("hiringOrganization") or {}
                title, company = str(j.get("title") or ""), str(org.get("name") if isinstance(org, dict) else org or "")
                if not title or not company:
                    continue
                loc = json.dumps(j.get("jobLocation", "")) + " " + str(j.get("jobLocationType", ""))
                rows.append({"site": site, "id": f"{site}:{j.get('url') or title + company}",
                             "job_url": str(j.get("url") or url), "title": title, "company": company,
                             "description": re.sub(r"<[^>]+>", " ", str(j.get("description") or "")),
                             "location": "Remote" if re.search(r"remote|telecommute", loc, re.I) else loc[:80],
                             "date_posted": str(j.get("datePosted") or "")[:10], "company_url": "",
                             "is_remote": bool(re.search(r"remote|telecommute", loc, re.I)), "company_url_direct": ""})
                n += 1
        except Exception as e:
            print(f"  {site} | {term}: failed ({e})")
        print(f"  {site} | {term}: {n} jobs")
        time.sleep(3)
    return pd.DataFrame(rows) if rows else None


REMOTE_FILTER_IDS = set()
SITE_COUNTS = {}                 # from 2 Dec: jobs each site returned / failed searches, shown in the daily summary


def count_site(site, jobs=0, failed=False):
    c = SITE_COUNTS.setdefault(SOURCE_LABELS.get(site, site), {"jobs": 0, "failed": 0})
    c["jobs"] += jobs
    c["failed"] += 1 if failed else 0
SKIPPED = []                     # remote jobs we dropped, with the reason (shown in the daily Skipped tab)


def skip_note(row, title, desc, company, cat_name, reason, remote_pass=False, size=""):
    """Keeps a remote job we are dropping, so you can see (and rescue) it in the Skipped tab."""
    if len(SKIPPED) >= 150 or any(x["url"] == text(row.get("job_url")) for x in SKIPPED):
        return
    if text(row.get("site")) == "simplyhired":
        SKIPPED.append({"reason": reason, "title": title, "company": company, "url": text(row.get("job_url")),
                        "category": best_category(title, cat_name), "size": size or "", "source": "SimplyHired"})
        return
    try:
        hit = remote_pass or job_id_of(row) in REMOTE_FILTER_IDS
        if decide_work(row, title, desc, "", hit) not in ("Remote", "Remote (LinkedIn filter)"):
            return
    except Exception:
        return
    SKIPPED.append({"reason": reason, "title": title, "company": company, "url": text(row.get("job_url")),
                    "category": best_category(title, cat_name), "size": size or "",
                    "source": SOURCE_LABELS.get(text(row.get("site")) or "linkedin", "LinkedIn")})
SH_DAYS = 7
SH_ACTOR = "abotapi~simplyhired-com-scraper"     # Apify scraper (SimplyHired blocks direct visits from GitHub)
SH_BUDGET_USD = 0.07                             # SimplyHired's own daily Apify limit (3 Dec: test at $0.07; Upwork $0.15)
SH_MAX_LISTINGS = 200
APIFY_TOKEN = os.environ.get("APIFY_TOKEN", "").strip()
SH_STATS = {"listed": 0, "too_old": 0, "not_remote": 0, "sponsored": 0, "status": ""}
SH_JOBS = []          # every SimplyHired job kept from Apify: (url, company, title), for the "dropped" log lines


def sh_date(value):
    """SimplyHired dates come as text ('2026-11-01T...') or milliseconds: returns 'YYYY-MM-DD' or ''."""
    try:
        if isinstance(value, (int, float)) or str(value).isdigit():
            return dt.datetime.fromtimestamp(int(value) / 1000, dt.timezone.utc).strftime("%Y-%m-%d")
        m = re.match(r"(\d{4}-\d{2}-\d{2})", str(value or ""))
        return m.group(1) if m else ""
    except Exception:
        return ""


def apify_items(actor, body, cost_cap):
    """Runs an Apify scraper (never above cost_cap dollars) and returns its results."""
    base = "https://api.apify.com/v2"
    resp = requests.post(f"{base}/acts/{actor}/runs",
                         params={"token": APIFY_TOKEN, "maxTotalChargeUsd": round(cost_cap, 2)},
                         json=body, timeout=60).json()
    if "data" not in resp:                                # Apify refused to start: keep its own reason (3 Dec)
        err = resp.get("error") or {}
        raise Exception(f"Apify refused: {err.get('type', '')} {err.get('message', str(resp))}".strip()[:200])
    run = resp["data"]
    status = ""
    for _ in range(60):                                   # wait up to ~10 minutes
        time.sleep(10)
        status = requests.get(f"{base}/actor-runs/{run['id']}", params={"token": APIFY_TOKEN},
                              timeout=30).json()["data"]["status"]
        if status in ("SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"):
            break
    items = requests.get(f"{base}/datasets/{run['defaultDatasetId']}/items",
                         params={"token": APIFY_TOKEN, "clean": "true"}, timeout=60).json()
    return status, (items if isinstance(items, list) else [])


def simplyhired_ghl():
    """Your manual SimplyHired search through Apify: 'gohighlevel', Remote only, last 7 days, sorted by relevance,
    USA site. Uses SimplyHired's own keyword match (job pages are not opened, which keeps the cost low)."""
    import pandas as pd
    if not APIFY_TOKEN:
        SH_STATS["status"] = "no Apify key (APIFY_TOKEN missing in GitHub secrets)"
        print(f"  SimplyHired | gohighlevel: {SH_STATS}")
        return None
    body = {"mode": "search", "queries": ["gohighlevel"], "location": "",
            "country": "us",
            "jobType": "any", "datePosted": str(SH_DAYS), "remoteOnly": True, "sortBy": "relevance",
            "skipSponsored": False, "maxListings": SH_MAX_LISTINGS, "fetchDetails": False,
            "proxy": {"useApifyProxy": True, "apifyProxyGroups": ["RESIDENTIAL"], "apifyProxyCountry": "US"}}
    try:
        status, items = apify_items(SH_ACTOR, body, SH_BUDGET_USD)
    except Exception as e:
        status, items = f"error: {str(e)[:200]}", []
    # (3 Dec) no standard-proxy retry: this scraper rejects datacenter IPs, so it only cost a second start
    if not items:
        SH_STATS["status"] = f"no jobs ({status})"
        print(f"  SimplyHired | gohighlevel: {SH_STATS}")
        return None
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=SH_DAYS)).strftime("%Y-%m-%d")
    rows, seen = [], set()
    for j in items:
        key = str(j.get("id") or j.get("jobKey") or "")
        title, company = str(j.get("title") or "").strip(), str(j.get("company") or "").strip()
        if not key or key in seen or not title or not company:
            continue
        seen.add(key)
        SH_STATS["listed"] += 1
        posted = sh_date(j.get("datePosted") or j.get("dateOnIndeed"))
        if posted and posted < cutoff:
            SH_STATS["too_old"] += 1
            print(f"  SimplyHired dropped | {company} | {title} | older than {SH_DAYS} days ({posted})")
            continue
        tags = " ".join(str(x) for x in (j.get("workSettings") or []) + (j.get("remoteAttributes") or []))
        loc = str(j.get("location") or j.get("formattedLocation") or "")
        if not re.search(r"remote", tags + " " + loc, re.I):
            SH_STATS["not_remote"] += 1                    # remote only (same as the Remote tick box)
            print(f"  SimplyHired dropped | {company} | {title} | not remote ({loc or 'no location'})")
            continue
        job_url = str(j.get("url") or "https://www.simplyhired.com/job/" + key)
        SH_JOBS.append((job_url, company, title))
        rows.append({"site": "simplyhired", "id": f"simplyhired:{job_url}", "job_url": job_url, "title": title,
                     "company": company, "description": str(j.get("descriptionText") or j.get("snippet") or ""),
                     "location": "Remote" if not loc or "remote" in loc.lower() else "Remote, " + loc,
                     "date_posted": posted or dt.datetime.now(PKT).strftime("%Y-%m-%d"),
                     "company_url": "", "company_url_direct": str(j.get("employerHomepage") or ""),
                     "is_remote": True, "company_industry": "", "company_num_employees": ""})
    SH_STATS["status"] = "ok" if status == "SUCCEEDED" else f"Apify run {status or 'unknown'}"
    print(f"  SimplyHired | gohighlevel (Remote only, last {SH_DAYS} days, relevance, USA): "
          f"{len(rows)} jobs kept | {SH_STATS}")
    return pd.DataFrame(rows) if rows else None


def linkedin_company_search(name):
    """LinkedIn's company search for a name (used when the company page can't be found)."""
    from urllib.parse import quote
    return "https://www.linkedin.com/search/results/companies/?keywords=" + quote(str(name or ""))


BOARD_SITES = {"remotive", "remoteok", "wwr", "himalayas", "jobicy"}
CRM_BOARD_RE = re.compile(r"go\s?high\s?level|\bhighlevel\b|\bghl\b|hubspot|\bcrm (?:specialist|admin|"
                          r"administrator|automation|manager|consultant|developer)|lead\s?connector", re.I)
US_STATES = ("alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|hawaii|idaho|"
             "illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|"
             "mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|new mexico|new york|"
             "north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|south carolina|"
             "south dakota|tennessee|texas|utah|vermont|virginia|washington|west virginia|wisconsin|wyoming|"
             "district of columbia|united states|usa")
US_HQ_RE = re.compile(r"\b(?:" + US_STATES + r")\b|,\s*(?:AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|"
                      r"MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b",
                      re.I)
# Board location tags we can pitch: open to anyone (or to Asia / Pakistan)
OPEN_LOCATION_RE = re.compile(r"worldwide|anywhere|global|international|\bremote\b$|^remote$|asia|apac|pakistan|"
                              r"emea|any location|no restriction", re.I)


def us_company(company_url):
    """Remote boards list companies from everywhere: keep US ones (from the LinkedIn company page)."""
    hq = COMPANY_HQ.get(company_url.split("?")[0].rstrip("/"), "")
    return bool(hq and US_HQ_RE.search(hq))


def linkedin_company_guess(name):
    """Remote boards don't link LinkedIn: try the company page by name (the page check confirms the match)."""
    base = re.sub(r"[,.]?\s+(?:inc|llc|ltd|co|corp|corporation|company)\.?$", "", str(name or "").strip(), flags=re.I)
    slug_ = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")
    return f"https://www.linkedin.com/company/{slug_}" if slug_ else ""


def linkedin_company_guesses(name):
    """Possible LinkedIn page names: 'Tiny Co' -> tiny-co, tiny, tinyco."""
    full = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")
    first = linkedin_company_guess(name).rsplit("/", 1)[-1]
    out = []
    for sl in (full, first, full.replace("-", "")):
        u = f"https://www.linkedin.com/company/{sl}"
        if sl and u not in out:
            out.append(u)
    return out[:3]


def board_row(site, jid, title, company, desc, url, loc, posted):
    plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(desc or "")))
    return {"site": site, "id": f"{site}:{jid}", "job_url": url, "title": str(title or "").strip(),
            "company": str(company or "").strip(), "description": plain, "location": "Remote",
            "board_location": str(loc or ""), "date_posted": posted, "company_url": linkedin_company_guess(company),
            "is_remote": True, "company_url_direct": ""}


def remote_boards():
    """Jobs from Remotive, Remote OK, We Work Remotely, Himalayas and Jobicy posted in the look-back window.
    Only jobs open to people outside the US (Worldwide / Anywhere / Asia); 'USA only' and other regions are skipped."""
    import pandas as pd
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=HOURS_OLD)
    rows, stats = [], {}

    def keep(r, when):
        try:
            ok_time = when is None or when >= cutoff
        except TypeError:
            ok_time = True
        loc = r["board_location"].strip()
        open_loc = (not loc) or bool(OPEN_LOCATION_RE.search(loc)) and not re.search(
            r"\b(?:us|usa|u\.s\.|united states|north america|americas|canada|europe|uk|latam)\b(?! ?\+)", loc, re.I) \
            or bool(re.search(r"worldwide|anywhere", loc, re.I))
        crm_job = bool(CRM_BOARD_RE.search(r["title"] + " " + r["description"]) or TECH_TITLE_RE.search(r["title"])
                       or re.search(r"automation|\bai\b|n8n|zapier", r["title"], re.I))
        if ok_time and open_loc and crm_job and r["title"] and r["company"]:
            if re.search(r"worldwide|anywhere|global|international|no restriction", loc, re.I):
                r["description"] += " work from anywhere"            # counts as an 'open worldwide' signal
            rows.append(r)
            stats[r["site"]] = stats.get(r["site"], 0) + 1

    def get(url):
        try:
            r = requests.get(url, headers=UA, timeout=40)
            return r if r.status_code == 200 else None
        except Exception:
            return None

    def ts(v):
        try:
            if isinstance(v, (int, float)):
                return dt.datetime.fromtimestamp(v if v < 1e12 else v / 1000, dt.timezone.utc)
            v = str(v).replace("Z", "+00:00")
            d = dt.datetime.fromisoformat(v[:25]) if "T" in v else dt.datetime.fromisoformat(v[:10])
            return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
        except Exception:
            return None

    r = get("https://remotive.com/api/remote-jobs?limit=300")
    for j in (r.json().get("jobs", []) if r else []):
        keep(board_row("remotive", j.get("id"), j.get("title"), j.get("company_name"), j.get("description"),
                       j.get("url"), j.get("candidate_required_location"), str(j.get("publication_date"))[:10]),
             ts(j.get("publication_date")))
    r = get("https://remoteok.com/api")
    for j in ((r.json()[1:] if r and isinstance(r.json(), list) else [])):
        keep(board_row("remoteok", j.get("id"), j.get("position"), j.get("company"), j.get("description"),
                       j.get("url"), j.get("location") or "Worldwide", str(j.get("date"))[:10]), ts(j.get("date")))
    r = get("https://weworkremotely.com/remote-jobs.rss")
    if r:
        for item in re.findall(r"<item>(.*?)</item>", r.text, re.S):
            tag = lambda t: (re.search(rf"<{t}>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</{t}>", item, re.S) or [None, ""])[1]
            head = tag("title")
            company, _, title = head.partition(":")
            when = None
            try:
                from email.utils import parsedate_to_datetime
                when = parsedate_to_datetime(tag("pubDate"))
            except Exception:
                pass
            keep(board_row("wwr", tag("guid") or tag("link"), title, company, tag("description"), tag("link"),
                           tag("region"), when.strftime("%Y-%m-%d") if when else ""), when)
    for offset in (0, 100):
        r = get(f"https://himalayas.app/jobs/api?limit=100&offset={offset}")
        for j in (r.json().get("jobs", []) if r else []):
            locs = j.get("locationRestrictions") or []
            loc = ", ".join(x if isinstance(x, str) else str(x.get("name", "")) for x in locs) or "Worldwide"
            when = ts(j.get("pubDate"))
            keep(board_row("himalayas", j.get("guid") or j.get("applicationLink"), j.get("title"), j.get("companyName"),
                           j.get("description") or j.get("excerpt"), j.get("applicationLink") or j.get("guid"), loc,
                           when.strftime("%Y-%m-%d") if when else ""), when)
    r = get("https://jobicy.com/api/v2/remote-jobs?count=100")
    for j in (r.json().get("jobs", []) if r else []):
        keep(board_row("jobicy", j.get("id"), j.get("jobTitle"), j.get("companyName"), j.get("jobDescription"),
                       j.get("url"), j.get("jobGeo"), str(j.get("pubDate"))[:10]), ts(j.get("pubDate")))
    print("Remote boards, jobs open worldwide in the window:", stats)
    return pd.DataFrame(rows) if rows else None
        # jobs LinkedIn returned for its Remote filter (one signal, not proof on its own)


# ---------- Reddit: businesses asking for GoHighLevel help (from 27 Nov) ----------
REDDIT_SUBS = ["gohighlevel", "forhire", "smallbusiness", "realestate", "Entrepreneur", "marketing"]
REDDIT_QUERY = 'gohighlevel OR "go high level" OR highlevel OR ghl'
REDDIT_MAX_DAILY = 10
REDDIT_HOURS = 72                                     # posted in the last 3 days
REDDIT_UA = {"User-Agent": "python:vogent-lead-finder:1.0", "Accept": "application/json"}
REDDIT_STATS = {"read": 0, "recent": 0, "ghl": 0, "hiring": 0, "named": 0, "status": {}}
# A real request for help or a hire
REDDIT_HIRE_RE = re.compile(r"\[\s*hiring\s*\]|\bhiring\b|\bwe(?:'re| are) looking for\b|\blooking (?:to hire|for (?:a|an|someone|"
                            r"somebody|help|an? (?:expert|freelancer|specialist|developer|dev|consultant|pro|contractor|va)))\b|"
                            r"\bneed(?:ing)? (?:a|an|someone|somebody|help|an? expert)\b|\bseeking (?:a|an|someone)\b|"
                            r"\b(?:want|wanting|looking) to (?:hire|bring on|outsource)\b|\bwho can (?:help|build|set ?up|fix|manage)\b|"
                            r"\b(?:paid|budget|compensation|hourly rate|per hour|/hr)\b", re.I)
# People selling services, tools or courses (never pitched)
REDDIT_OFFER_RE = re.compile(r"\[\s*for hire\s*\]|\bfor hire\b|\bhire me\b|\bi will (?:build|set ?up|create|do|help)\b|"
                             r"\bi(?:'ll| can) (?:build|set ?up|create|help you|do (?:it|this) for)\b|\bmy services\b|"
                             r"\bwe offer\b|\boffering (?:my|our)\b|\bavailable for (?:hire|work|projects|new clients)\b|"
                             r"\blooking for (?:new )?(?:clients|work|projects|gigs)\b|\bfor sale\b|\bselling\b|\baffiliate\b|"
                             r"\bcoupon\b|\bpromo code\b|\bdiscount code\b|\bfree trial\b|\bwhite[- ]label\b|\bsnapshots? for\b", re.I)
REDDIT_REMOTE_RE = re.compile(r"\bremote(?:ly)?\b|\bfreelanc\w*|\bcontract(?:or)?\b|\bonline\b|\bvirtual\b|\bwork from home\b|"
                              r"\bwfh\b|\bfrom anywhere\b|\basync\b|\bpart[- ]time\b|\bproject[- ]based\b|\bupwork\b", re.I)
REDDIT_LOCAL_RE = re.compile(r"\bin[- ]person\b|\bin[- ]office\b|\bon[- ]?site\b|\blocal (?:only|candidates|people|to)\b|"
                             r"\bmust (?:be|live) (?:local|in|near)\b|\bcome (?:in|into) (?:the|our) office\b", re.I)
# Websites that never identify the business (Reddit, social sites, tools, file hosts)
REDDIT_SKIP_DOMAINS = re.compile(r"reddit|redd\.it|imgur|youtube|youtu\.be|facebook|fb\.com|instagram|linkedin|twitter|x\.com|"
                                 r"tiktok|gohighlevel|highlevel|leadconnector|msgsndr|google|loom|calendly|zapier|make\.com|"
                                 r"upwork|fiverr|onlinejobs|gmail|yahoo|outlook|hotmail|icloud|bit\.ly|tinyurl|canva|notion|"
                                 r"figma|dropbox|docs\.|forms\.|typeform|jotform|wix\.com|squarespace\.com|shopify\.com|"
                                 r"wordpress\.(?:com|org)|clickfunnels|kajabi|stripe|paypal|github|medium\.com|discord|t\.me|"
                                 r"whatsapp|wa\.me|example|hubspot|salesforce|openai|chatgpt|amazon|apple\.com|microsoft", re.I)
TLD_REGION = [(r"\.co\.uk$|\.uk$", "UK"), (r"\.com\.au$|\.au$", "Australia"), (r"\.co\.nz$|\.nz$", "New Zealand"),
              (r"\.ca$", "Canada"), (r"\.ie$", "Ireland"), (r"\.com\.sg$|\.sg$", "Singapore")]
US_MENTION_RE = re.compile(r"\b(?:usa|u\.s\.a?\.?|united states|american|est|pst|cst|mst|eastern time|pacific time|central time|"
                           r"" + US_STATES + r")\b", re.I)


def reddit_work(title, desc):
    """Reddit posts: Remote only when the post says remote / freelance / contract / online (or a [Hiring] post in
    r/forhire); office or local wording wins; nothing said -> 'Not confirmed' (never pitched)."""
    d = title + " " + desc
    if CLEAR_HYBRID_RE.search(d):
        return "Hybrid"
    if REDDIT_LOCAL_RE.search(d) or HARD_ONSITE_RE.search(d):
        return "On-site"
    if REDDIT_REMOTE_RE.search(d) or re.search(r"\[\s*hiring\s*\]", title, re.I) and "r/forhire" in desc:
        return "Remote"
    return "Not confirmed"


def reddit_company(text_):
    """(company name, website) the post itself states, or ('', ''). A website on the business's own domain first,
    then an email domain, then 'Company: X' or a name ending in LLC / Inc / Realty / Agency ..."""
    for m in re.finditer(r"(?:https?://)?(?:www\.)?((?:[a-z0-9-]{2,40}\.)+(?:com|co|io|net|org|us|ai|agency|marketing|biz|pro|"
                         r"app|health|law|realty|homes|ca|uk|au|nz|ie|sg))\b(?![@\w-]|\.\w)", text_, re.I):
        dom = m.group(1).lower()
        before = text_[max(0, m.start() - 1):m.start()]
        if before == "@" or REDDIT_SKIP_DOMAINS.search(dom):
            continue
        stem = re.sub(r"\.(?:com|co|net|org|io|ai)(?:\.[a-z]{2})?$|\.[a-z]{2,10}$", "", dom).split(".")[-1]
        if len(stem) < 3:
            continue
        return name_for_domain(stem, text_), "https://" + dom
    for m in re.finditer(r"\b[\w.+-]+@((?:[a-z0-9-]{2,40}\.)+[a-z]{2,10})\b", text_, re.I):
        dom = m.group(1).lower()
        if not REDDIT_SKIP_DOMAINS.search(dom):
            stem = re.sub(r"\.(?:com|co|net|org|io|ai)(?:\.[a-z]{2})?$|\.[a-z]{2,10}$", "", dom).split(".")[-1]
            if len(stem) >= 3:
                return name_for_domain(stem, text_), "https://" + dom
    m = re.search(r"(?im)^\s*(?:company|business|brand)\s*(?:name)?\s*:\s*([A-Z][\w&'. -]{1,50}?)\s*$", text_) or \
        re.search(r"\b([A-Z][\w&'.-]*(?:\s+[A-Z&][\w&'.-]*){0,3}\s+(?:LLC|Inc\.?|Ltd\.?|Realty|Agency|Media|Marketing|"
                  r"Group|Homes|Properties|Solutions|Consulting|Studio|Labs|Wellness|Clinic|Med ?Spa))\b", text_)
    if m:
        name = re.sub(r"\s+", " ", m.group(1)).strip(" .,:")
        if len(name) >= 3 and not re.match(r"(?i)(?:the|a|an|my|our|this|we|i)\b", name) and not GHL_RE.search(name):
            return name, ""
    return "", ""


def name_for_domain(stem, text_):
    """'brightwayrealty' -> 'Brightway Realty' when the post spells the name out; else 'Brightway-realty' -> words."""
    want = re.sub(r"[^a-z0-9]", "", stem.lower())
    for m in re.finditer(r"\b[A-Z][\w&'.]*(?:\s+[A-Z&][\w&'.]*){0,4}", text_):
        words = m.group(0).split()
        for i in range(len(words)):
            for j in range(i + 1, len(words) + 1):
                cand = " ".join(words[i:j])
                if re.sub(r"[^a-z0-9]", "", cand.lower()) == want:
                    return cand
    return " ".join(w.capitalize() for w in re.split(r"[-_]", stem) if w)


def reddit_region(hq, website, text_):
    """Region from the company's LinkedIn head office (English-speaking markets only). No head office: the website
    ending (.co.uk, .com.au ...), else USA when the post mentions the US. '' = not a target country (skipped)."""
    if hq:
        for reg in ("Canada", "UK", "Australia", "New Zealand", "Ireland", "Singapore"):
            if (CANADA_HQ_RE if reg == "Canada" else UK_HQ_RE if reg == "UK" else REGION_HQ_RE[reg]).search(hq):
                return reg
        return "USA" if US_HQ_RE.search(hq) else ""
    host = root_host(website)
    for rx, reg in TLD_REGION:
        if host and re.search(rx, host):
            return reg
    return "USA" if US_MENTION_RE.search(text_) else ""


def root_host(url):
    return re.sub(r"^https?://(?:www\.)?", "", str(url or "")).split("/")[0].lower()


def reddit_clean_title(title):
    t = re.sub(r"^\s*(?:\[[^\]]{1,20}\]\s*)+", "", str(title or "")).strip(" -|:")
    return (t[:117].rsplit(" ", 1)[0] + "...") if len(t) > 120 else (t or "GoHighLevel help needed")


def reddit_role(text_):
    """Role used in the messages (Reddit titles are questions, not job titles). Never 'VA'."""
    if re.search(r"\b(?:developer|dev|engineer|coder|programmer)\b", text_, re.I):
        return "GoHighLevel Developer"
    if re.search(r"\b(?:assistant|\bva\b|admin)\b", text_, re.I):
        return "GoHighLevel Assistant"
    return "GoHighLevel Specialist"


def reddit_posts(sub):
    """New posts for one subreddit: the JSON feed first, the RSS feed if JSON is blocked. [] if both fail."""
    from urllib.parse import quote
    base = f"https://www.reddit.com/r/{sub}"
    urls = [f"{base}/new.json?limit=100"] if sub == "gohighlevel" else \
        [f"{base}/search.json?q={quote(REDDIT_QUERY)}&restrict_sr=1&sort=new&t=week&limit=100"]
    urls.append(urls[0].replace("www.reddit.com", "old.reddit.com"))
    for url in urls:
        try:
            r = requests.get(url, headers=REDDIT_UA, timeout=25)
            REDDIT_STATS["status"][r.status_code] = REDDIT_STATS["status"].get(r.status_code, 0) + 1
            if r.status_code == 200 and r.text.lstrip().startswith("{"):
                return [c.get("data", {}) for c in r.json().get("data", {}).get("children", [])]
        except Exception:
            pass
        time.sleep(2)
    rss = urls[0].replace(".json", ".rss")                 # RSS: title, text, link, date, no score
    try:
        r = requests.get(rss, headers={"User-Agent": REDDIT_UA["User-Agent"]}, timeout=25)
        REDDIT_STATS["status"][f"rss {r.status_code}"] = REDDIT_STATS["status"].get(f"rss {r.status_code}", 0) + 1
        out = []
        for e in re.findall(r"<entry>(.*?)</entry>", r.text if r.status_code == 200 else "", re.S):
            tag = lambda t: (re.search(rf"<{t}[^>]*>(.*?)</{t}>", e, re.S) or [None, ""])[1]
            link_ = re.search(r'<link href="([^"]+)"', e)
            body = re.sub(r"<[^>]+>", " ", tag("content").replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&"))
            when = ""
            try:
                when = dt.datetime.fromisoformat(tag("updated").replace("Z", "+00:00")).timestamp()
            except Exception:
                pass
            out.append({"title": re.sub(r"<[^>]+>", "", tag("title")).replace("&amp;", "&"), "selftext": body,
                        "permalink": link_.group(1) if link_ else "", "created_utc": when, "id": tag("id")})
        return out
    except Exception:
        return []


def reddit_ghl():
    """Reddit posts from the last 3 days where a business asks for GoHighLevel help and names its company or website.
    Everything else (people offering services, questions, tutorials, posts with only a username) is dropped."""
    import pandas as pd
    cutoff = time.time() - REDDIT_HOURS * 3600
    rows, seen = [], set()
    for sub in REDDIT_SUBS:
        for p in reddit_posts(sub):
            pid = str(p.get("id") or p.get("permalink") or "")
            if not pid or pid in seen:
                continue
            seen.add(pid)
            REDDIT_STATS["read"] += 1
            try:
                if float(p.get("created_utc") or 0) < cutoff:
                    continue
            except (TypeError, ValueError):
                continue
            REDDIT_STATS["recent"] += 1
            title, body = str(p.get("title") or ""), str(p.get("selftext") or "")
            blob = title + "\n" + body
            if not GHL_RE.search(blob):
                continue
            REDDIT_STATS["ghl"] += 1
            if sub == "forhire" and not re.search(r"\[\s*hiring\s*\]", title, re.I):
                continue                                   # r/forhire: [Hiring] posts only
            if REDDIT_OFFER_RE.search(blob) or not REDDIT_HIRE_RE.search(blob):
                continue                                   # selling services, or no real request for help
            REDDIT_STATS["hiring"] += 1
            if reddit_work(title, blob + f"\n(posted in r/{sub})") != "Remote":
                continue                                   # office, hybrid or not said: never pitched
            company, website = reddit_company(blob)
            if not company:
                continue                                   # only a username: we can't reach them automatically
            REDDIT_STATS["named"] += 1
            link_ = str(p.get("permalink") or "")
            url = link_ if link_.startswith("http") else "https://www.reddit.com" + link_
            rows.append({"site": "reddit", "id": f"reddit:{pid}", "job_url": url,
                         "title": reddit_clean_title(title), "company": company,
                         "description": blob + f"\n(posted in r/{sub})", "location": "",
                         "date_posted": dt.datetime.fromtimestamp(float(p.get("created_utc")), dt.timezone.utc)
                         .strftime("%Y-%m-%d"), "company_url": "", "company_url_direct": website,
                         "is_remote": False, "company_industry": "", "company_num_employees": "",
                         "reddit_role": reddit_role(blob)})
        time.sleep(2)
    print(f"Reddit GHL: {len(rows)} posts kept | {REDDIT_STATS}")
    return pd.DataFrame(rows) if rows else None


# ---------- Message 1-4 for the Leads tab (from 30 Nov), written exactly like the Outreach tab ----------
_OUTREACH = None


def lead_messages(lead):
    """Connection note, DM after accept, follow-up 1, follow-up 2: the same wording the Outreach tab uses
    (Version B when the post names 2 skills, else Version A). On-site / hybrid posts: the DM asks about a remote hire.
    If anything goes wrong, the connection note alone is kept (never stops the run)."""
    global _OUTREACH
    try:
        if _OUTREACH is None:
            import outreach as _o
            _OUTREACH = _o
        msgs = list(_OUTREACH.li_sequence(lead, ""))
        if lead.get("work_type") in ("On-site", "Hybrid") and len(msgs) > 1:
            msgs[1] = _OUTREACH.onsite_dm(lead, "")
        return (msgs + ["", "", "", ""])[:4]
    except Exception as e:
        print("Messages for the Leads tab skipped:", e)
        return [lead.get("note", ""), "", "", ""]


def main():
    found = {}
    checked, ex_agency, ex_big, ex_lang, ex_incomplete, ex_loc = set(), set(), set(), set(), set(), set()
    ex_senior, ex_role = set(), set()                       # skip reasons, shown in the Run Log
    wt_checked, wt_confirmed = set(), set()                 # work type read from LinkedIn's job page
    companies_today = set()
    reddit_kept = 0                                         # Reddit leads today (max REDDIT_MAX_DAILY)
    ran = []

    for region_name, rcfg in REGIONS.items():
        if not rcfg["enabled"] or (ONLY_REGION and region_name != ONLY_REGION):
            continue
        for cat_name, cfg in CATEGORIES.items():
            if not cfg["enabled"] or (ONLY_CATEGORY and cat_name != ONLY_CATEGORY):
                continue
            if region_name not in (cfg.get("regions") or ENGLISH_REGIONS):
                continue                                 # new regions: tech + worldwide hiring only
            ran.append(f"{cat_name} | {region_name}")
            print(f"\n== {cat_name} | {region_name} ==")
            regexes = [build_regex(k) for k in cfg["must_mention"]]
            deep_n = max(10, int(cfg["deep_results"] * rcfg["scale"]))
            normal_n = max(10, int(cfg["normal_results"] * rcfg["scale"]))
            if region_name in CORE_REGIONS and cfg.get("core_results"):
                normal_n = cfg["core_results"]               # more results in USA, Canada, UK (best groups)
            terms = [(t, deep_n) for t in cfg["deep_searches"] if not is_senior(t)] + \
                    [(t, normal_n) for t in cfg["searches"]
                     if not is_senior(t) or crm_manager_title(t, cat_name)]   # "Manager" only for CRM

            if cat_name == "Remote Boards":
                terms = [("remote job boards", 0)]
            rd_cat = cat_name == "Reddit GHL"
            if rd_cat:
                terms = [("reddit", 0)]
            sh_cat = cat_name == "SimplyHired GHL"
            if sh_cat:
                terms = [("gohighlevel", 0)]
            extra_locs = (cfg.get("extra_locations", []) if region_name == "USA" else []) + \
                (EU_LOCATIONS if region_name == "Sweden" and cfg.get("eu_search") else [])
            for location, short in list(rcfg["locations"]) + list(extra_locs):
                extra_loc = (location, short) in extra_locs     # e.g. LinkedIn's "Worldwide" location
                passes = (True,) if cat_name == "Remote Boards" or extra_loc or sh_cat or rd_cat or \
                    cfg.get("remote_only") else (True, False)
                for term, n, remote_pass in [(t, k, rp) for t, k in terms for rp in passes]:
                    df = remote_boards() if cat_name == "Remote Boards" else simplyhired_ghl() if sh_cat else \
                        reddit_ghl() if rd_cat else search(term, n, location, remote_pass, cat_name)
                    if remote_pass and df is not None and len(df):
                        REMOTE_FILTER_IDS.update(job_id_of(r) for _, r in df.iterrows())
                    if df is None or not len(df):
                        continue
                    for _, row in df.iterrows():
                        url = text(row.get("job_url"))
                        title = text(row.get("title")).strip()
                        company = text(row.get("company")).strip()
                        posted = text(row.get("date_posted")).strip()
                        # Half-loaded LinkedIn cards are skipped, never added
                        if not (url and title and company and posted):
                            ex_incomplete.add(url or str(len(ex_incomplete)))
                            continue
                        # Same job seen twice counts once (company + title)
                        key = re.sub(r"\W+", "", company.lower()) + "|" + re.sub(r"\W+", "", title.lower())
                        if key in found or key in ex_agency or key in ex_big or key in ex_lang or key in ex_loc:
                            continue
                        if HIGHLEVEL_OWN_RE.search(company):
                            ex_big.add(key)
                            continue                                     # HighLevel's own job ads (far too big)
                        checked.add(key)
                        desc = text(row.get("description"))
                        no_desc = on_li_site(row) and len(desc.strip()) < 100   # LinkedIn sent no job text (30 Nov)
                        if no_desc:
                            DESC_STATS["missing"] += 1
                        if re.search(r"intern", text(row.get("job_type")), re.I):
                            ex_role.add(key)
                            continue                                     # internships (employment type)
                        industry = text(row.get("company_industry"))

                        rd_row = text(row.get("site")) == "reddit"
                        # Reddit titles are questions, not job titles: the role checks use the GHL role instead
                        role_title = text(row.get("reddit_role")) if rd_row else title
                        flex = flexible_title(role_title, cat_name, desc)
                        crm_mgr = (is_senior(role_title) and crm_manager_title(role_title, cat_name)) or flex
                        # "Manager" (only) for any role: 1-10 staff and a strong worldwide hiring signal
                        ww_mgr = bool(is_senior(role_title) and not crm_mgr and manager_only(role_title)
                                      and MANAGER_SIGNAL_RE.search(desc))
                        # A job that names GoHighLevel: any title (on LinkedIn the 1-50 staff limit still applies)
                        ghl_any = bool(sh_cat or GHL_RE.search(title + " " + desc)
                                       or (on_li_site(row) and HUBSPOT_RE.search(title + " " + desc)))
                        if ghl_any and is_senior(role_title) and not crm_mgr and not sh_cat:
                            crm_mgr = True                               # size checked below (1-50 staff)
                        if tech_senior(role_title) and not crm_mgr:
                            crm_mgr = True                               # Senior / Lead developer: 1-50 staff only
                        if is_senior(role_title) and not crm_mgr and not ww_mgr and not sh_cat:
                            ex_senior.add(key)
                            skip_note(row, title, desc, company, cat_name, "Senior title", remote_pass)
                            continue
                        on_linkedin = text(row.get("site")) in ("linkedin", "")
                        widened = False          # kept although it is not this search's role (labelled by title)
                        if (hard_no(role_title, desc, ghl=True) if ghl_any else wrong_title(title, cat_name, desc)) and not flex:
                            if on_linkedin and cat_name not in OPEN_CATEGORIES and cat_name != "Remote Boards" \
                                    and not hard_no(title, desc):
                                widened = True
                            else:
                                ex_role.add(key)                         # in-store, sales rep, intern, gig, licensed
                                skip_note(row, title, desc, company, cat_name, "Role we don't pitch", remote_pass)
                                continue
                        if junk_post(title, company):
                            ex_role.add(key)
                            skip_note(row, title, desc, company, cat_name, "Scam-style / junk post", remote_pass)
                            continue
                        if re.search(r"\bservice engineer\b", title, re.I) and \
                                re.search(r"field service|on-?site support|site visits|customer sites", desc, re.I):
                            ex_role.add(key)
                            skip_note(row, title, desc, company, cat_name, "Field service role", remote_pass)
                            continue
                        if AI_GIG_DESC_RE.search(desc):
                            ex_role.add(key)
                            skip_note(row, title, desc, company, cat_name, "AI gig marketplace / contributor gig", remote_pass)
                            continue
                        if text(row.get("site")) in STRICT_SITES and str(row.get("ghl_term")) == "True" and \
                                not GHL_RE.search(title + " " + desc):
                            ex_role.add(key)
                            continue                                     # Indeed from a GHL search: genuine GHL posts only
                        if text(row.get("site")) in STRICT_SITES and str(row.get("ghl_term")) != "True" and \
                                decide_work(row, title, desc, "", False) != "Remote":
                            ex_role.add(key)
                            continue                                     # Indeed, other roles (3 Dec): clearly remote only
                        if text(row.get("site")) not in ({"linkedin", "", "reddit"} | STRICT_SITES) and not sh_cat and \
                                not (CRM_TITLE_RE.search(title) or GHL_RE.search(title)) and \
                                not (text(row.get("site")) in BOARD_SITES and (TECH_TITLE_RE.search(title) or
                                     re.search(r"automation|\bai\b|n8n|zapier", title, re.I))):
                            ex_role.add(key)
                            continue                                     # other sites: GHL / CRM titles only
                        if regexes and not any(r.search(title + " " + desc) for r in regexes):
                            if not on_linkedin or cat_name == "Remote Boards":
                                continue
                            widened = True
                        co_key = re.sub(r"\W+", "", company.lower())
                        if co_key in companies_today:
                            continue                                     # one row per company per day
                        # From 3 Dec: re-fetch missing job text here, after the title checks, and only for posts that look
                        # remote (LinkedIn's remote filter, or "remote" in the title or location): the 15 tries go to real leads
                        if no_desc and (remote_pass or job_id_of(row) in REMOTE_FILTER_IDS or
                                        "remote" in (title + " " + text(row.get("location"))).lower()):
                            fetched = li_description(job_id_of(row))
                            if len(fetched.strip()) >= 100:
                                desc, no_desc = fetched, False
                                if NOT_A_HIRE_DESC_RE.search(desc) or AI_GIG_DESC_RE.search(desc):
                                    ex_role.add(key)
                                    continue                             # the text shows it is not a real hire
                        if title_not_english(title) or not is_english(desc) or needs_other_language(desc):
                            ex_lang.add(key)
                            continue
                        lock_title, lock_desc = (ghl_residence_ok(title), ghl_residence_ok(desc)) if ghl_any else (title, desc)
                        if location_locked(lock_title, text(row.get("location")), lock_desc) or HARD_LOCAL_RE.search(lock_desc) \
                                or CITY_LOCK_RE.search(title + " \n" + desc) or STATE_LOCK_RE.search(desc):
                            ex_loc.add(key)                              # must live in the US, W-2, licensed...
                            skip_note(row, title, desc, company, cat_name, "Must live in the US / W-2 / licensed",
                                      remote_pass)
                            continue
                        if is_agency(company, industry, desc, title):
                            ex_agency.add(key)
                            skip_note(row, title, desc, company, cat_name, "Agency / recruiter / job board", remote_pass)
                            continue
                        company_url = text(row.get("company_url")).split("?")[0]
                        if text(row.get("site")) in BOARD_SITES or sh_cat or text(row.get("site")) in STRICT_SITES \
                                or text(row.get("site")) == "reddit":
                            for cand in linkedin_company_guesses(company):   # find the company's LinkedIn page
                                company_size(cand, row)
                                if COMPANY_HQ.get(cand):
                                    company_url = cand
                                    break
                        size_label, size_min, page_industry, website = company_size(company_url, row)
                        WEBSITE_OF[company] = website or text(row.get("company_url_direct"))
                        lead_region = short
                        if short == "EU":                        # "European Union" / "EMEA" search: label by head office
                            lead_region = eu_label(COMPANY_HQ.get(company_url.split("?")[0].rstrip("/"), ""))
                            if not lead_region:
                                ex_loc.add(key)
                                skip_note(row, title, desc, company, cat_name, "EU search: company not in a target country",
                                          remote_pass, size_label)
                                continue
                        if is_agency(company, industry, desc, title):
                            ex_agency.add(key)
                            continue                                     # website shows a staffing firm
                        if rd_row:                                   # Reddit: region from head office, contact required
                            hq = COMPANY_HQ.get(company_url.split("?")[0].rstrip("/"), "")
                            site_url = website or text(row.get("company_url_direct"))
                            lead_region = reddit_region(hq, site_url, desc)
                            if not lead_region:
                                ex_loc.add(key)
                                skip_note(row, title, desc, company, cat_name, "Reddit: company not in a target country",
                                          remote_pass, size_label)
                                continue
                            has_mail = bool(re.search(r"\b[\w.+-]+@(?:[a-z0-9-]{2,40}\.)+[a-z]{2,10}\b", desc, re.I))
                            if not (hq or site_url or has_mail):
                                ex_incomplete.add(key)
                                continue                                 # no LinkedIn page, website or email
                            if reddit_kept >= REDDIT_MAX_DAILY:
                                continue
                        if (sh_cat or text(row.get("site")) in STRICT_SITES or rd_row) and \
                                not COMPANY_HQ.get(company_url.split("?")[0].rstrip("/")):
                            company_url = linkedin_company_search(company)   # page not found: LinkedIn search link
                        max_staff = REGION_MAX_EMPLOYEES.get(lead_region, MAX_EMPLOYEES)
                        if size_min is not None and size_min > max_staff and not sh_cat:
                            ex_big.add(key)
                            skip_note(row, title, desc, company, cat_name, f"More than {max_staff} staff ({size_label})",
                                      remote_pass, size_label)
                            continue
                        if text(row.get("site")) in BOARD_SITES and not us_company(company_url):
                            ex_loc.add(key)                              # remote boards: US companies only
                            continue
                        if short != "EU" and not rd_row and foreign_company(company_url, company, region_name,
                                                                            bool(WORLDWIDE_RE.search(desc))) and not sh_cat:
                            ex_loc.add(key)                              # company based outside the US
                            skip_note(row, title, desc, company, cat_name, f"Company based outside {region_name}",
                                      remote_pass, size_label)
                            continue
                        if extra_loc and short != "EU" and not us_company(company_url):
                            ex_loc.add(key)                              # "Worldwide" search: US head office only
                            skip_note(row, title, desc, company, cat_name, "Company not confirmed in the US",
                                      remote_pass, size_label)
                            continue
                        if ww_mgr and not sh_cat and (size_min is None or size_min > 10):
                            ex_senior.add(key)                           # plain "Manager": 1-10 staff only
                            skip_note(row, title, desc, company, cat_name,
                                      "Manager title, company size unknown" if size_min is None else
                                      f"Manager title at {size_label} staff", remote_pass, size_label)
                            continue
                        if crm_mgr and not sh_cat and (size_min is None or size_min > max_staff):
                            ex_senior.add(key)                           # Manager / Lead / Senior only at 1-50 staff
                            skip_note(row, title, desc, company, cat_name,
                                      "Senior title, company size unknown" if size_min is None else
                                      f"Senior title at {size_label} staff", remote_pass, size_label)
                            continue

                        p_label, p_rank = priority(title, desc, company, industry)
                        skills = key_skills(title, desc)
                        role = role_title if rd_row else short_role(title)
                        # Work type: LinkedIn's own tags first, clear wording second
                        page_tag = ""      # LinkedIn hides the tag from automated checks (it only cost requests)
                        wt_checked.add(key)
                        if page_tag:
                            wt_confirmed.add(key)
                        wtype = decide_work(row, title, desc, page_tag,
                                            remote_pass or job_id_of(row) in REMOTE_FILTER_IDS)
                        if no_desc and wtype == "Remote":
                            wtype = "Not confirmed"              # no job text to check: never pitched (30 Nov)
                        companies_today.add(co_key)
                        reddit_kept += 1 if rd_row else 0
                        found[key] = {
                            "id": key,
                            "posted": posted,
                            "priority": p_label,
                            "priority_rank": p_rank,
                            "category": title_category(title) if (widened or sh_cat) else best_category(title, cat_name),
                            "region": lead_region,
                            "region_rank": REGIONS.get(lead_region, rcfg)["rank"],
                            "title": title,
                            "role": role,
                            "skills": " · ".join(skills),
                            "years": extract_years(desc),           # {Years} for Version B messages
                            "note": connection_note(company, role, title_category(title) if (widened or sh_cat) else cat_name,
                                                    skills, wtype),
                            "company": company,
                            "size": size_label,
                            "work_type": wtype,
                            "evidence": evidence(desc, regexes),
                            "url": url,
                            "company_url": company_url,
                            # extra details for Phase 2 outreach (not shown in the Leads tab)
                            "size_min": size_min,
                            "industry": page_industry or industry,
                            "direct": not strict_agency(company, page_industry or industry, desc),
                            "us_benefits": us_benefits(desc),
                            "website": website or text(row.get("company_url_direct")),
                            "worldwide": bool(WORLDWIDE_RE.search(desc)),
                            "tiny_clue": bool(TINY_CLUE_RE.search(desc)),
                            "staff_count": STAFF_COUNT.get(company_url.rstrip("/")),
                            "site": text(row.get("site")) or "linkedin",
                            "source": SOURCE_LABELS.get(text(row.get("site")) or "linkedin", "LinkedIn"),
                            "people": PEOPLE_CACHE.get(company_url.rstrip("/"), []),
                            "desc": desc[:2500],     # for her account's AI drafting only (never sent to the Sheet)
                        }
                        found[key]["messages"] = lead_messages(found[key])   # Message 1-4 on the Leads tab

    if not ran:
        print("This category or region is switched off. Nothing to do.")
        return

    leads = sorted(found.values(), key=lambda l: (
        l["priority_rank"], l["region_rank"], WORK_ORDER.get(l["work_type"], 9), l["posted"]))
    if SH_JOBS:                                   # one line per SimplyHired job that did not become a lead
        kept = {l["url"] for l in leads}
        why = {x["url"]: x["reason"] for x in SKIPPED}
        for url, company, title in SH_JOBS:
            if url not in kept:
                print(f"  SimplyHired dropped | {company} | {title} | "
                      f"{why.get(url, 'other rule (agency, non-English, duplicate company or missing details)')}")
    print(f"\nChecked {len(checked)} | agencies {len(ex_agency)} | big {len(ex_big)} | "
          f"non-English {len(ex_lang)} | location-locked {len(ex_loc)} | incomplete {len(ex_incomplete)} | "
          f"senior {len(ex_senior)} | wrong role {len(ex_role)} | "
          f"job text missing {DESC_STATS['missing']} (re-fetched {DESC_STATS['refetched']}) | "
          f"work type read from LinkedIn {len(wt_confirmed)}/{len(wt_checked)} "
          f"(page answers {PAGE_STATS['status']}) | "
          f"matches {len(leads)}")

    # Hand today's leads to the Phase 2 outreach step (GitHub passes this file along)
    os.makedirs("candidates", exist_ok=True)
    fname = re.sub(r"\W+", "_", (ONLY_CATEGORY or "all") + "_" + (ONLY_REGION or "all")) + ".json"
    with open(os.path.join("candidates", fname), "w") as fh:
        json.dump(leads, fh)

    sheet_leads = [{k: v for k, v in l.items() if k != "desc"} for l in leads]   # descriptions stay out of the Sheet
    sources = {k: dict(v) for k, v in SITE_COUNTS.items()}
    if any(r.startswith("SimplyHired GHL") for r in ran):
        sources["SimplyHired"] = {"note": f"{SH_STATS.get('status') or 'not run'}, {SH_STATS['listed']} listed"}
    if any(r.startswith("Reddit GHL") for r in ran):
        codes = REDDIT_STATS["status"]
        blocked = codes and not any(str(k) in ("200", "rss 200") for k in codes)
        sources["Reddit"] = {"note": ("blocked by Reddit " + str(codes)) if blocked else
                             f"{REDDIT_STATS['named']} posts kept of {REDDIT_STATS['read']} read"}
    if any(r.startswith("Remote Boards") for r in ran):
        sources["Remote job boards"] = {"note": f"{len(checked)} jobs checked, {len(leads)} matches"}
    if DESC_STATS["missing"]:
        sources["LinkedIn job text"] = {"missing": DESC_STATS["missing"], "refetched": DESC_STATS["refetched"]}
    payload = {"token": TOKEN, "category": ", ".join(ran), "leads": sheet_leads, "sources": sources,
              "checked": len(checked), "excluded": len(ex_agency),
              "excluded_big": len(ex_big), "excluded_lang": len(ex_lang),
              "excluded_incomplete": len(ex_incomplete), "excluded_location": len(ex_loc),
              "skipped_senior": len(ex_senior), "skipped_role": len(ex_role),
              "wt_confirmed": len(wt_confirmed), "wt_checked": len(wt_checked),
              "wt_remote": sum(1 for l in leads if l.get("work_type") == "Remote"),
              "skipped": SKIPPED}
    # The 14 searches finish close together and the Sheet saves them one at a time: retry if it was busy
    # (safe: the Sheet never adds the same lead twice)
    r = None
    for attempt, wait in enumerate([0, 60, 120, 240]):
        if wait:
            print(f"Sheet busy, retrying in {wait}s (try {attempt + 1} of 4)")
            time.sleep(wait)
        try:
            r = requests.post(WEBAPP_URL, json=payload, timeout=240)
            if r.status_code == 200 and str(r.text).startswith("OK"):
                break
            print("Sheet answered:", str(r.text)[:200])
        except Exception as e:
            print("Sheet not reachable:", e)
    print("Sheet response:", (r.text[:300] if r is not None else "no answer after 4 tries"))


if __name__ == "__main__":
    main()
