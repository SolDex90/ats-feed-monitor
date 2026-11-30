"""One-off: why does SEC answer 403? Three honest User-Agent formats, one small file, 2 s apart.
Prints status and page title only (the contact address is never printed)."""
import os, re, time
import httpx

URL = "https://www.sec.gov/files/company_tickers_exchange.json"
email = os.environ.get("CONTACT_EMAIL", "").strip()
print("contact_email_set:", bool(email), "has_at:", "@" in email)
variants = {
    "name_email": f"ats-feed-monitor {email}",
    "company_admin_email": f"Career Intel Research {email}",
    "email_only": email,
}
for label, ua in variants.items():
    r = httpx.get(URL, headers={"User-Agent": ua, "Accept-Encoding": "gzip, deflate", "Host": "www.sec.gov"},
                  timeout=30, follow_redirects=True)
    t = re.search(r"<title[^>]*>(.*?)</title>", r.text[:4000], re.I | re.S)
    print(label, r.status_code, " ".join(t.group(1).split())[:100] if t else f"{len(r.content)} bytes")
    time.sleep(2)
ip = httpx.get("https://api.ipify.org", timeout=10).text
print("runner_ip_prefix:", ".".join(ip.split(".")[:2]) + ".x.x")
