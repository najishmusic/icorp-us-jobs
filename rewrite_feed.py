import os, re, json, time, html as H
import urllib.parse
import io
from PIL import Image, ImageDraw, ImageFont, ImageFilter
from urllib.parse import urlparse, urljoin, parse_qs
import requests
import trafilatura
from bs4 import BeautifulSoup
import openai

BASE = os.path.dirname(os.path.abspath(__file__))
SEEN_FILE = os.path.join(BASE, "seen.json")

MAX_PER_RUN = int(os.getenv("MAX_PER_RUN", "3"))
CATEGORY_ID = int(os.getenv("CATEGORY_ID", "0") or 0)
UA = "Mozilla/5.0 (compatible; icorpusjobsbot/1.0)"

WHATSAPP = "https://whatsapp.com/channel/0029VbEEkA135fLo9hZ1eg0z"
TELEGRAM = "https://t.me/ncradarsh"

# --- WORDPRESS SETUP ---
WP_URL = "https://icorpture.com/wp-json/wp/v2/posts"
WP_MEDIA = "https://icorpture.com/wp-json/wp/v2/media"
WP_AUTH = (os.environ["WP_USER"], os.environ["WP_APP_PASSWORD"])

import openroles

def fetch_us_jobs():
    boards = [
        "greenhouse:figma",
        "lever:zoox",
        "ashby:linear",
    ]
    all_jobs = []
    for board in boards:
        try:
            jobs = openroles.fetch(board, limit=10)
            for job in jobs:
                # Safe check: agar job dictionary hai tabhi process karein
                if isinstance(job, dict):
                    all_jobs.append({
                        "title": job.get("title", ""),
                        "url": job.get("url", ""),
                        "description": job.get("description", "") or "",
                        "location": job.get("location", "") or "",
                        "company": job.get("company", board),
                    })
                else:
                    # Agar object hai (jaise dataclass), toh attributes se nikalein
                    try:
                        all_jobs.append({
                            "title": getattr(job, "title", ""),
                            "url": getattr(job, "url", ""),
                            "description": getattr(job, "description", "") or "",
                            "location": getattr(job, "location", "") or "",
                            "company": getattr(job, "board", board),
                        })
                    except Exception:
                        print("Skipping unknown job format:", type(job))
        except Exception as e:
            print(f"Board {board} fetch error:", e)
    return all_jobs
    
# --- GEMINI SETUP ---
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")

if not GEMINI_KEY:
    raise Exception("GEMINI_API_KEY missing!")

gemini_client = openai.OpenAI(
    api_key=GEMINI_KEY,
    base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
)

PROMPT = """You extract private job details from the US job description.
Return ONLY a JSON object with these keys:
{
 "summary": "3-4 simple English sentences summarizing the job role",
 "salary_details": ["Salary: $XX,XXX - $XX,XXX per year", "Job Type: Full-time/Part-time"],
 "eligibility": ["Degree/Experience required", "Skills required"],
 "Qualification": ["Degree/Experience required", "Skills required", "basic"],
 "Benefits": ["Paid time off/Paid training", "Skills required"],
 "Responsibilities": ["Paid time off/Paid training", "Skills required"],
 "application_process": ["How to apply", "Required documents"],
 "important_dates": ["Posted Date: ...", "Application Deadline if any"],
 "location": "City, State or Remote",
 "category": "us_it | us_healthcare | us_finance | us_sales | us_remote | us_other"
}
Rules:
- Never invent facts, dates, or numbers. Use exact data from source.
- Filter out "100% commission" or "1099 independent contractor" jobs (return empty summary for them).
- Keep it concise and professional.

Source:
"""

# ---------------- helpers ----------------
def load_seen():
    if os.path.exists(SEEN_FILE):
        try:
            with open(SEEN_FILE, encoding="utf-8") as f: return set(json.load(f))
        except: return set()
    return set()

def save_seen(seen):
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(seen), f, ensure_ascii=False, indent=0)

def parse_json(out):
    out = out.strip()
    out = re.sub(r"^```(?:json)?|```$", "", out, flags=re.M).strip()
    return json.loads(out)

def extract_json(text):
    msg = [{"role": "user", "content": PROMPT + text[:8000]}]
    try:
        r = gemini_client.chat.completions.create(model=GEMINI_MODEL, messages=msg)
        return parse_json(r.choices[0].message.content)
    except Exception as e:
        print("Gemini API Error:", e)
        return None

# ---------------- HTML Design ----------------
def e(x): return H.escape(str(x or ""))
def bar(text, color):
    return f'<div style="background:{color};color:#fff;text-align:center;font-weight:700;padding:9px 8px;font-size:18px;">{e(text)}</div>'
def ul(items):
    items = [i for i in (items or []) if str(i).strip()]
    if not items: return ""
    lis = "".join(f'<li style="margin:6px 0">{e(i)}</li>' for i in items)
    return f'<ul style="margin:0;padding:10px 12px 10px 30px;font-size:15px;line-height:1.5;">{lis}</ul>'
