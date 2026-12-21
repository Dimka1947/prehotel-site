#!/usr/bin/env python3
"""Συγχρονισμός του prehotel.eu με τη δημοσιότητα του ΓΕΜΗ.

Τρέχει μέσα στο GitHub Actions (βλ. .github/workflows/gemi-sync.yml).
1. Διαβάζει από το ΓΕΜΗ Open Data API τα στοιχεία και τις ανακοινώσεις
   της εταιρείας (Αρ. ΓΕΜΗ 121563627000).
2. Βρίσκει ανακοινώσεις που δεν υπάρχουν ακόμα στο site.
3. Κατεβάζει τα PDF τους στο files/ANAKOINOSEIS GEMI/ και τα προσθέτει
   στην ενότητα «Ανακοινώσεις ΓΕΜΗ» του index.html.
4. Γράφει το κείμενο της πρότασης αλλαγής (pull request). Το site ΔΕΝ
   αλλάζει πριν εγκρίνει ο ιδιοκτήτης (Merge).

Μόνο βιβλιοθήκες της Python, χωρίς εξωτερικά πακέτα.
"""
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

AR_GEMI = os.environ.get("GEMI_AR_GEMI", "121563627000")
API_BASE = "https://opendata-api.businessportal.gr/api/opendata/v1"
API_HOST = "opendata-api.businessportal.gr"
# Ανακοινώσεις με ημερομηνία ως και αυτήν θεωρούνται ήδη ελεγμένες
# (το site ενημερώθηκε χειροκίνητα ως τις 27/11/2026).
BASELINE_DATE = os.environ.get("GEMI_BASELINE_DATE", "2026-11-27")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX = os.path.join(ROOT, "index.html")
STATE = os.path.join(ROOT, "gemi", "state.json")
DOC_DIR_REL = "files/ANAKOINOSEIS GEMI"
DOC_DIR = os.path.join(ROOT, DOC_DIR_REL)
OUT_DIR = os.environ.get("GEMI_OUT_DIR", "/tmp")
SECTION_MARK = "<summary>Ανακοινώσεις ΓΕΜΗ"
MAX_PDF_BYTES = 20 * 1024 * 1024


def log(*a):
    print(*a, flush=True)


# ---------------------------------------------------------------- API
# Το ΓΕΜΗ επιτρέπει έως 8 αιτήματα το λεπτό: τουλάχιστον 8 δευτ. ανάμεσα σε κλήσεις.
MIN_INTERVAL = float(os.environ.get("GEMI_MIN_INTERVAL", "8"))
_last_call = [0.0]


def _throttle():
    wait = _last_call[0] + MIN_INTERVAL - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last_call[0] = time.monotonic()


