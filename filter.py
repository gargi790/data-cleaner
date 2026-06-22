import re
import socket
import pandas as pd
import requests
import dns.resolver
from concurrent.futures import ThreadPoolExecutor

# ==========================
# CONFIG
# ==========================

INPUT_FILE = "practice.xlsx"

CHUNK_SIZE = 5000
HTTP_TIMEOUT = 8
DNS_TIMEOUT = 4
MAX_WORKERS = 50  # I/O-bound waits, not CPU-bound, so a high worker count is fine

EMAIL_REGEX = re.compile(r"^[a-zA-Z0-9.\+\-_]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$")

ROLE_BASED_PREFIXES = {
    "info", "admin", "support", "sales", "contact", "help", "service",
    "hello", "office", "billing", "marketing", "team", "press", "jobs",
    "careers", "noreply", "no-reply", "webmaster", "abuse", "postmaster",
    "enquiries", "inquiries", "feedback", "newsletter", "subscribe",
}

DISPOSABLE_DOMAINS = {
    "mailinator.com", "yopmail.com", "guerrillamail.com", "10minutemail.com",
    "tempmail.com", "trashmail.com", "fakeinbox.com", "getnada.com",
    "throwawaymail.com", "maildrop.cc", "sharklasers.com", "dispostable.com",
    "mintemail.com", "mytemp.email", "tempinbox.com", "moakt.com",
    "spam4.me", "discard.email", "mailnesia.com", "tempr.email",
}

# ==========================
# LOAD FILE
# ==========================

print("Loading file...")

df = pd.read_excel(INPUT_FILE, dtype=str)

print("Rows loaded:", len(df))

# ==========================
# KEEP REQUIRED COLUMNS
# ==========================

required_cols = [
    "emails",
    "domain_url",
    "categories",
    "state"
]

df = df[required_cols]

# ==========================
# SPLIT MULTIPLE EMAILS
# ==========================

print("Splitting emails...")

rows = []

for _, row in df.iterrows():

    email_string = str(row["emails"])

    if email_string == "nan":
        continue

    email_string = (
        email_string
        .replace(";", ",")
        .replace("|", ",")
        .replace(":", ",")
    )

    emails = email_string.split(",")

    for email in emails:

        email = email.strip()

        if email:

            rows.append({
                "Email": email,
                "Website": row["domain_url"],
                "Industry/category": row["categories"],
                "State": row["state"]
            })

df = pd.DataFrame(rows)

print("Rows after split:", len(df))

# ==========================
# REMOVE DUPLICATES (Email + Website together, like the friend's version)
# ==========================

before = len(df)

df = df.drop_duplicates(subset=["Email", "Website"]).reset_index(drop=True)

after = len(df)

print("Duplicates removed:", before - after)

# ==========================
# DOMAIN CHECKS (DNS + HTTP)
# ==========================

def check_dns(domain):
    """Returns 'resolves' if the domain has a DNS A record, else 'no_dns'."""

    if not domain or str(domain) == "nan":
        return "no_dns"

    domain = str(domain).strip()
    # strip scheme if present, since gethostbyname wants a bare hostname
    domain = domain.replace("https://", "").replace("http://", "").split("/")[0]

    try:
        socket.setdefaulttimeout(DNS_TIMEOUT)
        socket.gethostbyname(domain)
        return "resolves"
    except socket.gaierror:
        return "no_dns"
    except Exception as e:
        return f"error:{e}"


def check_http(domain):
    """
    Returns the HTTP status code as a string if the site responds,
    'timeout' if it timed out, or 'unreachable' if nothing worked.
    """

    if not domain or str(domain) == "nan":
        return "no_domain"

    domain = str(domain).strip()

    if domain.startswith(("http://", "https://")):
        urls = [domain]
    else:
        urls = ["https://" + domain, "http://" + domain]

    headers = {"User-Agent": "Mozilla/5.0 (compatible; LeadChecker/1.0)"}

    for url in urls:
        try:
            resp = requests.get(
                url,
                timeout=HTTP_TIMEOUT,
                allow_redirects=True,
                headers=headers
            )
            return str(resp.status_code)
        except requests.exceptions.SSLError:
            continue
        except requests.exceptions.ConnectionError:
            continue
        except requests.exceptions.Timeout:
            return "timeout"
        except Exception:
            continue

    return "unreachable"


def domain_worker(domain):
    dns_status = check_dns(domain)
    if dns_status == "resolves":
        http_status = check_http(domain)
    else:
        http_status = "skipped_no_dns"
    return {
        "domain": domain,
        "domain_dns_status": dns_status,
        "domain_http_status": http_status,
    }

# ==========================
# EMAIL CHECKS (syntax, MX, disposable, role-based)
# ==========================

def check_syntax(email):
    if not email or not isinstance(email, str):
        return False
    return bool(EMAIL_REGEX.match(email.strip()))


def get_email_domain(email):
    if not email or "@" not in email:
        return ""
    return email.strip().split("@")[-1].lower()


def check_mx(domain):
    if not domain:
        return "no_mx"
    try:
        resolver = dns.resolver.Resolver()
        resolver.timeout = DNS_TIMEOUT
        resolver.lifetime = DNS_TIMEOUT
        answers = resolver.resolve(domain, "MX")
        return "has_mx" if len(answers) > 0 else "no_mx"
    except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN):
        return "no_mx"
    except Exception as e:
        return f"error:{e}"


