"""Deterministic synthetic data generator for B2B payroll marketing operations.

Produces three CSVs in ``data/raw/`` (seeded with ``random_seed=42``):

* ``campaign_engagement_logs.csv``           marketing-automation execution log (~2,500 rows)
* ``partner_and_paid_leads.csv``             paid + CPA-partner lead captures (~2,500 rows)
* ``active_client_and_suppression_list.csv`` active payroll clients & suppressions (2,500 rows)

Injected, realistic data-quality problems:

* company suffix / punctuation / DBA variations ("Joe's Plumbing LLC" vs "Joes Plumbing, Inc.")
* freemail owner sign-ups (``...@gmail.com``) for companies whose payroll account uses a corporate domain
* buying committees (HR Manager, CFO, Controller ...) engaging in separate campaigns
* CPA_Partner_Portal leads that also arrive via LinkedIn_Ads / G2_Intent within 7 days
* ~8% malformed or missing UTM taxonomy values
* ~3% of ``email_send`` events aimed at ACTIVE_PAYROLL_CLIENT companies
* 15 bot / click-farm accounts with 25-40 rapid-fire downloads in a single campaign
"""

from __future__ import annotations

import logging
import random
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

logger = logging.getLogger(__name__)

RANDOM_SEED = 42
ENGAGEMENT_FILE = "campaign_engagement_logs.csv"
LEADS_FILE = "partner_and_paid_leads.csv"
SUPPRESSION_FILE = "active_client_and_suppression_list.csv"

N_REFERENCE_ACCOUNTS = 2_500
N_PROSPECT_COMPANIES = 2_700
ENGAGEMENT_TARGET_ROWS = 2_500
LEADS_TARGET_ROWS = 2_500
N_BOT_ACCOUNTS = 15
RUN_YEAR = 2026
LAST_DAY = datetime(RUN_YEAR, 11, 30, 23, 59, 59)