def http_get(url, headers=None, tries=4):
    last = None
    for attempt in range(1, tries + 1):
        _throttle()
        req = urllib.request.Request(url, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.headers.get("Content-Type", ""), r.read(MAX_PDF_BYTES + 1)
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (401, 403):
                raise SystemExit(
                    f"Το ΓΕΜΗ απέρριψε το κλειδί (HTTP {e.code}). Ελέγξτε το secret GEMI_API_KEY."
                )
            if e.code in (429, 500, 502, 503, 504) and attempt < tries:
                wait = int(e.headers.get("Retry-After") or (60 if e.code == 429 else 15 * attempt))
                log(f"HTTP {e.code}, νέα προσπάθεια σε {wait}s")
                time.sleep(min(wait, 120))
                continue
            raise
        except urllib.error.URLError as e:
            last = e
            if attempt < tries:
                time.sleep(15 * attempt)
                continue
            raise
    raise last


def api_json(path, key):
    status, ctype, body = http_get(API_BASE + path, {"api_key": key, "Accept": "application/json"})
    return json.loads(body.decode("utf-8"))


def download_pdf(url, key):
    """Κατεβάζει το αρχείο μιας ανακοίνωσης. Επιστρέφει bytes ή None."""
    if not url:
        return None, "χωρίς σύνδεσμο αρχείου"
    if not url.startswith("http"):
        url = API_BASE + "/" + url.lstrip("/")
    headers = {"Accept": "application/pdf,*/*"}
    if urllib.parse.urlparse(url).hostname == API_HOST:
        headers["api_key"] = key
    try:
        status, ctype, body = http_get(url, headers)
    except Exception as e:  # noqa: BLE001
        return None, f"σφάλμα λήψης: {e}"
    if len(body) > MAX_PDF_BYTES:
        return None, "πολύ μεγάλο αρχείο"
    if not body.startswith(b"%PDF"):
        return None, f"δεν είναι PDF ({ctype or 'άγνωστος τύπος'})"
    return body, None


# ---------------------------------------------------------- helpers
GR2LAT = {
    "α": "a", "ά": "a", "β": "v", "γ": "g", "δ": "d", "ε": "e", "έ": "e", "ζ": "z",
    "η": "i", "ή": "i", "θ": "th", "ι": "i", "ί": "i", "ϊ": "i", "ΐ": "i", "κ": "k",
    "λ": "l", "μ": "m", "ν": "n", "ξ": "x", "ο": "o", "ό": "o", "π": "p", "ρ": "r",
    "σ": "s", "ς": "s", "τ": "t", "υ": "y", "ύ": "y", "ϋ": "y", "ΰ": "y", "φ": "f",
    "χ": "ch", "ψ": "ps", "ω": "o", "ώ": "o",
}


def slug(text, maxlen=28):
    low = (text or "").lower().replace("ου", "ou").replace("ού", "ou")
    out = "".join(GR2LAT.get(c, c) for c in low)
    words = re.findall(r"[a-z0-9]+", out)
    s = ""
    for w in words:
        part = w.capitalize()
        if len(s) + len(part) > maxlen:
            break
        s += part
    return s or "Anakoinosi"


def iso(d):
    return (d or "")[:10]


def greek_date(d):
    try:
        y, m, dd = iso(d).split("-")
        return f"{dd}/{m}/{y}"
    except ValueError:
        return d or ""


def doc_date(dec):
    return iso(dec.get("dateRegistrated") or dec.get("dateAnnounced") or dec.get("dateAssemblyDecided"))


def load_state():
    if os.path.exists(STATE):
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    return None


def kaks_on_site(index_html):
    return set(re.findall(r"GEMI_(\d+)_", index_html))


def insert_links(index_html, links_html):
    """Βάζει τους νέους συνδέσμους στην αρχή της ενότητας «Ανακοινώσεις ΓΕΜΗ»."""
    pos = index_html.find(SECTION_MARK)
    if pos < 0:
        raise SystemExit("Δεν βρέθηκε η ενότητα «Ανακοινώσεις ΓΕΜΗ» στο index.html")
    marker = '<div class="file-list">'
    lst = index_html.find(marker, pos)
    if lst < 0:
        raise SystemExit("Δεν βρέθηκε η λίστα αρχείων της ενότητας «Ανακοινώσεις ΓΕΜΗ»")
    at = lst + len(marker)
    block = "".join("\n            " + l for l in links_html)
    return index_html[:at] + block + index_html[at:]


def gemi_doc_link(dec):
    url = dec.get("assemblyDecisionUrl") or ""
    return url if url.startswith("http") else ""


# -------------------------------------------------------------- main
def main():
    key = os.environ.get("GEMI_API_KEY", "").strip()
    if not key:
        raise SystemExit("Λείπει το secret GEMI_API_KEY.")

    company = api_json(f"/companies/{AR_GEMI}", key)
    docs = api_json(f"/companies/{AR_GEMI}/documents", key)
    decisions = docs.get("decision") or []
    log(f"Εταιρεία: {company.get('coNameEl')} | ανακοινώσεις στο ΓΕΜΗ: {len(decisions)}")

    with open(INDEX, encoding="utf-8") as f:
        index_html = f.read()
    on_site = kaks_on_site(index_html)

    state = load_state()
    bootstrap = state is None
    if bootstrap:
        state = {"arGemi": AR_GEMI, "baselineDate": BASELINE_DATE, "companyName": None, "known": {}}
    known = state["known"]

    name_now = " ".join((company.get("coNameEl") or "").split())
    name_prev = " ".join((state.get("companyName") or "").split())
    name_changed = (not bootstrap) and bool(name_now) and name_now != name_prev

    added, failed, history_missing = [], [], []
    today = date.today().isoformat()

    for dec in sorted(decisions, key=doc_date, reverse=True):
        kak = str(dec.get("kak") or "").strip()
        if not kak or kak in known:
            continue
        d = doc_date(dec)
        subject = (dec.get("decisionSubject") or dec.get("summary") or "Ανακοίνωση").strip()
        status_txt = (dec.get("applicationStatusDescription") or "").strip()

        if d and d <= state.get("baselineDate", BASELINE_DATE):
            known[kak] = {"date": d, "subject": subject, "baseline": True, "onSite": kak in on_site}
            if kak not in on_site:
                history_missing.append((d, kak, subject, gemi_doc_link(dec)))
            continue

        if kak in on_site:
            known[kak] = {"date": d, "subject": subject, "added": today}
            continue

        pdf, err = download_pdf(dec.get("assemblyDecisionUrl"), key)
        if err:
            failed.append((d, kak, subject, err, gemi_doc_link(dec)))
            continue  # δεν σημειώνεται ως γνωστή, ξαναδοκιμάζεται την επόμενη φορά
        dd = greek_date(d).replace("/", "-")
        fname = f"GEMI_{kak}_{slug(subject)}_{dd}.pdf"
        os.makedirs(DOC_DIR, exist_ok=True)
        with open(os.path.join(DOC_DIR, fname), "wb") as f:
            f.write(pdf)
        href = urllib.parse.quote(f"{DOC_DIR_REL}/{fname}")
        label = f"{greek_date(d)} – Κ.Α.Κ. {kak} – {subject}"
        if status_txt and "ολοκληρ" not in status_txt.lower():
            label += f" ({status_txt})"
        link = (
            f'<a href="{html.escape(href)}" class="file-item" target="_blank">'
            f'<span class="pdf-icon">🏛️</span> {html.escape(label)}</a>'
        )
        added.append((d, kak, subject, fname, link))
        known[kak] = {"date": d, "subject": subject, "added": today, "file": fname}

    if added:
        index_html = insert_links(index_html, [a[4] for a in added])
        with open(INDEX, "w", encoding="utf-8") as f:
            f.write(index_html)

    if name_changed:
        state["companyNamePrevious"] = state.get("companyName")
    state["companyName"] = name_now or state.get("companyName")
    state["lastCheck"] = today
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")

    # ------------------------------------------------ PR text
    changed = bool(added) or bootstrap or name_changed
    lines = []
    if bootstrap:
        title = "ΓΕΜΗ: έναρξη αυτόματου συγχρονισμού"
        lines += [
            "Πρώτη εκτέλεση του αυτόματου ελέγχου του ΓΕΜΗ.",
            "",
            f"- Επωνυμία στο ΓΕΜΗ: **{name_now}**",
            f"- Ανακοινώσεις της εταιρείας στο ΓΕΜΗ: **{len(decisions)}**",
            f"- Όσες έχουν ημερομηνία ως **{greek_date(BASELINE_DATE)}** καταγράφονται ως ήδη ελεγμένες "
            "και **δεν** προστίθενται αυτόματα στο site.",
            "",
            "Με το **Merge** αποθηκεύεται απλώς η καταγραφή (`gemi/state.json`). Η εμφάνιση της σελίδας δεν αλλάζει.",
        ]
    else:
        title = f"ΓΕΜΗ: νέες ανακοινώσεις ({len(added)})" if added else "ΓΕΜΗ: αλλαγή επωνυμίας"
    if added:
        lines += ["", "## Νέες ανακοινώσεις που θα προστεθούν στο prehotel.eu", ""]
        for d, kak, subject, fname, _ in added:
            lines.append(f"- **{greek_date(d)}** – Κ.Α.Κ. {kak} – {subject}  \n  αρχείο: `{DOC_DIR_REL}/{fname}`")
    if name_changed:
        lines += [
            "",
            "## ⚠️ Αλλαγή επωνυμίας στο ΓΕΜΗ",
            f"Πριν: **{state.get('companyNamePrevious')}**  \nΤώρα: **{name_now}**",
            "",
            "Η κεφαλίδα της σελίδας **δεν** αλλάζει αυτόματα. Ζητήστε από το Claude να την ενημερώσει.",
        ]
    if failed:
        lines += ["", "## Ανακοινώσεις που δεν μπόρεσαν να κατέβουν (θα ξαναδοκιμαστούν)", ""]
        for d, kak, subject, err, link in failed:
            extra = f" – [ΓΕΜΗ]({link})" if link else ""
            lines.append(f"- {greek_date(d)} – Κ.Α.Κ. {kak} – {subject}: {err}{extra}")
    if bootstrap and history_missing:
        lines += [
            "",
            f"<details><summary>Παλαιότερες ανακοινώσεις ΓΕΜΗ που δεν είναι στην ενότητα «Ανακοινώσεις ΓΕΜΗ» ({len(history_missing)})</summary>",
            "",
            "Για ενημέρωση μόνο. Πολλές από αυτές (π.χ. ισολογισμοί, Γ.Σ.) υπάρχουν ήδη στις άλλες ενότητες της σελίδας.",
            "",
        ]
        for d, kak, subject, link in history_missing[:150]:
            extra = f" – [ΓΕΜΗ]({link})" if link else ""
            lines.append(f"- {greek_date(d)} – Κ.Α.Κ. {kak} – {subject}{extra}")
        lines += ["", "</details>"]
    lines += [
        "",
        "---",
        "**Έγκριση:** πατήστε **Merge pull request** → **Confirm merge**. Το site ενημερώνεται σε 1–2 λεπτά.  ",
        "**Απόρριψη:** πατήστε **Close pull request**. Το site δεν αλλάζει.",
    ]

    with open(os.path.join(OUT_DIR, "pr_title.txt"), "w", encoding="utf-8") as f:
        f.write(title)
    with open(os.path.join(OUT_DIR, "pr_body.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as f:
            f.write(f"changed={'true' if changed else 'false'}\n")
            f.write(f"failed={len(failed)}\n")
    log(f"Νέες: {len(added)} | αποτυχίες: {len(failed)} | αλλαγή επωνυμίας: {bool(name_changed)} | πρώτη εκτέλεση: {bootstrap}")
    log("Θα δημιουργηθεί πρόταση αλλαγής." if changed else "Καμία αλλαγή.")


if __name__ == "__main__":
    sys.exit(main())