def check_disposable(domain):
    return domain.lower() in DISPOSABLE_DOMAINS


def check_role_based(email):
    if not email or "@" not in email:
        return False
    local_part = email.strip().split("@")[0].lower()
    return local_part in ROLE_BASED_PREFIXES


def email_worker(email):
    syntax_ok = check_syntax(email)
    domain = get_email_domain(email)

    if syntax_ok and domain:
        mx_status = check_mx(domain)
        disposable = check_disposable(domain)
        role_based = check_role_based(email)
    else:
        mx_status = "skipped_bad_syntax"
        disposable = False
        role_based = False

    return {
        "email": email,
        "email_syntax_valid": syntax_ok,
        "email_mx_status": mx_status,
        "email_is_disposable": disposable,
        "email_is_role_based": role_based,
    }

# ==========================
# RUN CHECKS (domains and emails checked once each, then mapped back)
# ==========================

unique_domains = sorted(set(d for d in df["Website"].dropna().astype(str).str.strip() if d and d != "nan"))
unique_emails = sorted(set(e for e in df["Email"].dropna().astype(str).str.strip() if e))

print(f"Checking {len(unique_domains)} unique domains...")

with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
    domain_results = list(executor.map(domain_worker, unique_domains))

domain_lookup = {r["domain"]: r for r in domain_results}

print(f"Checking {len(unique_emails)} unique emails...")

with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
    email_results = list(executor.map(email_worker, unique_emails))

email_lookup = {r["email"]: r for r in email_results}

# ==========================
# MAP RESULTS BACK ONTO FULL DATAFRAME
# ==========================

def get_domain_field(domain, field):
    d = str(domain).strip() if pd.notna(domain) else ""
    return domain_lookup.get(d, {}).get(field, "no_domain")

def get_email_field(email, field):
    e = str(email).strip() if pd.notna(email) else ""
    return email_lookup.get(e, {}).get(field, "no_email")

df["domain_dns_status"] = df["Website"].apply(lambda d: get_domain_field(d, "domain_dns_status"))
df["domain_http_status"] = df["Website"].apply(lambda d: get_domain_field(d, "domain_http_status"))
df["email_syntax_valid"] = df["Email"].apply(lambda e: get_email_field(e, "email_syntax_valid"))
df["email_mx_status"] = df["Email"].apply(lambda e: get_email_field(e, "email_mx_status"))
df["email_is_disposable"] = df["Email"].apply(lambda e: get_email_field(e, "email_is_disposable"))
df["email_is_role_based"] = df["Email"].apply(lambda e: get_email_field(e, "email_is_role_based"))

# ==========================
# CLASSIFY VALID / REJECTED
# ==========================
#
# A row is VALID only if ALL of these pass:
#   - Domain resolves (DNS)
#   - Website loads (HTTP 2xx/3xx)
#   - Email syntax is correct
#   - Email's domain has MX records
#   - Email is not disposable
#   - Email is not role-based (info@, support@, etc.)

def classify_row(row):
    reasons = []

    if row["domain_dns_status"] != "resolves":
        reasons.append(f"domain_dns_failed:{row['domain_dns_status']}")

    http_status = str(row["domain_http_status"])
    http_ok = http_status.isdigit() and 200 <= int(http_status) < 400
    if not http_ok:
        reasons.append(f"domain_http_failed:{http_status}")

    if row["email_syntax_valid"] is not True:
        reasons.append("email_bad_syntax")

    if row["email_mx_status"] != "has_mx":
        reasons.append(f"email_no_mx:{row['email_mx_status']}")

    if row["email_is_disposable"] is True:
        reasons.append("email_disposable")

    if row["email_is_role_based"] is True:
        reasons.append("email_role_based")

    return (len(reasons) == 0, ", ".join(reasons))

classifications = df.apply(lambda r: classify_row(r), axis=1)
df["is_valid"] = classifications.apply(lambda c: c[0])
df["rejection_reasons"] = classifications.apply(lambda c: c[1])

output_cols = ["Email", "Website", "Industry/category", "State"]

valid_df = df[df["is_valid"] == True][output_cols].reset_index(drop=True)
rejected_df = df[df["is_valid"] == False][output_cols + ["rejection_reasons"]].reset_index(drop=True)
full_df = df[output_cols + ["rejection_reasons"]].reset_index(drop=True)

print("Valid rows:", len(valid_df))
print("Rejected rows:", len(rejected_df))

# ==========================
# SAVE CHUNKS
# ==========================

def save_chunks(dataframe, prefix):

    total = len(dataframe)

    if total == 0:
        return

    file_number = 1

    for start in range(0, total, CHUNK_SIZE):

        end = start + CHUNK_SIZE

        chunk = dataframe.iloc[start:end]

        filename = f"{prefix}_{file_number}.xlsx"

        chunk.to_excel(
            filename,
            index=False,
            engine="openpyxl"
        )

        print("Saved:", filename)

        file_number += 1

# ==========================
# EXPORT
# ==========================

print("Saving valid files...")
save_chunks(valid_df, "valid_leads")

print("Saving rejected files...")
save_chunks(rejected_df, "rejected_leads")

print("Saving full detected files...")
save_chunks(full_df, "full_detected_leads")

print("DONE!")