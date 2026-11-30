import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from ci.resolve.patterns import find_hits, career_links, slug_candidates
from ci.resolve.verify import names_match
from ci.discover.edgar import domain_of, size_band

def hits(t): return {(h.ats, h.token) for h in find_hits(t)}

def test_greenhouse_variants():
    assert ("greenhouse", "acme") in hits('<a href="https://boards.greenhouse.io/acme/jobs/123">')
    assert ("greenhouse", "acme") in hits('<script src="https://boards.greenhouse.io/embed/job_board/js?for=acme">')
    assert ("greenhouse", "acme") in hits('https://job-boards.greenhouse.io/acme')
    assert ("greenhouse", "acme") in hits('https://boards-api.greenhouse.io/v1/boards/acme/jobs')
    assert not any(t == "embed" for _, t in hits('https://boards.greenhouse.io/embed/job_board?for=x'))

def test_lever_ashby_sr():
    assert ("lever", "acme") in hits("https://jobs.lever.co/acme/abc-123")
    assert ("ashby", "Acme") in hits("https://jobs.ashbyhq.com/Acme")
    assert ("smartrecruiters", "AcmeCorp") in hits("https://careers.smartrecruiters.com/AcmeCorp")

def test_workday():
    h = hits('href="https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/x"')
    assert ("workday", "nvidia|wd5|NVIDIAExternalCareerSite") in h
    h = hits("https://acme.wd1.myworkdayjobs.com/External")
    assert ("workday", "acme|wd1|External") in h

def test_career_links_same_site_only():
    html = '<a href="/careers">Careers</a><a href="https://other.com/jobs">x</a><a href="https://careers.acme.com/">y</a>'
    links = career_links(html, "https://www.acme.com/")
    assert links == ["https://www.acme.com/careers", "https://careers.acme.com/"]

def test_slugs():
    s = slug_candidates("Palo Alto Networks, Inc.", "paloaltonetworks.com")
    assert s[0] == "paloaltonetworks" and "palo-alto-networks" in s
    assert slug_candidates("C3.ai, Inc.", None)[0] == "c3ai"

def test_names_match():
    assert names_match("Datadog", "DATADOG, INC.")
    assert not names_match("Box", "Dropbox, Inc.")

def test_domain_of():
    assert domain_of("http://www.nvidia.com/") == "nvidia.com"
    assert domain_of("ir.acme.com") == "acme.com"
    assert domain_of("") is None

def test_size_band():
    th = {"large": 1e10, "mid": 2e9, "small": 3e8}
    assert size_band(5e10, None, th) == "large"
    assert size_band(5e9, None, th) == "mid"
    assert size_band(5e8, None, th) == "small"
    assert size_band(1e8, None, th) == "micro"
    assert size_band(None, None, th) == "unknown"