FREEMAIL = ["gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "aol.com", "icloud.com"]
EMPLOYEE_TIERS = ["1-10", "11-50", "51-250", "250+"]
TIER_WEIGHTS = [0.45, 0.35, 0.15, 0.05]
TIER_TO_SEGMENT = {"1-10": "smb", "11-50": "smb", "51-250": "mid_market", "250+": "enterprise"}

CAMPAIGNS: dict[str, list[str]] = {
    "smb": ["2026q1_smb_tax_season_w2", "2026q1_smb_1099_filing", "2026q2_smb_payroll_switch", "2026q4_smb_year_end_close"],
    "mid_market": ["2026q2_mid_market_benefits_bundle", "2026q3_mid_market_hr_compliance", "2026q4_mid_market_aca_reporting"],
    "enterprise": ["2026q3_enterprise_peo_migration", "2026q4_enterprise_global_payroll"],
}

# Metro areas: (area codes, 3-digit ZIP prefix). Area codes are long-established NANP codes.
METROS: list[tuple[list[str], str]] = [
    (["512"], "787"), (["312", "773"], "606"), (["212", "646"], "100"), (["617"], "021"),
    (["303", "720"], "802"), (["404", "678"], "303"), (["602", "480"], "850"), (["206", "425"], "981"),
    (["305", "786"], "331"), (["214", "469", "972"], "752"), (["615"], "372"), (["704"], "282"),
    (["919"], "276"), (["213", "310", "818"], "900"), (["415"], "941"), (["612", "763"], "554"),
    (["614"], "432"), (["813", "727"], "336"),
]
ZIPS_PER_METRO = 20

OWNER_FIRST = [
    "Joe", "Maria", "Tony", "Linda", "Sam", "Rosa", "Mike", "Kim", "Dave", "Nina", "Carlos", "Priya",
    "Frank", "Grace", "Hector", "Irene", "Jake", "Lucy", "Omar", "Paula", "Raj", "Sofia", "Vince", "Wendy",
    "Ahmed", "Bella", "Chen", "Diane", "Eli", "Fatima", "Gus", "Hana", "Ivan", "Jada", "Kofi", "Lena",
]
SURNAMES = [
    "Hernandez", "Miller", "Nguyen", "Patel", "Johnson", "Okafor", "Kowalski", "Garcia", "Thompson", "Rossi",
    "Kim", "Murphy", "Schmidt", "Lopez", "Walker", "Chen", "Davis", "Singh", "Brooks", "Morales", "Fischer",
    "Bennett", "Reyes", "Carter", "Haddad", "Larsen", "Ortiz", "Price", "Sullivan", "Tanaka", "Vargas",
    "Whitaker", "Yilmaz", "Abbott", "Barnes", "Castillo", "Dunn", "Ellis", "Foster", "Gallagher", "Hughes",
    "Ingram", "Jensen", "Keller", "Lindqvist", "Mendez", "Novak", "Osei", "Park", "Quinn",
]
PLACES = [
    "Summit", "Riverbend", "Oak Ridge", "Harbor", "Pinecrest", "Lakeside", "Cedar", "Granite", "Maple",
    "Bluewater", "Northstar", "Ironwood", "Silver Creek", "Willow", "Redwood", "Prairie", "Coastal",
    "Highland", "Sunrise", "Meadowbrook", "Eastside", "Westgate", "Liberty", "Heritage", "Evergreen",
    "Canyon", "Brookside", "Stonebridge", "Fox Hollow", "Bayview",
]
TRADES = [
    "Plumbing", "Dental", "Landscaping", "Roofing", "HVAC", "Electric", "Bakery", "Auto Repair",
    "Veterinary Clinic", "Physical Therapy", "Fitness", "Cafe", "Catering", "Construction", "Cleaning Services",
    "Daycare", "Pharmacy", "Salon", "Law Office", "Accounting", "Consulting", "Marketing", "Staffing",
    "Logistics", "Brewing", "Florist", "Pet Grooming", "Chiropractic", "Optometry", "Insurance Agency",
    "Realty", "Printing", "Signs", "Painting", "Flooring", "Pest Control", "Moving", "Tutoring",
    "Home Health", "Martial Arts",
]
PROFESSIONS = ["Accounting", "Law", "Architects", "Engineering", "Dental Partners", "Medical", "Advisors", "Design"]
LEGAL_SUFFIXES_OUT = ["LLC", "Inc.", "Inc", "Corp.", "Co.", "Ltd.", "Group", "Incorporated", "Corporation", ""]
LEGAL_SUFFIX_WEIGHTS = [30, 18, 6, 8, 6, 3, 6, 4, 4, 15]
TITLES = ["Owner", "HR Manager", "CFO", "Office Manager", "Controller", "Operations Director", "Payroll Specialist"]

FALLBACK_FIRST_NAMES = [
    "James", "Mary", "Robert", "Patricia", "John", "Jennifer", "Michael", "Elizabeth", "William", "Barbara",
    "David", "Susan", "Richard", "Jessica", "Joseph", "Sarah", "Thomas", "Karen", "Daniel", "Lisa", "Matthew",
    "Nancy", "Anthony", "Betty", "Mark", "Sandra", "Steven", "Ashley", "Andrew", "Kimberly", "Joshua", "Emily",
    "Kevin", "Donna", "Brian", "Michelle", "George", "Carol", "Timothy", "Amanda", "Ronald", "Melissa",
    "Jason", "Deborah", "Ryan", "Stephanie", "Jacob", "Rebecca", "Gary", "Laura", "Nicholas", "Sharon",
    "Eric", "Cynthia", "Jonathan", "Kathleen", "Stephen", "Amy", "Larry", "Angela",
]
FALLBACK_LAST_NAMES = [
    "Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller", "Davis", "Rodriguez", "Martinez",
    "Hernandez", "Lopez", "Gonzalez", "Wilson", "Anderson", "Thomas", "Taylor", "Moore", "Jackson", "Martin",
    "Lee", "Perez", "Thompson", "White", "Harris", "Sanchez", "Clark", "Ramirez", "Lewis", "Robinson",
    "Walker", "Young", "Allen", "King", "Wright", "Scott", "Torres", "Nguyen", "Hill", "Flores", "Green",
    "Adams", "Nelson", "Baker", "Hall", "Rivera", "Campbell", "Mitchell", "Carter", "Roberts", "Gomez",
    "Phillips", "Evans", "Turner", "Diaz", "Parker", "Cruz", "Edwards", "Collins", "Reyes",
]

ACTIVE_REASONS = [
    "Active payroll client - exclude from acquisition",
    "Active payroll + HR bundle client",
    "Active client - onboarding in progress",
    "Active client - renewal window, CSM owned",
]
UNSUB_REASONS = ["Clicked unsubscribe link", "CAN-SPAM opt-out request via reply", "Preference center: all marketing off"]
DNC_REASONS = ["Legal/compliance request", "Competitor domain", "Prior fraud review", "Data subject erasure request (CCPA)"]

INVALID_SEGMENTS = ["SMB", "small_business", "Mid-Market", "ent", "unknown", "smb ", "midmarket", "N/A"]
MALFORMED_CAMPAIGNS = ["Q3 Tax Season!!", "2026Q3-SMB-TaxSeason", "tax_season", "2026q3 smb payroll switch", "copy_of_2026q2_smb_payroll_switch", "{{campaign_name}}"]


@dataclass(eq=False)
class Contact:
    first: str
    last: str
    title: str
    corp_email: str
    freemail: str
    mobile: str


@dataclass(eq=False)
class Company:
    idx: int
    base: str
    canonical: str
    domain: str
    zip_code: str
    area_codes: list[str]
    phone_digits: str
    tier: str
    contacts: list[Contact] = field(default_factory=list)

    @property
    def segment(self) -> str:
        return TIER_TO_SEGMENT[self.tier]


class _NameSource:
    """Person names from Faker (seeded) when installed, otherwise from built-in pools."""

    def __init__(self, seed: int) -> None:
        try:
            from faker import Faker

            self._faker = Faker("en_US")
            self._faker.seed_instance(seed)
            self.backend = "faker"
        except ImportError:  # pragma: no cover - depends on environment
            self._faker = None
            self._rng = random.Random(seed * 101)
            self.backend = "builtin-pools"

    def person(self) -> tuple[str, str]:
        if self._faker is not None:
            return self._faker.first_name(), self._faker.last_name()
        return self._rng.choice(FALLBACK_FIRST_NAMES), self._rng.choice(FALLBACK_LAST_NAMES)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


class PayrollDataGenerator:
    """Builds the company universe, then the three datasets from it."""

    def __init__(self, seed: int = RANDOM_SEED) -> None:
        self.rng = random.Random(seed)
        self.names = _NameSource(seed)
        self.used_emails: set[str] = set()
        self.used_phones: set[str] = set()
        self.metro_zips = self._build_zips()
        self.companies: list[Company] = []

    # ----------------------------------------------------------------- primitives
    def _build_zips(self) -> list[list[str]]:
        zips = []
        for _, prefix in METROS:
            suffixes = self.rng.sample(range(1, 100), ZIPS_PER_METRO)
            zips.append([f"{prefix}{s:02d}" for s in sorted(suffixes)])
        return zips

    def _new_phone(self, area_codes: list[str]) -> str:
        while True:
            exchange = self.rng.randint(201, 999)
            if exchange == 555 or exchange % 100 == 11:
                continue
            digits = f"{self.rng.choice(area_codes)}{exchange}{self.rng.randint(0, 9999):04d}"
            if digits not in self.used_phones:
                self.used_phones.add(digits)
                return digits

    def _format_phone(self, digits: str) -> str:
        a, e, l = digits[:3], digits[3:6], digits[6:]
        style = self.rng.random()
        if style < 0.35:
            return f"({a}) {e}-{l}"
        if style < 0.55:
            return f"{a}-{e}-{l}"
        if style < 0.70:
            return f"{a}.{e}.{l}"
        if style < 0.82:
            return f"+1 {a} {e} {l}"
        if style < 0.92:
            return f"1-{a}-{e}-{l}"
        return digits

    def _messy_phone(self, company: Company, contact: Contact | None) -> str:
        roll = self.rng.random()
        if roll < 0.68:
            return self._format_phone(company.phone_digits)
        if roll < 0.82:
            return ""
        if roll < 0.94 and contact is not None:
            return self._format_phone(contact.mobile)
        return self.rng.choice(["000-000-0000", "123", "N/A", "555-0100", "(999) 999-999", "tbd"])

    def _unique_email(self, local: str, domain: str) -> str:
        local = re.sub(r"[^a-z0-9.]", "", local.lower()).strip(".") or "contact"
        candidate, n = f"{local}@{domain}", 2
        while candidate in self.used_emails:
            candidate, n = f"{local}{n}@{domain}", n + 1
        self.used_emails.add(candidate)
        return candidate

    def _company_name(self) -> str:
        roll = self.rng.random()
        if roll < 0.30:
            return f"{self.rng.choice(OWNER_FIRST)}'s {self.rng.choice(TRADES)}"
        if roll < 0.58:
            return f"{self.rng.choice(SURNAMES)} {self.rng.choice(TRADES)}"
        if roll < 0.85:
            return f"{self.rng.choice(PLACES)} {self.rng.choice(TRADES)}"
        a, b = self.rng.sample(SURNAMES, 2)
        return f"{a} & {b} {self.rng.choice(PROFESSIONS)}"

    def _canonical(self, base: str) -> str:
        suffix = self.rng.choices(LEGAL_SUFFIXES_OUT, weights=LEGAL_SUFFIX_WEIGHTS)[0]
        return f"{base} {suffix}".strip()

    def _new_contact(self, company: Company, title: str) -> Contact:
        first, last = self.names.person()
        style = self.rng.random()
        if style < 0.55:
            local = f"{first}.{last}"
        elif style < 0.85:
            local = f"{first[0]}{last}"
        else:
            local = first
        corp = self._unique_email(local, company.domain)
        free = self._unique_email(f"{first}{last}{self.rng.randint(1, 99)}", self.rng.choice(FREEMAIL))
        return Contact(first, last, title, corp, free, self._new_phone(company.area_codes))

    def _make_company(self, idx: int, base: str | None = None, canonical: str | None = None, domain: str | None = None) -> Company:
        metro = self.rng.randrange(len(METROS))
        area_codes = METROS[metro][0]
        base = base or self._company_name()
        dom = domain
        if dom is None:
            stem = _slug(base)
            dom = f"{stem}.com"
            n = 2
            while dom in self._domains:
                dom = f"{stem}{n}.com"
                n += 1
        self._domains.add(dom)
        company = Company(
            idx=idx,
            base=base,
            canonical=canonical or self._canonical(base),
            domain=dom,
            zip_code=self.rng.choice(self.metro_zips[metro]),
            area_codes=area_codes,
            phone_digits=self._new_phone(area_codes),
            tier=self.rng.choices(EMPLOYEE_TIERS, weights=TIER_WEIGHTS)[0],
        )
        n_contacts = self.rng.choices([1, 2, 3, 4], weights=[35, 30, 22, 13])[0]
        titles = ["Owner"] + self.rng.sample(TITLES[1:], n_contacts - 1)
        company.contacts = [self._new_contact(company, t) for t in titles]
        return company

    def build_universe(self) -> None:
        """Create reference (client/suppressed) companies followed by prospect companies."""
        self._domains: set[str] = set()
        seen_norm: set[str] = set()
        # A showcase account used throughout the README and dashboard.
        joes = self._make_company(0, base="Joe's Plumbing", canonical="Joe's Plumbing LLC", domain="joesplumbing.com")
        joes.contacts[0] = Contact("Joe", "Russo", "Owner", self._unique_email("joe", "joesplumbing.com"),
                                   self._unique_email("joesplumbing.owner", "gmail.com"), self._new_phone(joes.area_codes))
        self.companies.append(joes)
        seen_norm.add("joes plumbing")
        while len(self.companies) < N_REFERENCE_ACCOUNTS + N_PROSPECT_COMPANIES:
            base = self._company_name()
            key = re.sub(r"[^a-z0-9 ]", "", base.lower().replace("&", "and"))
            if key in seen_norm:
                continue
            seen_norm.add(key)
            self.companies.append(self._make_company(len(self.companies), base=base))

    @property
    def reference_companies(self) -> list[Company]:
        return self.companies[:N_REFERENCE_ACCOUNTS]

    @property
    def prospect_companies(self) -> list[Company]:
        return self.companies[N_REFERENCE_ACCOUNTS:]

    # ----------------------------------------------------------------- name variants
    def name_variant(self, company: Company, kind: str | None = None) -> str:
        """Return a realistic alternate spelling of the company's name."""
        kind = kind or self.rng.choices(
            ["canonical", "suffix_swap", "punct", "upper", "dba"], weights=[55, 20, 12, 6, 7]
        )[0]
        base = company.base
        if kind == "canonical":
            return company.canonical
        if kind == "suffix_swap":
            alt = self.rng.choice([s for s in ["LLC", "Inc.", "Corp", "Co", "Incorporated", "L.L.C."]])
            sep = self.rng.choice([" ", ", "])
            return f"{base.replace(chr(39), '') if self.rng.random() < 0.5 else base}{sep}{alt}"
        if kind == "punct":
            return base.replace("'", "").replace("&", "and") + self.rng.choice(["", " llc", ", inc"])
        if kind == "upper":
            return company.canonical.upper()
        if kind == "dba":
            initials = "".join(w[0] for w in re.findall(r"[A-Za-z]+", base))[:3].upper()
            return f"{company.canonical} DBA {initials} {self.rng.choice(['Services', 'Solutions', 'Pros'])}"
        if kind == "typo":
            words = base.split()
            longest = max(range(len(words)), key=lambda i: len(words[i]))
            w = words[longest]
            if len(w) > 5:
                pos = self.rng.randrange(2, len(w) - 1)
                words[longest] = w[:pos] + w[pos + 1:]
            return " ".join(words) + self.rng.choice([" LLC", " Inc", ""])
        if kind == "extra_word":
            return f"{base} {self.rng.choice(['Services', 'and Sons', 'Solutions'])}"
        raise ValueError(f"unknown variant kind {kind}")

    # ----------------------------------------------------------------- timestamps & utm
    def _ts_for_campaign(self, campaign: str) -> datetime:
        quarter = int(campaign[5])
        start = datetime(RUN_YEAR, 3 * (quarter - 1) + 1, 1)
        end = min(datetime(RUN_YEAR + (quarter == 4), (3 * quarter) % 12 + 1, 1), LAST_DAY)
        return start + timedelta(seconds=self.rng.randrange(int((end - start).total_seconds())))

    def _campaign_for(self, company: Company) -> str:
        return self.rng.choice(CAMPAIGNS[company.segment])

    def _engagement_row(self, company: Company, contact: Contact, event_type: str, *, campaign: str | None = None,
                        ts: datetime | None = None, use_freemail: bool | None = None, company_name: str | None = None,
                        phone: str | None = None) -> dict:
        campaign = campaign or self._campaign_for(company)
        if use_freemail is None:
            use_freemail = contact.title == "Owner" and self.rng.random() < 0.25
        if event_type == "email_send":
            source, medium = "marketo", "email"
        else:
            source, medium = self.rng.choice(
                [("google", "cpc"), ("linkedin", "paid_social"), ("website", "organic"), ("marketo", "email")]
            )
        return {
            "timestamp": ts or self._ts_for_campaign(campaign),
            "email": contact.freemail if use_freemail else contact.corp_email,
            "full_name": f"{contact.first} {contact.last}",
            "company_name": company_name if company_name is not None else self.name_variant(company),
            "phone": phone if phone is not None else self._messy_phone(company, contact),
            "zip_code": company.zip_code if self.rng.random() > 0.005 else "",
            "employee_count_tier": company.tier,
            "event_type": event_type,
            "utm_source": source,
            "utm_medium": medium,
            "utm_campaign": campaign,
            "utm_segment": company.segment,
        }

    def _random_event_type(self) -> str:
        return self.rng.choices(["email_send", "tax_calc_download", "demo_request"], weights=[60, 25, 15])[0]

    def _inject_utm_drift(self, rows: list[dict], share: float) -> None:
        for row in self.rng.sample(rows, round(len(rows) * share)):
            roll = self.rng.random()
            if roll < 0.45:
                row["utm_segment"] = ""
            elif roll < 0.85:
                row["utm_segment"] = self.rng.choice(INVALID_SEGMENTS)
            else:
                row["utm_campaign"] = self.rng.choice(MALFORMED_CAMPAIGNS)

    # ----------------------------------------------------------------- datasets
    def suppression_list(self) -> pd.DataFrame:
        rows = []
        for i, company in enumerate(self.reference_companies):
            status = "ACTIVE_PAYROLL_CLIENT" if i == 0 else self.rng.choices(
                ["ACTIVE_PAYROLL_CLIENT", "GLOBAL_UNSUBSCRIBE", "DO_NOT_CONTACT"], weights=[72, 16, 12]
            )[0]
            company.status = status  # type: ignore[attr-defined]
            reasons = {"ACTIVE_PAYROLL_CLIENT": ACTIVE_REASONS, "GLOBAL_UNSUBSCRIBE": UNSUB_REASONS, "DO_NOT_CONTACT": DNC_REASONS}
            rows.append({
                "account_id": f"ACC-{100001 + i}",
                "company_name": company.canonical,
                "primary_domain": company.domain,
                "contact_email": company.contacts[0].corp_email,
                "phone": "" if (i and self.rng.random() < 0.04) else self._format_phone(company.phone_digits),
                "zip_code": company.zip_code,
                "status": status,
                "suppression_reason": reasons[status][0] if i == 0 else self.rng.choice(reasons[status]),
            })
        return pd.DataFrame(rows)

    def engagement_logs(self) -> pd.DataFrame:
        prospects = list(self.prospect_companies)
        self.rng.shuffle(prospects)
        bot_companies, pool = prospects[:N_BOT_ACCOUNTS], prospects[N_BOT_ACCOUNTS:]
        self.bot_companies = bot_companies
        rows: list[dict] = []

        # 1) Bot / click-farm bursts: 25-40 rapid-fire downloads in one campaign.
        for company in bot_companies:
            contact = company.contacts[0]
            campaign = self._campaign_for(company)
            ts = self._ts_for_campaign(campaign)
            name, email_free = self.name_variant(company, "canonical"), self.rng.random() < 0.5
            for _ in range(self.rng.randint(25, 40)):
                ts += timedelta(seconds=self.rng.randint(3, 75))
                row = self._engagement_row(company, contact, "tax_calc_download", campaign=campaign, ts=ts,
                                           use_freemail=email_free, company_name=name,
                                           phone=self._format_phone(company.phone_digits))
                row["utm_source"], row["utm_medium"] = "website", "organic"
                rows.append(row)
        burst_rows = len(rows)

        remaining = ENGAGEMENT_TARGET_ROWS - burst_rows
        n_leak = round(0.03 * 0.60 * remaining)
        n_breach = round(0.015 * 0.60 * remaining)

        # 2) Normal prospect engagement, including buying committees.
        normal_target = remaining - n_leak - n_breach
        normal_rows: list[dict] = []
        committee_accounts = [c for c in pool if len(c.contacts) >= 2][:140]
        self.committee_companies = committee_accounts
        for company in committee_accounts:
            for contact in company.contacts:
                for _ in range(self.rng.choice([1, 1, 2])):
                    normal_rows.append(self._engagement_row(company, contact, self._random_event_type()))
        committee_set = set(committee_accounts)
        singles = [c for c in pool if c not in committee_set]
        self.engaged_prospects = list(committee_accounts)
        cursor = 0
        while len(normal_rows) < normal_target:
            company = singles[cursor % len(singles)]
            cursor += 1
            self.engaged_prospects.append(company)
            contact = self.rng.choice(company.contacts)
            for _ in range(self.rng.choices([1, 2, 3], weights=[60, 28, 12])[0]):
                if len(normal_rows) < normal_target:
                    normal_rows.append(self._engagement_row(company, contact, self._random_event_type()))

        # 3) Active-client leakage: acquisition email_send to existing payroll clients.
        actives = [c for c in self.reference_companies if c.status == "ACTIVE_PAYROLL_CLIENT"]  # type: ignore[attr-defined]
        leak_rows: list[dict] = []
        joes = self.companies[0]
        for name in ["Joes Plumbing, Inc.", "Joe's Plumbing DBA JP Services"]:
            leak_rows.append(self._engagement_row(joes, joes.contacts[0], "email_send", company_name=name,
                                                  use_freemail=False, phone=""))
        for company in self.rng.sample(actives[1:], n_leak - len(leak_rows)):
            route = self.rng.random()
            if route < 0.40:  # exact contact on the suppression list
                row = self._engagement_row(company, company.contacts[0], "email_send", use_freemail=False)
            elif route < 0.70:  # colleague on the corporate domain
                contact = company.contacts[-1] if len(company.contacts) > 1 else self._new_contact(company, "HR Manager")
                row = self._engagement_row(company, contact, "email_send", use_freemail=False)
            else:  # owner's personal inbox; only name + ZIP tie it back to the account (Tier 2)
                kind = self.rng.choice(["suffix_swap", "punct", "dba", "typo"])
                row = self._engagement_row(company, company.contacts[0], "email_send", use_freemail=True,
                                           company_name=self.name_variant(company, kind), phone="")
            leak_rows.append(row)

        # 4) Suppression breaches: email_send to GLOBAL_UNSUBSCRIBE / DO_NOT_CONTACT accounts.
        suppressed = [c for c in self.reference_companies if c.status != "ACTIVE_PAYROLL_CLIENT"]  # type: ignore[attr-defined]
        breach_rows = [
            self._engagement_row(c, c.contacts[0], "email_send", use_freemail=False)
            for c in self.rng.sample(suppressed, n_breach)
        ]

        rows.extend(normal_rows + leak_rows + breach_rows)
        self._inject_utm_drift(rows, 0.08)
        rows.sort(key=lambda r: (r["timestamp"], r["email"]))
        for i, row in enumerate(rows, start=1):
            row["event_id"] = f"EVT-{i:06d}"
            row["timestamp"] = row["timestamp"].strftime("%Y-%m-%d %H:%M:%S")
        columns = ["event_id", "timestamp", "email", "full_name", "company_name", "phone", "zip_code",
                   "employee_count_tier", "event_type", "utm_source", "utm_medium", "utm_campaign", "utm_segment"]
        return pd.DataFrame(rows)[columns]

    def _lead_row(self, company: Company, contact: Contact, channel: str, ts: datetime, *, use_freemail: bool = False,
                  company_name: str | None = None, phone: str | None = None, partner_id: str | None = None) -> dict:
        campaign = self._campaign_for(company)
        source = {"LinkedIn_Ads": "linkedin", "G2_Intent": "g2", "CPA_Partner_Portal": "cpa_portal"}[channel]
        if channel == "CPA_Partner_Portal" and partner_id is None:
            partner_id = "" if self.rng.random() < 0.04 else self._partner_id()
        return {
            "submitted_at": ts,
            "email": contact.freemail if use_freemail else contact.corp_email,
            "full_name": f"{contact.first} {contact.last}",
            "company_name": company_name if company_name is not None else self.name_variant(company),
            "phone": phone if phone is not None else self._messy_phone(company, contact),
            "zip_code": company.zip_code,
            "lead_channel": channel,
            "cpa_partner_id": partner_id or "",
            "utm_source": source,
            "utm_campaign": campaign,
            "utm_segment": company.segment,
        }

    def _partner_id(self) -> str:
        return f"CPA-{self.rng.choice(self._partners)}"

    def _random_ts(self) -> datetime:
        start = datetime(RUN_YEAR, 1, 5)
        return start + timedelta(seconds=self.rng.randrange(int((LAST_DAY - start).total_seconds()) - 90 * 86400))

    def partner_and_paid_leads(self) -> pd.DataFrame:
        self._partners = [f"{n:05d}" for n in self.rng.sample(range(10000, 99999), 40)]
        paid = ["LinkedIn_Ads", "G2_Intent"]
        engaged = [c for c in dict.fromkeys(self.engaged_prospects) if c not in self.bot_companies]
        excluded = set(engaged) | set(self.bot_companies)
        fresh = [c for c in self.prospect_companies if c not in excluded]
        self.rng.shuffle(engaged)
        self.rng.shuffle(fresh)
        queue = [c for pair in zip(engaged, fresh) for c in pair] + engaged[len(fresh):] + fresh[len(engaged):]
        rows: list[dict] = []
        remaining_queue = iter(queue)

        def take() -> Company:
            # Walk unused prospects first; once exhausted, revisit accounts (repeat submissions).
            return next(remaining_queue, None) or self.rng.choice(queue)

        # 1) CPA referral vs paid-channel overlap inside the 7-day window.
        for _ in range(110):
            company = take()
            ts = self._random_ts()
            rows.append(self._lead_row(company, company.contacts[0], "CPA_Partner_Portal", ts, partner_id=self._partner_id()))
            route = self.rng.random()
            contact, freemail, name = company.contacts[0], False, None
            if route >= 0.5 and len(company.contacts) > 1:
                contact = self.rng.choice(company.contacts[1:])
            elif route >= 0.8:
                freemail, name = True, self.name_variant(company, "punct")
            shift = timedelta(days=self.rng.uniform(-6.5, 6.5))
            rows.append(self._lead_row(company, contact, self.rng.choice(paid), ts + shift, use_freemail=freemail,
                                       company_name=name))

        # 2) CPA + paid for the same account, but far outside the window (not a conflict).
        for _ in range(30):
            company = take()
            ts = self._random_ts()
            rows.append(self._lead_row(company, company.contacts[0], "CPA_Partner_Portal", ts, partner_id=self._partner_id()))
            rows.append(self._lead_row(company, company.contacts[0], self.rng.choice(paid),
                                       ts + timedelta(days=self.rng.uniform(15, 60))))

        # 3) Existing payroll clients signing up again from a personal inbox on paid social.
        actives = [c for c in self.reference_companies if c.status == "ACTIVE_PAYROLL_CLIENT"]  # type: ignore[attr-defined]
        joes = self.companies[0]
        rows.append(self._lead_row(joes, joes.contacts[0], "LinkedIn_Ads", self._random_ts(), use_freemail=True,
                                   company_name="Joe's Plumbing", phone=""))
        for company in self.rng.sample(actives[1:], 39):
            share_phone = self.rng.random() < 0.4
            rows.append(self._lead_row(
                company, company.contacts[0], self.rng.choice(paid), self._random_ts(), use_freemail=True,
                company_name=self.name_variant(company, self.rng.choice(["punct", "suffix_swap", "typo", "extra_word"])),
                phone=self._format_phone(company.phone_digits) if share_phone else "",
            ))

        # 4) Buying committees: several contacts from one SMB each counted as a "net-new" lead.
        for _ in range(150):
            company = take()
            while len(company.contacts) < 2:
                company = take()
            ts = self._random_ts()
            for contact in company.contacts[: self.rng.randint(2, min(3, len(company.contacts)))]:
                rows.append(self._lead_row(company, contact, self.rng.choices(paid + ["CPA_Partner_Portal"], weights=[45, 35, 20])[0],
                                           ts + timedelta(days=self.rng.uniform(0, 45))))

        # 5) Single-contact leads fill the remainder.
        while len(rows) < LEADS_TARGET_ROWS:
            company = take()
            channel = self.rng.choices(["LinkedIn_Ads", "G2_Intent", "CPA_Partner_Portal"], weights=[40, 30, 30])[0]
            rows.append(self._lead_row(company, self.rng.choice(company.contacts), channel, self._random_ts(),
                                       use_freemail=self.rng.random() < 0.12))

        self._inject_utm_drift(rows, 0.03)
        rows.sort(key=lambda r: (r["submitted_at"], r["email"]))
        for i, row in enumerate(rows, start=1):
            row["lead_id"] = f"LEAD-{i:06d}"
            row["submitted_at"] = row["submitted_at"].strftime("%Y-%m-%d %H:%M:%S")
        columns = ["lead_id", "submitted_at", "email", "full_name", "company_name", "phone", "zip_code",
                   "lead_channel", "cpa_partner_id", "utm_source", "utm_campaign", "utm_segment"]
        return pd.DataFrame(rows)[columns]


def generate_all(output_dir: str | Path = "data/raw", seed: int = RANDOM_SEED) -> dict[str, Path]:
    """Generate all three CSVs into ``output_dir`` and return their paths."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    gen = PayrollDataGenerator(seed)
    gen.build_universe()
    suppression = gen.suppression_list()
    engagement = gen.engagement_logs()
    leads = gen.partner_and_paid_leads()
    paths = {
        "engagement": out / ENGAGEMENT_FILE,
        "leads": out / LEADS_FILE,
        "suppression": out / SUPPRESSION_FILE,
    }
    engagement.to_csv(paths["engagement"], index=False)
    leads.to_csv(paths["leads"], index=False)
    suppression.to_csv(paths["suppression"], index=False)
    logger.info(
        "Generated synthetic data (seed=%d, names=%s): engagement=%d, leads=%d, suppression=%d -> %s",
        seed, gen.names.backend, len(engagement), len(leads), len(suppression), out,
    )
    return paths


def load_raw(data_dir: str | Path = "data/raw") -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Read the three CSVs with every column as string (keeps ZIP leading zeros intact)."""
    base = Path(data_dir)
    read = lambda name: pd.read_csv(base / name, dtype=str, keep_default_na=False)  # noqa: E731
    return read(ENGAGEMENT_FILE), read(LEADS_FILE), read(SUPPRESSION_FILE)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s")
    generate_all()