def box(title, color, items):
    content = ul(items)
    if not content: return ""
    return f'<div style="border:1px solid #ccc;border-radius:4px;overflow:hidden;margin-bottom:14px;">{bar(title, color)}{content}</div>'

def render(d, job_url):
    P, DARK = "#1EA0C3", "#40464D"
    out = ['<div style="font-size:17px;line-height:1.6;font-family:sans-serif;max-width:100%;">']
    if d.get("summary"):
        out.append(f'<div style="border:1px solid #ccc;margin-bottom:14px;border-radius:4px;overflow:hidden;">{bar("Job Overview", P)}<p style="padding:10px 14px;margin:0;font-size:16px;">{e(d.get("summary"))}</p></div>')
    
    if d.get("location"):
        out.append(f'<p style="font-weight:700;margin-bottom:10px;">Location: {e(d.get("location"))}</p>')

    out.append(box("Salary & Job Type", "#6610F2", d.get("salary_details")))
    out.append(box("Eligibility & Requirements", "#188038", d.get("eligibility")))
    out.append(box("How to Apply", DARK, d.get("application_process")))
    out.append(box("Important Dates", "#D63384", d.get("important_dates")))

    if job_url:
        out.append(f'<div style="text-align:center;margin:20px 0;"><a href="{e(job_url)}" target="_blank" rel="noopener nofollow" style="background:#E8590C;color:#fff;padding:12px 24px;border-radius:6px;font-weight:700;text-decoration:none;font-size:16px;">Apply Now / View Original Job</a></div>')

    out.append(f'<div style="padding:15px 0;text-align:center;clear:both;"><a href="{WHATSAPP}" target="_blank" style="display:inline-block;background:#25D366;color:#fff;padding:10px 18px;margin:5px;border-radius:6px;text-decoration:none;font-weight:700;">WhatsApp Channel</a><a href="{TELEGRAM}" target="_blank" style="display:inline-block;background:#229ED9;color:#fff;padding:10px 18px;margin:5px;border-radius:6px;text-decoration:none;font-weight:700;">Telegram Channel</a></div>')
    out.append('</div>')
    return "".join(out)

# ---------------- WordPress Upload ----------------
def upload_image(image_data):
    try:
        if not isinstance(image_data, bytes): return None
        m = requests.post(WP_MEDIA, auth=WP_AUTH, headers={"Content-Disposition": 'attachment; filename="usjob.jpg"', "Content-Type": "image/jpeg"}, data=image_data, timeout=30)
        if m.ok: return m.json()["id"]
        else: print("WP Media upload failed:", m.text)
    except Exception as ex: print("Image upload error:", ex)
    return None

def post_draft(title, content, mid=None, category_key="us_other"):
    # Category mapping (aapko apni website ke IDs yahan daalne honge)
    CATEGORY_MAP = {
        "us_it": int(os.getenv("CAT_US_IT", CATEGORY_ID)),
        "us_healthcare": int(os.getenv("CAT_US_HEALTHCARE", CATEGORY_ID)),
        "us_finance": int(os.getenv("CAT_US_FINANCE", CATEGORY_ID)),
        "us_sales": int(os.getenv("CAT_US_SALES", CATEGORY_ID)),
        "us_remote": int(os.getenv("CAT_US_REMOTE", CATEGORY_ID)),
        "us_other": CATEGORY_ID
    }
    cat_id = CATEGORY_MAP.get(category_key, CATEGORY_ID)

    data = {"title": title, "content": content, "status": "draft"}
    if cat_id: data["categories"] = [cat_id]
    if mid: data["featured_media"] = mid
    
    r = requests.post(WP_URL, auth=WP_AUTH, json=data, timeout=60)
    r.raise_for_status()
    return r.json()["link"]

def generate_simple_image(title):
    # Simple placeholder image logic (if needed)
    return None

# ---------------- Main ----------------
def main():
    seen = load_seen()
    done = 0
    jobs = fetch_us_jobs()
    
    for job in jobs:
        if done >= MAX_PER_RUN: break
        
        job_url = job.get("url")
        title = job.get("title", "US Job")
        desc = job.get("description", "")
        
        if not job_url or job_url in seen: continue
        
        try:
            data = extract_json(f"Title: {title}\nCompany: {company}\nDescription: {desc}")
            
            # Agar data dict nahi hai toh skip karein
            if not isinstance(data, dict):
                print("Skipped: AI returned non-dict:", type(data))
                continue

            if not data.get("summary"):
                print("Skipped invalid/commission job:", title)
                seen.add(job_url)
                continue
        except Exception as ex:
            print("JSON error:", ex)
            continue

        content = render(data, job_url)
        cat_key = data.get("category", "us_other")
        
        try:
            link = post_draft(title, content, mid=None, category_key=cat_key)
            print("Draft created:", link)
            seen.add(job_url)
            save_seen(seen)
            done += 1
            time.sleep(5)
        except Exception as ex:
            print("WP error:", ex)
            
    save_seen(seen)
    print("Done. Total drafts:", done)

if __name__ == "__main__":
    main()
