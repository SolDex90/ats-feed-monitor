# ats-feed-monitor

Monitors public company job boards (official ATS feeds and schema.org JobPosting data) once a day and keeps a history of listings.
Code only: no personal data, settings or credentials live in this repo. Database credentials are GitHub Actions secrets.

Crawling rules: official public feeds first, robots.txt obeyed, honest User-Agent with a contact address, at most 1 request per second per host, no logins, CAPTCHA solving or bot-challenge evasion.
